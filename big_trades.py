"""Large aggregate executions, persisted with nearby OI observations.
Public market data only; not actual individual opening/closing positions."""
import collections
import math
import queue
import sqlite3
import threading
import time
from pathlib import Path
from contextlib import closing
from datetime import datetime, timezone, timedelta

DB=Path(__file__).with_name("big_trades.sqlite3")
LIMITS={"BTCUSDT":500000,"TRUMPUSDT":50000}
PENDING=queue.Queue(maxsize=10000)
NOTICES=collections.deque(maxlen=100)
LOCK=threading.Lock()
DROPPED=0
LAST={}
INTERVAL=30
COOLDOWN=60_000

def clock(): return int(time.time()*1000)

def parse(d,now):
    if d.get("e")!="aggTrade" or d.get("s") not in LIMITS: return None
    s=d["s"]; ts=int(d["T"]); trade_id=int(d["a"])
    p,q=float(d["p"]),float(d["q"])
    if type(d["m"]) is not bool or min(p,q)<=0 or not math.isfinite(p*q): return None
    if not 0<=now-ts<=60000 or p*q<LIMITS[s]: return None
    return (s,trade_id,ts,"SELL" if d["m"] else "BUY",p,q,p*q)

def observe(d,now):
    global DROPPED
    try:
        event=parse(d,now)
        if event is not None: PENDING.put_nowait(event)
    except queue.Full:
        with LOCK: DROPPED+=1
    except (ValueError,KeyError,TypeError,OverflowError): pass

def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS big_trades_v1 (
        symbol TEXT, trade_id INTEGER, ts INTEGER, side TEXT,
        price REAL, qty REAL, amount REAL, oi_pct REAL,
        oi_before INTEGER, oi_after INTEGER, observed_ms INTEGER,
        PRIMARY KEY(symbol,trade_id))""")
    db.execute("CREATE INDEX IF NOT EXISTS big_trades_ts ON big_trades_v1(symbol,ts)")

def parse_oi(data,symbol,now):
    if data.get("symbol")!=symbol: return None
    ts=int(data["time"]); value=float(data["openInterest"])
    if not 0<=now-ts<=30000 or not math.isfinite(value) or value<=0: return None
    return ts,value

def context(ts,history):
    before=[(t,v) for t,v in history if 0<=ts-t<=90000]
    after=[(t,v) for t,v in history if 0<=t-ts<=90000]
    if not before or not after: return None,None,None
    a,b=max(before),min(after)
    if a[0]>=b[0]: return None,None,None
    return 100*(b[1]/a[1]-1),a[0],b[0]

def interpretation(side,oi):
    if oi is None or abs(oi)<.01: return "Открытие/закрытие позиций не определено."
    if oi>0:
        return "OI вырос: возможен набор позиций; агрессор "+("покупатель." if side=="BUY" else "продавец.")
    return "OI снизился: возможны закрытия позиций; агрессор "+("покупатель." if side=="BUY" else "продавец.")

def message(event,oi,a,b):
    s,i,ts,side,p,q,amount=event
    fmt=datetime.fromtimestamp(ts/1000,timezone(timedelta(hours=5))).strftime("%d.%m %H:%M:%S")
    return (f"🐋 BIG TRADE | {s}\n{fmt} UTC+5\n"
            +("🟢 Активная покупка" if side=="BUY" else "🔴 Активная продажа")
            +f"\nОбъём исполнения: {amount:,.0f} USDT\nЦена: {p:.8g}"
            +("\nOI: нет сопоставимых снимков." if oi is None else f"\nOI вокруг события: {oi:+.3f}% за {(b-a)/1000:.0f} сек.")
            +"\n"+interpretation(side,oi)
            +"\nАгрегированное исполнение, не размер позиции/маржи. OI всего рынка, не конкретного трейдера. Не сигнал входа.")

def persist(db,event,history,now):
    oi,a,b=context(event[2],history)
    cursor=db.execute("INSERT OR IGNORE INTO big_trades_v1 VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      (*event,oi,a,b,now))
    return message(event,oi,a,b) if cursor.rowcount else None

def worker(fetch):
    global DROPPED
    history={s:collections.deque(maxlen=12) for s in LIMITS}
    while True:
        started=time.monotonic()
        for s in LIMITS:
            try:
                oi=parse_oi(fetch(s),s,clock())
                if oi and (not history[s] or oi[0]>history[s][-1][0]): history[s].append(oi)
            except (RuntimeError,ValueError,KeyError,TypeError,OverflowError,OSError): pass
        batch=[]
        while len(batch)<10000:
            try: batch.append(PENDING.get_nowait())
            except queue.Empty: break
        now=clock()
        try:
            with closing(sqlite3.connect(DB,timeout=5)) as db:
                init(db)
                candidates={}
                with db:
                    for event in batch:
                        s=event[0]
                        # Allow a following OI sample; don't defer forever.
                        if (not history[s] or history[s][-1][0]<event[2]) and now-event[2]<90000:
                            try: PENDING.put_nowait(event)
                            except queue.Full:
                                with LOCK: DROPPED+=1
                            continue
                        notice=persist(db,event,history[s],now)
                        if notice and now-event[2]<=120000 and (s not in candidates or event[6]>candidates[s][0]):
                            candidates[s]=(event[6],notice)
                    db.execute("DELETE FROM big_trades_v1 WHERE ts<?",(now-90*86400000,))
                with LOCK:
                    for s,(_,notice) in candidates.items():
                        if now-LAST.get(s,-COOLDOWN)>=COOLDOWN:
                            NOTICES.append((now,notice)); LAST[s]=now
        except (OSError,sqlite3.Error) as exc:
            with LOCK: DROPPED+=len(batch)
            print("Big trades storage: "+type(exc).__name__,flush=True)
        time.sleep(max(1,INTERVAL-(time.monotonic()-started)))

def start(fetch):
    threading.Thread(target=worker,args=(fetch,),daemon=True,name="big-trades").start()

def drain():
    now=clock()
    with LOCK:
        result=[m for t,m in NOTICES if 0<=now-t<=120000]
        NOTICES.clear()
    return result

def report(symbols,now=None):
    now=clock() if now is None else now
    lines=["🐋 BIG TRADE | последние 15 минут"]
    if not DB.exists(): return "\n".join(lines+["База ещё не создана."])
    with closing(sqlite3.connect(DB,timeout=5)) as db:
        init(db);db.commit()
        for s in symbols:
            lines.append(f"\n{s} | порог {LIMITS[s]:,} USDT")
            for side,label in (("BUY","Покупки"),("SELL","Продажи")):
                n,total,largest,oi_n=db.execute("""SELECT COUNT(*),COALESCE(SUM(amount),0),
                    COALESCE(MAX(amount),0),COUNT(oi_pct) FROM big_trades_v1
                    WHERE symbol=? AND side=? AND ts BETWEEN ? AND ?""",(s,side,now-900000,now)).fetchone()
                lines.append(f"{label}: {n}, сумма {total:,.0f}, максимум {largest:,.0f} USDT; OI {oi_n}/{n}.")
    with LOCK: dropped=DROPPED
    lines.append(f"\nОчередь: {PENDING.qsize()}; потери при перегрузке/ошибке записи: {dropped} с запуска.")
    lines.append("Только полученные агрегированные исполнения Binance выше порога. При разрыве потока данные неполные. Уведомления не чаще 1/мин на монету; история до 90 дней. Не доказательство открытия LONG/SHORT.")
    return "\n".join(lines)

def self_test():
    d={"e":"aggTrade","s":"BTCUSDT","T":100000,"a":1,"p":"50000","q":"10","m":False}
    e=parse(d,100001)
    assert e[3]=="BUY" and e[6]==500000
    d["m"]=True
    assert parse(d,100001)[3]=="SELL"
    d["q"]="9"
    assert parse(d,100001) is None
    assert parse_oi({"symbol":"BTCUSDT","time":99000,"openInterest":"100"},"BTCUSDT",100000)==(99000,100)
    h=[(90000,100),(110000,101)]
    assert abs(context(100000,h)[0]-1)<1e-9
    assert context(100000,h[:1])==(None,None,None)
    with closing(sqlite3.connect(":memory:")) as db:
        init(db)
        assert "500,000" in persist(db,e,h,110000)
        assert persist(db,e,h,110001) is None
        assert db.execute("SELECT COUNT(*) FROM big_trades_v1").fetchone()[0]==1
