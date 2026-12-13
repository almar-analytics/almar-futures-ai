"""Fixed research comparisons by observed market regime. No trading changes."""
import json
import math
import sqlite3
import statistics as st
import time
from contextlib import closing
import orderflow
import forecast_review

HORIZON=60
DAYS=90
REGIMES={"выраженный тренд вверх":"рост","выраженный тренд вниз":"падение",
         "возможный боковик":"боковик","переходный рынок":"переходный",
         "направление неясно":"переходный"}
GROUPS=("рост","падение","боковик","переходный","высокая волатильность","остальная волатильность")

def number(x):
    return type(x) in (int,float) and math.isfinite(x)

def volatility(rows):
    # RMS of 16 recent 15-minute log returns vs preceding 96.
    if len(rows)<113: return None
    rows=rows[-113:]
    if any(int(b[0])-int(a[0])!=900000 for a,b in zip(rows,rows[1:])):
        return None
    prices=[float(r[4]) for r in rows]
    if any(not number(p) or p<=0 for p in prices): return None
    changes=[math.log(b/a) for a,b in zip(prices,prices[1:])]
    base=math.sqrt(st.mean(x*x for x in changes[:96]))
    recent=math.sqrt(st.mean(x*x for x in changes[96:]))
    return recent/base if base>0 else None

def sign(x):
    return 1 if x>0 else -1 if x<0 else 0

def directions(l,s,d):
    score=sign(l-s)
    cvd=d.get("cvd1_pct")
    cvd=sign(cvd) if number(cvd) else 0
    book=d.get("book_pct")
    book=sign(book-50) if number(book) else 0
    large=d.get("large_buy_pct")
    large=sign(large-50) if number(large) else 0
    return (score,cvd,book,large,score if score==cvd else 0)

NAMES=("Баллы","CVD 1ч","Стакан","Крупные сделки","Баллы+CVD")

def cohorts(rows):
    groups={g:[] for g in GROUPS}
    free=-1
    for obs,l,s,raw,move in rows:
        try:
            d=json.loads(raw)
            if not isinstance(d,dict): continue
        except (ValueError,TypeError):
            continue
        regime=REGIMES.get(d.get("regime"))
        vol=d.get("volatility_ratio_v1")
        if regime is None and not number(vol): continue
        entry=forecast_review.entry_time(obs)
        if entry<free: continue
        free=entry+HORIZON*60000
        # Missing outcomes still reserve their interval.
        if not number(move) or move==0: continue
        record=(directions(l,s,d),move)
        if regime: groups[regime].append(record)
        if number(vol) and vol>=0:
            groups["высокая волатильность" if vol>=1.5 else "остальная волатильность"].append(record)
    return groups

def metric(records,i):
    pairs=[(dirs[i],move) for dirs,move in records if dirs[i]]
    n=len(pairs)
    if not n: return "N=0"
    hit=100*sum(d*m>0 for d,m in pairs)/n
    up=sum(m>0 for _,m in pairs)
    baseline=100*max(up,n-up)/n
    return f"N={n}, верно {hit:.0f}%, базовый максимум {baseline:.0f}%"+(" (мало данных)" if n<30 else "")

def report(symbol,now=None):
    if not orderflow.DB.exists(): return symbol+" | пока нет наблюдений."
    now=int(time.time()*1000) if now is None else now
    with closing(sqlite3.connect(orderflow.DB,timeout=5)) as db:
        forecast_review.init(db);db.commit()
        rows=db.execute("""SELECT o.observed_ms,o.long_score,o.short_score,o.metrics,r.move_pct
            FROM observations o LEFT JOIN outcomes_v1 r
            ON r.symbol=o.symbol AND r.bucket=o.bucket AND r.horizon=?
            WHERE o.symbol=? AND o.observed_ms>=?
            AND ((o.observed_ms/60000+1)*60000+?*60000)<=?
            ORDER BY o.observed_ms,o.bucket""",(HORIZON,symbol,now-DAYS*86400000,HORIZON,now)).fetchall()
    groups=cohorts(rows)
    lines=[symbol+" | режимы рынка, прогноз направления на 1ч",
           "Последние 90 дней, неперекрывающиеся интервалы; без неизменившейся цены."]
    for group,records in groups.items():
        lines.append(f"\n{group.capitalize()} | N={len(records)}")
        if records:
            lines.extend(f"{name}: {metric(records,i)}" for i,name in enumerate(NAMES))
        else:
            lines.append("Нет оценённых наблюдений.")
    lines.append("\nБазовый максимум — лучший из постоянных направлений рост/падение задним числом на тех же исходах, не прогноз. Волатильность: RMS изменений 4ч ≥1,5× предыдущих 24ч; эта разбивка отдельная от тренда. Старые записи без метрики волатильности исключены из неё. N<30 — малая выборка; даже большее N не доказывает преимущество. Не прибыль, не торговый сигнал.")
    return "\n".join(lines)

def self_test():
    assert directions(3,1,{"cvd1_pct":4,"book_pct":40,"large_buy_pct":60})==(1,1,-1,1,1)
    raw='{"regime":"возможный боковик","volatility_ratio_v1":2,"cvd1_pct":4}'
    groups=cohorts([(0,2,1,raw,1),(900000,2,1,raw,-1),(3600000,2,1,raw,-1)])
    assert len(groups["боковик"])==2 and len(groups["высокая волатильность"])==2
    assert "верно 50%" in metric(groups["боковик"],0)
    assert "базовый максимум 50%" in metric(groups["боковик"],0)
    rows=[[i*900000,0,0,0,100*math.exp(.001*i)] for i in range(113)]
    assert abs(volatility(rows)-1)<1e-8
    assert volatility(rows[:-1]) is None
    from tempfile import TemporaryDirectory
    from pathlib import Path
    from unittest.mock import patch
    with TemporaryDirectory() as folder, patch.object(orderflow,"DB",Path(folder)/"regime.sqlite3"):
        orderflow.save("BTCUSDT",0,100,2,1,"WAIT",json.loads(raw),observed=0)
        with closing(sqlite3.connect(orderflow.DB)) as db:
            forecast_review.init(db)
            db.execute("INSERT INTO outcomes_v1 VALUES (?,?,?,?,?,?,?,?)",("BTCUSDT",0,60,60000,3660000,100,101,1))
            db.commit()
        assert "Боковик | N=1" in report("BTCUSDT",3660000)
