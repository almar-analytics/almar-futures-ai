"""ALMAR 17 shadow model: fixed shrinkage to regime-specific logistic estimate.
Only prospective predictions paired with the original model; no trade actions."""
import json
import math
import sqlite3
import time
from contextlib import closing
import learning
import orderflow
import forecast_review as review
import regime_research

MODEL="regime-shrink-v1"
HORIZON=60
MIN_LOCAL=30
MIN_CLASS=8
MIN_EVAL=50
SHRINK=60

def regime(raw):
    try:
        d=json.loads(raw)
        return regime_research.REGIMES.get(d.get("regime")) if isinstance(d,dict) else None
    except (ValueError,TypeError):
        return None

def local_training(db,symbol,observed,group):
    rows=db.execute("""SELECT o.long_score,o.short_score,o.metrics,r.move_pct,r.entry_ms,r.exit_ms
        FROM outcomes_v1 r JOIN observations o ON o.symbol=r.symbol AND o.bucket=r.bucket
        WHERE r.symbol=? AND r.horizon=? AND r.exit_ms<=? AND r.entry_ms>=?
        ORDER BY r.entry_ms""",(symbol,HORIZON,observed,observed-90*86400000)).fetchall()
    result=[];free=-1
    # Use the same chronological selection as the original global model,
    # then restrict to the matching pre-observed regime.
    for l,s,raw,m,entry,exit in rows:
        if entry<free or not math.isfinite(m) or m==0:
            continue
        free=exit
        if regime(raw)==group:
            result.append((learning.features(l,s,raw),int(m>0)))
    return result

def eligible(samples):
    up=sum(y for _,y in samples)
    return len(samples)>=MIN_LOCAL and min(up,len(samples)-up)>=MIN_CLASS

def blend(base,local,n):
    weight=n/(n+SHRINK)
    return (1-weight)*base+weight*local

def record(symbol,now=None):
    if not orderflow.DB.exists(): return
    clock=lambda:int(time.time()*1000) if now is None else int(now)
    with closing(sqlite3.connect(orderflow.DB,timeout=5)) as db:
        learning.init(db);db.commit()
        row=db.execute("""SELECT o.bucket,o.observed_ms,o.long_score,o.short_score,o.metrics,
            p.entry_ms,p.probability,p.baseline,p.created_ms
            FROM observations o JOIN model_predictions_v1 p
            ON p.symbol=o.symbol AND p.bucket=o.bucket
            WHERE o.symbol=? AND p.horizon=? AND p.model=?
            ORDER BY o.observed_ms DESC LIMIT 1""",(symbol,HORIZON,learning.MODEL)).fetchone()
        if row is None: return
        bucket,obs,l,s,raw,entry,base,baseline,base_created=row
        if not obs<=base_created<=clock()<entry or entry!=review.entry_time(obs): return
        group=regime(raw)
        if group is None: return
        last=db.execute("SELECT MAX(entry_ms) FROM model_predictions_v1 WHERE symbol=? AND horizon=? AND model=?",
                        (symbol,HORIZON,MODEL)).fetchone()[0]
        if last is not None and entry<last+HORIZON*review.MIN: return
        samples=local_training(db,symbol,obs,group)
        if not eligible(samples): return
        local=learning.predict(learning.fit(samples),learning.features(l,s,raw))
        p=blend(base,local,len(samples))
        created=clock()
        if not obs<=created<entry: return
        with db:
            db.execute("INSERT OR IGNORE INTO model_predictions_v1 VALUES (?,?,?,?,?,?,?,?,?)",
                       (symbol,bucket,HORIZON,MODEL,created,entry,p,len(samples),baseline))

def paired_metrics(rows):
    valid=[(p,b,m) for p,b,m in rows if math.isfinite(m) and m!=0]
    n=len(valid)
    if not n: return "Нет завершённых парных прогнозов."
    def metrics(i):
        return (100*sum((r[i]>=.5)==(r[2]>0) for r in valid)/n,
                sum((r[i]-int(r[2]>0))**2 for r in valid)/n)
    a,ab=metrics(0); b,bb=metrics(1)
    wins=sum((p>=.5)==(m>0) and (q>=.5)!=(m>0) for p,q,m in valid)
    losses=sum((p>=.5)!=(m>0) and (q>=.5)==(m>0) for p,q,m in valid)
    return (f"Парных оценок N={n}; адаптивная {a:.1f}%, исходная {b:.1f}%.\n"
            f"Brier: адаптивная {ab:.3f}, исходная {bb:.3f}, постоянные 50% — 0.250.\n"
            f"Только адаптивная верна: {wins}; только исходная: {losses}."
            +("\nМеньше 50 новых пар — выводы преждевременны." if n<MIN_EVAL else "\nДаже 50 пар не доказывают устойчивое преимущество."))

def report(symbols):
    if not orderflow.DB.exists(): return "ALMAR 17: пока нет базы."
    now=int(time.time()*1000)
    lines=["🧠 ALMAR 17 | адаптивная модель, 1ч"]
    with closing(sqlite3.connect(orderflow.DB,timeout=5)) as db:
        learning.init(db);db.commit()
        for s in symbols:
            lines.append("\n"+s)
            latest=db.execute("SELECT metrics FROM observations WHERE symbol=? ORDER BY observed_ms DESC LIMIT 1",(s,)).fetchone()
            group=regime(latest[0]) if latest else None
            if group:
                samples=local_training(db,s,now,group); up=sum(y for _,y in samples)
                lines.append(f"Последний записанный режим: {group}. Обучение: {len(samples)}/{MIN_LOCAL}; рост {up}, падение {len(samples)-up}.")
                lines.append("Достаточно локальных данных; ждём нового парного прогноза." if eligible(samples) else "Накопление локальных данных.")
            else: lines.append("Режим пока неизвестен.")
            count=db.execute("SELECT COUNT(*) FROM model_predictions_v1 WHERE symbol=? AND horizon=? AND model=?",(s,HORIZON,MODEL)).fetchone()[0]
            rows=db.execute("""SELECT p.probability,b.probability,r.move_pct
                FROM model_predictions_v1 p JOIN model_predictions_v1 b
                ON p.symbol=b.symbol AND p.bucket=b.bucket AND p.horizon=b.horizon AND p.entry_ms=b.entry_ms
                JOIN outcomes_v1 r ON p.symbol=r.symbol AND p.bucket=r.bucket AND p.horizon=r.horizon AND p.entry_ms=r.entry_ms
                WHERE p.symbol=? AND p.horizon=? AND p.model=? AND b.model=?
                AND p.created_ms<p.entry_ms AND b.created_ms<b.entry_ms AND r.exit_ms<=?
                ORDER BY p.entry_ms""",(s,HORIZON,MODEL,learning.MODEL,now)).fetchall()
            lines.append(f"Записано: {count}; завершено: {len(rows)}.")
            lines.append(paired_metrics(rows))
    lines.append("\nОтдельно для каждой монеты. Локальная модель: минимум 30 исходов режима, не меньше 8 каждого направления; исходная модель должна быть готова. Вес локальной оценки n/(n+60), фиксирован заранее. Прогнозы записываются только до начала интервала, сравнение на одинаковых новых исходах. Не прибыль, не сигнал сделки. Правила входа не меняются.")
    return "\n".join(lines)

def self_test():
    assert not eligible([([1],1)]*30)
    assert eligible([([1],1),([-1],0)]*15)
    assert abs(blend(.5,.8,30)-.6)<1e-9
    assert "адаптивная 100.0%, исходная 0.0%" in paired_metrics([(.8,.2,1),(.2,.8,-1)])
    from tempfile import TemporaryDirectory
    from pathlib import Path
    from unittest.mock import patch
    with TemporaryDirectory() as folder, patch.object(orderflow,"DB",Path(folder)/"adaptive.sqlite3"):
        raw={"regime":"возможный боковик","cvd1_pct":10}
        for i in range(31):
            obs=i*60*review.MIN
            orderflow.save("BTCUSDT",obs,100,2,1,"WAIT",raw,observed=obs)
        with closing(sqlite3.connect(orderflow.DB)) as db:
            learning.init(db)
            for i in range(30):
                obs=i*60*review.MIN
                entry=review.entry_time(obs)
                db.execute("INSERT INTO outcomes_v1 VALUES (?,?,?,?,?,?,?,?)",("BTCUSDT",obs//orderflow.STEP,60,entry,entry+60*review.MIN,100,101 if i%2 else 99,1 if i%2 else -1))
            obs=30*60*review.MIN
            entry=review.entry_time(obs)
            db.execute("INSERT INTO model_predictions_v1 VALUES (?,?,?,?,?,?,?,?,?)",("BTCUSDT",obs//orderflow.STEP,60,learning.MODEL,obs+1,entry,.6,60,1))
            db.commit()
            assert len(local_training(db,"BTCUSDT",obs,"боковик"))==29
            # Make last completed outcome available prior to the latest observation.
            db.execute("UPDATE outcomes_v1 SET exit_ms=? WHERE entry_ms=?",(obs,review.entry_time(29*60*review.MIN)))
            db.commit()
        record("BTCUSDT",now=obs+2)
        record("BTCUSDT",now=obs+3)
        with closing(sqlite3.connect(orderflow.DB)) as db:
            assert db.execute("SELECT COUNT(*) FROM model_predictions_v1 WHERE model=?",(MODEL,)).fetchone()[0]==1
