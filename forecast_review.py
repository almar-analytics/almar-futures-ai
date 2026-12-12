"""Prospective directional diagnostics, not a trade simulator or trading strategy."""
import math
import sqlite3
import time
from contextlib import closing
import orderflow

MIN=60000
HORIZONS=(15,60,240)

def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS outcomes_v1 (
        symbol TEXT NOT NULL, bucket INTEGER NOT NULL, horizon INTEGER NOT NULL,
        entry_ms INTEGER NOT NULL, exit_ms INTEGER NOT NULL,
        entry REAL NOT NULL, exit REAL NOT NULL, move_pct REAL NOT NULL,
        PRIMARY KEY(symbol,bucket,horizon))""")

def entry_time(observed):
    return (int(observed)//MIN+1)*MIN

def outcome(rows,start,horizon):
    first=rows.get(start)
    last=rows.get(start+(horizon-1)*MIN)
    if first is None or last is None:
        return None
    if int(first[6])!=start+MIN-1 or int(last[6])!=start+horizon*MIN-1:
        return None
    p,q=float(first[1]),float(last[4])
    if min(p,q)<=0 or not math.isfinite(p+q):
        return None
    return p,q,100*(q/p-1)

def refresh(fetch, symbols, now=None):
    now=int(time.time()*1000) if now is None else int(now)
    if not orderflow.DB.exists():
        return []
    errors=[]
    with closing(sqlite3.connect(orderflow.DB,timeout=5)) as db:
        init(db)
        db.commit()
        for symbol in symbols:
            # Up to one bounded minute-data request per symbol per refresh.
            pending=db.execute("""SELECT o.bucket,o.observed_ms,h.minutes
                FROM observations o CROSS JOIN
                (SELECT 15 AS minutes UNION ALL SELECT 60 UNION ALL SELECT 240) h
                LEFT JOIN outcomes_v1 r ON r.symbol=o.symbol AND r.bucket=o.bucket AND r.horizon=h.minutes
                WHERE o.symbol=? AND r.symbol IS NULL
                AND ((o.observed_ms / 60000 + 1)*60000 + h.minutes*60000)<=?
                ORDER BY o.observed_ms,h.minutes LIMIT 500""",(symbol,now)).fetchall()
            if not pending:
                continue
            start=entry_time(pending[0][1])
            limit_end=min(start+1000*MIN,now//MIN*MIN)
            eligible=[(bucket,entry_time(obs),h) for bucket,obs,h in pending if entry_time(obs)+h*MIN<=limit_end]
            if not eligible:
                continue
            end=max(t+h*MIN for _,t,h in eligible)
            try:
                data=fetch(symbol,start,end-1)
                if not isinstance(data,list):
                    raise ValueError("Invalid historical data")
                rows={int(r[0]):r for r in data if int(r[6])<now}
                result=[]
                for bucket,t,h in eligible:
                    x=outcome(rows,t,h)
                    if x is not None:
                        result.append((symbol,bucket,h,t,t+h*MIN,*x))
                with db:
                    db.executemany("INSERT OR IGNORE INTO outcomes_v1 VALUES (?,?,?,?,?,?,?,?)",result)
                if len(result)<len(eligible):
                    errors.append(symbol+": неполные минутные данные; повторим позже")
            except (RuntimeError,ValueError,KeyError,IndexError,TypeError,OverflowError) as exc:
                errors.append(symbol+": "+type(exc).__name__)
    return errors

def measure(pairs):
    signed=[direction*move for direction,move in pairs if direction in (-1,1)]
    n=len(signed)
    if not n:
        return "нет наблюдений"
    wins=sum(x>0 for x in signed)
    flat=sum(x==0 for x in signed)
    return f"N={n}, верное направление {100*wins/n:.1f}%, без изменения {flat}, среднее {sum(signed)/n:+.3f}%"

def report(symbols,errors=None):
    if not orderflow.DB.exists():
        return "📈 Проверка направления: наблюдений пока нет."
    import json
    lines=["📈 ALMAR 7.0 — проверка направления на новых наблюдениях"]
    with closing(sqlite3.connect(orderflow.DB,timeout=5)) as db:
        init(db)
        db.commit()
        for symbol in symbols:
            n=db.execute("SELECT COUNT(*) FROM observations WHERE symbol=?",(symbol,)).fetchone()[0]
            lines.append(f"\n{symbol} | наблюдений: {n}")
            for h in HORIZONS:
                rows=db.execute("""SELECT o.long_score,o.short_score,o.side,r.move_pct,o.metrics
                    FROM outcomes_v1 r JOIN observations o ON o.symbol=r.symbol AND o.bucket=r.bucket
                    WHERE r.symbol=? AND r.horizon=?""",(symbol,h)).fetchall()
                # Score difference is a hypothesis, not necessarily a signal.
                bias=[((1 if l>s else -1),m) for l,s,side,m,_ in rows if l!=s]
                strong=[((1 if l>s else -1),m) for l,s,side,m,_ in rows if l!=s and max(l,s)>=5]
                signals=[((1 if side=="LONG" else -1),m) for l,s,side,m,_ in rows if side in ("LONG","SHORT")]
                lines.append(f"{h} мин | оценено {len(rows)}/{n}")
                lines.append("  Перевес баллов: "+measure(bias))
                lines.append("  Оценка 5–6: "+measure(strong))
                lines.append("  Сигналы TREND 6: "+measure(signals))
                if h==60:
                    cvd=[]
                    for l,s,side,m,raw in rows:
                        v=json.loads(raw).get("cvd1_pct")
                        if isinstance(v,(int,float)) and math.isfinite(v) and v!=0:
                            cvd.append((1 if v>0 else -1,m))
                    lines.append("  Направление CVD 1ч: "+measure(cvd))
    if errors:
        lines.append("\nЧасть данных недоступна: "+"; ".join(errors))
    lines.append("\nЦена отсчёта — открытие первой полной минутной свечи после записи наблюдения, результат — закрытие через заданный интервал. Это точность направления, не прибыль сделок: комиссии, funding и стопы не учтены. Интервалы перекрываются, результаты зависимы; малые выборки ненадёжны. Правила сигналов не изменены.")
    return "\n".join(lines)

def self_test():
    assert entry_time(0)==MIN and entry_time(MIN+1)==2*MIN
    start=MIN
    rows={start:[start,100,102,99,101,10,start+MIN-1],
          start+14*MIN:[start+14*MIN,101,104,100,103,10,start+15*MIN-1]}
    p,q,m=outcome(rows,start,15)
    assert p==100 and q==103 and abs(m-3)<1e-9
    assert outcome(rows,start,60) is None
    assert "50.0%" in measure([(1,2),(-1,1)])
    with closing(sqlite3.connect(":memory:")) as db:
        init(db)
        db.execute("INSERT INTO outcomes_v1 VALUES (?,?,?,?,?,?,?,?)",("BTCUSDT",0,15,start,start+15*MIN,p,q,m))
        assert db.execute("SELECT COUNT(*) FROM outcomes_v1").fetchone()[0]==1
    from tempfile import TemporaryDirectory
    from pathlib import Path
    from unittest.mock import patch
    with TemporaryDirectory() as folder, patch.object(orderflow,"DB",Path(folder)/"test.sqlite3"):
        orderflow.save("BTCUSDT",0,99,5,1,"WAIT",{"cvd1_pct":10},observed=0)
        calls=[]
        def fetch(symbol,start,end):
            calls.append((start,end))
            return [[t,100,102,99,101,10,t+MIN-1] for t in range(start,end+1,MIN)]
        assert refresh(fetch,["BTCUSDT"],now=15*MIN)==[]
        assert not calls
        assert refresh(fetch,["BTCUSDT"],now=16*MIN)==[]
        assert calls==[(MIN,16*MIN-1)]
        assert "верное направление 100.0%" in report(["BTCUSDT"])
        with closing(sqlite3.connect(orderflow.DB)) as db:
            assert db.execute("SELECT horizon FROM outcomes_v1").fetchall()==[(15,)]
        refresh(fetch,["BTCUSDT"],now=16*MIN)
        assert len(calls)==1
        refresh(fetch,["BTCUSDT"],now=241*MIN)
        with closing(sqlite3.connect(orderflow.DB)) as db:
            assert db.execute("SELECT horizon FROM outcomes_v1 ORDER BY horizon").fetchall()==[(15,),(60,),(240,)]
