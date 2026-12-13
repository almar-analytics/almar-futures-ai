"""Compare subsequent price moves after high volume vs normal volume.
Descriptive research only; never changes trade or learning rules."""
import json
import math
import sqlite3
import statistics as st
import time
from contextlib import closing
from datetime import datetime, timezone, timedelta
import orderflow
import forecast_review

VOLUME_LIMIT=3.0
DAYS=90
MIN_GROUP=30

def classify(raw):
    try:
        value=json.loads(raw).get("volume_ratio")
        if type(value) in (float,int) and math.isfinite(value) and value>=0:
            return "high" if value>=VOLUME_LIMIT else "normal"
    except (ValueError,TypeError,AttributeError):
        pass
    return None

def cohorts(rows):
    # Choose chronologically, before looking at future price outcomes.
    # Enforce non-overlap across BOTH groups, not just within each group.
    groups={"high":[],"normal":[]}
    free=-1
    unknown=overlap=0
    for entry,exit,raw,move in rows:
        group=classify(raw)
        if group is None:
            unknown+=1
            continue
        if entry<free:
            overlap+=1
            continue
        free=exit
        if move is not None and math.isfinite(move):
            groups[group].append(move)
    return groups,unknown,overlap

def describe(values):
    n=len(values)
    if not n:
        return "N=0 — пока нет данных"
    return (f"N={n}; медианное движение {st.median(abs(v) for v in values):.3f}%; "
            f"рост {100*sum(v>0 for v in values)/n:.0f}%, "
            f"падение {100*sum(v<0 for v in values)/n:.0f}%, "
            f"без изменения {100*sum(v==0 for v in values)/n:.0f}%")

def report(symbols,now=None):
    if not orderflow.DB.exists():
        return "Исследование объёмов: пока нет наблюдений."
    now=int(time.time()*1000) if now is None else int(now)
    tz=timezone(timedelta(hours=5))
    lines=["📊 ALMAR | Что происходит после высокого объёма?",
           "Сравнение: ≥3x медианы предыдущих 20 свечей против <3x. Последние 90 дней, только сохранённые наблюдения."]
    with closing(sqlite3.connect(orderflow.DB,timeout=5)) as db:
        forecast_review.init(db);db.commit()
        for symbol in symbols:
            lines.append("\n"+symbol)
            for h in forecast_review.HORIZONS:
                # Include all eligible observations, even if outcome not loaded.
                # This makes the non-overlap schedule independent of outcome availability.
                rows=db.execute("""SELECT o.observed_ms,o.metrics,r.move_pct
                    FROM observations o LEFT JOIN outcomes_v1 r
                    ON r.symbol=o.symbol AND r.bucket=o.bucket AND r.horizon=?
                    WHERE o.symbol=? AND o.observed_ms>=?
                    AND ((o.observed_ms / 60000 + 1)*60000 + ?*60000)<=?
                    ORDER BY o.observed_ms,o.bucket""",
                    (h,symbol,now-DAYS*86400000,h,now)).fetchall()
                intervals=[(forecast_review.entry_time(t),forecast_review.entry_time(t)+h*60000,raw,m)
                           for t,raw,m in rows]
                groups,unknown,overlap=cohorts(intervals)
                high,normal=groups["high"],groups["normal"]
                lines.append(f"{h} мин:")
                lines.append("  Высокий: "+describe(high))
                lines.append("  Остальной: "+describe(normal))
                lines.append(f"  Без метрики: {unknown}; исключено пересечений: {overlap}.")
                if min(len(high),len(normal))<MIN_GROUP:
                    lines.append("  Мало данных для сравнения.")
                else:
                    a=st.median(abs(v) for v in high)
                    b=st.median(abs(v) for v in normal)
                    lines.append(f"  Разница медианного движения: {a-b:+.3f} п.п. (описательная).")
    lines.append("\nМедиана движения — типичный размер изменения без учёта направления. Цена отсчёта — первая полная минута после записи. Интервалы внутри монеты и горизонта не пересекаются, но это не делает наблюдения независимыми. Не учтены комиссии, funding, режим рынка и другие факторы. Не торговый сигнал и не доказательство преимущества.")
    return "\n".join(lines)

def self_test():
    high='{"volume_ratio":3}'
    normal='{"volume_ratio":2.99}'
    assert classify(high)=="high" and classify(normal)=="normal"
    assert classify("{}") is None and classify('{"volume_ratio":true}') is None
    groups,unknown,overlap=cohorts([(0,15,high,1),(5,20,normal,5),
                                   (15,30,normal,None),(20,35,high,7),
                                   (30,45,"{}",3),(35,50,normal,-2)])
    assert groups=={"high":[1],"normal":[-2]} and unknown==1 and overlap==2
    assert "1.500%" in describe([1,-2])
    from tempfile import TemporaryDirectory
    from pathlib import Path
    from unittest.mock import patch
    with TemporaryDirectory() as folder, patch.object(orderflow,"DB",Path(folder)/"research.sqlite3"):
        orderflow.save("BTCUSDT",0,100,2,1,"WAIT",{"volume_ratio":4},observed=0)
        with closing(sqlite3.connect(orderflow.DB)) as db:
            forecast_review.init(db)
            db.execute("INSERT INTO outcomes_v1 VALUES (?,?,?,?,?,?,?,?)",("BTCUSDT",0,15,60000,960000,100,101,1))
            db.commit()
        result=report(["BTCUSDT"],now=960000)
        assert "Высокий: N=1" in result and "Остальной: N=0" in result
