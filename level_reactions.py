"""Prospective sampled price reactions to previously visible liquidity zones."""
import math
import time
import sqlite3
from contextlib import closing
from datetime import datetime, timezone, timedelta
from pathlib import Path
from collections import deque
from threading import Lock
import liquidity_map

DB=Path(__file__).with_name("level_reactions.sqlite3")
NEAR=.001
MOVE=.001
HORIZON=300000
GRACE=90000
COOLDOWN=900000
LOCK=Lock()
NOTICES=deque(maxlen=20)

def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS approaches (
        symbol TEXT, side TEXT, ts INTEGER, zone_low REAL, zone_high REAL,
        quote_value REAL, mid REAL, result TEXT, end_mid REAL, end_ts INTEGER,
        PRIMARY KEY(symbol,side,ts))""")

def candidate(previous,current,side):
    dt=current["ts"]-previous["ts"]
    if not 0<dt<=GRACE: return None
    old,new=previous["mid"],current["mid"]
    # Freeze a zone identified in the previous snapshot, never pick it
    # after observing the outcome. Require approach from outside.
    for lo,hi,value,_ in liquidity_map.zones(previous,side):
        lo,hi=float(lo),float(hi)
        near,far=(lo,hi) if side=="asks" else (hi,lo)
        direction=1 if side=="asks" else -1
        before=direction*(near-old)/old
        after=direction*(near-new)/new
        if before>NEAR and after<=NEAR and direction*(new-far)/new<=0:
            return lo,hi,value
    return None

def classify(side,lo,hi,mid):
    # Endpoint classification, not an intraperiod touch/stop path.
    if side=="asks":
        if mid>=hi*(1+MOVE): return "through"
        if mid<=lo*(1-MOVE): return "away"
    else:
        if mid<=lo*(1-MOVE): return "through"
        if mid>=hi*(1+MOVE): return "away"
    return "near"

def process(db,symbol,previous,current):
    ts=current["ts"]; mid=current["mid"]; messages=[]
    for side,start,lo,hi in db.execute("SELECT side,ts,zone_low,zone_high FROM approaches WHERE symbol=? AND result IS NULL AND ts<=?",(symbol,ts-HORIZON)).fetchall():
        result=classify(side,lo,hi,mid) if ts-start<=HORIZON+GRACE else "missing"
        db.execute("UPDATE approaches SET result=?,end_mid=?,end_ts=? WHERE symbol=? AND side=? AND ts=?",
                   (result,mid if result!="missing" else None,ts,symbol,side,start))
    if previous is None: return messages
    for side in ("asks","bids"):
        zone=candidate(previous,current,side)
        if zone is None: continue
        last=db.execute("SELECT MAX(ts) FROM approaches WHERE symbol=? AND side=?",(symbol,side)).fetchone()[0]
        if last is not None and ts-last<COOLDOWN: continue
        lo,hi,value=zone
        db.execute("INSERT OR IGNORE INTO approaches VALUES (?,?,?,?,?,?,?,NULL,NULL,NULL)",(symbol,side,ts,lo,hi,value,mid))
        label="продажи" if side=="asks" else "покупки"
        dt=datetime.fromtimestamp(ts/1000,timezone(timedelta(hours=5))).strftime("%H:%M:%S")
        messages.append(f"🔎 {symbol} | {dt} UTC+5\nЦена приблизилась к ранее видимой зоне {label} {lo:.8g}–{hi:.8g}.\nСередина стакана: {mid:.8g}; прежний объём ~{value:,.0f} USDT.\nЗаявки могли измениться. Наблюдение, не сигнал входа.")
    return messages

def observe(symbol,previous,current):
    with closing(sqlite3.connect(DB,timeout=5)) as db:
        init(db)
        with db: messages=process(db,symbol,previous,current)
    with LOCK: NOTICES.extend((current["ts"],m) for m in messages)

def drain():
    now=int(time.time()*1000)
    with LOCK:
        messages=[m for ts,m in NOTICES if 0<=now-ts<=120000]
        NOTICES.clear()
    return messages

def report(symbols):
    if not DB.exists(): return "Реакции на зоны: наблюдения ещё не накоплены."
    lines=["📊 Реакции цены через 5 мин после приближения к ранее видимой зоне"]
    with closing(sqlite3.connect(DB,timeout=5)) as db:
        init(db);db.commit()
        for symbol in symbols:
            lines.append("\n"+symbol)
            for side,label in (("asks","Зоны продажи"),("bids","Зоны покупки")):
                counts=dict(db.execute("SELECT result,COUNT(*) FROM approaches WHERE symbol=? AND side=? GROUP BY result",(symbol,side)))
                lines.append(f"{label}: дальше за зоной {counts.get('through',0)}, отошла от зоны {counts.get('away',0)}, рядом {counts.get('near',0)}, нет данных {counts.get('missing',0)}, ожидают {counts.get(None,0)}.")
    lines.append("\nПорог приближения и реакции 0,1%. Снимки каждые ~30 сек; итог через 5–6,5 мин. Отсутствует подтверждение фактического касания/исполнения заявок. Выборка исследовательская, не доказывает прибыльность.")
    return "\n".join(lines)

def self_test():
    from decimal import Decimal as D
    old={"ts":1000,"mid":100.,"asks":{D("100.2"):100,D("100.3"):10},"bids":{D("99.8"):100}}
    new={**old,"ts":31000,"mid":100.15}
    assert candidate(old,new,"asks")[:2]==(100.2,100.2)
    assert candidate(old,new,"bids") is None
    assert classify("asks",100.2,100.2,100.4)=="through"
    assert classify("asks",100.2,100.2,100.)=="away"
    assert classify("bids",99.8,99.8,99.6)=="through"
    with closing(sqlite3.connect(":memory:")) as db:
        init(db)
        assert len(process(db,"BTCUSDT",old,new))==1
        process(db,"BTCUSDT",new,{**new,"ts":331000,"mid":100.4})
        assert db.execute("SELECT result FROM approaches").fetchone()[0]=="through"
        assert not process(db,"BTCUSDT",old,new)
