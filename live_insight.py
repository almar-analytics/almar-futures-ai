"""ALMAR 10 descriptive alerts, optional public liquidation feed, saved forecasts."""
import collections
import json
import math
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timezone, timedelta
import learning
import big_trades
import risk_alerts
import orderflow
import forecast_review

LOCK=threading.Lock()
EVENTS=collections.deque(maxlen=50000)
SEEN=set()
STATE={"connected":False,"since":0,"heartbeat":{},"status":"не запущен"}
SYMBOLS=("BTCUSDT","TRUMPUSDT")
WINDOW=900000
ALERTED={}

def parse_event(data,now):
    if data.get("e")!="forceOrder":
        return None
    o=data["o"]
    if o["s"] not in SYMBOLS or o["S"] not in ("SELL","BUY"):
        return None
    ts=int(o["T"])
    qty,price=float(o["z"]),float(o["ap"])
    amount=qty*price
    if not 0<=now-ts<=WINDOW or min(qty,price)<=0 or not math.isfinite(amount):
        return None
    # Reported cumulative fill snapshot, not an exhaustive execution feed.
    return (ts,o["s"],"LONG" if o["S"]=="SELL" else "SHORT",amount,str(o["q"]),str(o["p"]))

def on_message(ws,message):
    try:
        d=json.loads(message)["data"]
        now=int(time.time()*1000)
        if d.get("e")=="markPriceUpdate":
            risk_alerts.observe(d,now)
        if d.get("e")=="aggTrade":
            big_trades.observe(d,now)
            return
        with LOCK:
            if d.get("e")=="markPriceUpdate" and d.get("s") in SYMBOLS and abs(now-int(d["E"]))<=15000:
                STATE["heartbeat"][d["s"]]=now
            event=parse_event(d,now)
            while EVENTS and (len(EVENTS)>=50000 or EVENTS[0][0]<now-WINDOW):
                SEEN.discard(EVENTS.popleft())
            if event is not None and event not in SEEN:
                EVENTS.append(event); SEEN.add(event)
    except (ValueError,KeyError,TypeError,OverflowError):
        return

def opened(ws):
    with LOCK:
        STATE.update(connected=True,since=int(time.time()*1000),heartbeat={},status="подключён")
def closed(ws,*args):
    risk_alerts.reset()
    with LOCK:
        STATE.update(connected=False,status="переподключение",heartbeat={})
def run_stream():
    try:
        import websocket
    except ImportError:
        with LOCK: STATE["status"]="не установлен websocket-client"
        return
    streams="/".join(s.lower()+suffix for s in SYMBOLS for suffix in ("@forceOrder","@markPrice@1s","@aggTrade"))
    url="wss://fstream.binance.com/market/stream?streams="+streams
    delay=5
    while True:
        started=time.monotonic()
        try:
            ws=websocket.WebSocketApp(url,on_open=opened,on_message=on_message,on_close=closed,
                                      on_error=lambda ws,e:closed(ws))
            ws.run_forever(ping_interval=30,ping_timeout=10)
        except Exception:
            closed(None)
        delay=5 if time.monotonic()-started>60 else min(60,delay*2)
        time.sleep(delay)

def start():
    threading.Thread(target=run_stream,daemon=True,name="liquidations").start()

def liquidation_report():
    now=int(time.time()*1000)
    with LOCK:
        state={**STATE,"heartbeat":dict(STATE["heartbeat"])}
        rows=[r for r in EVENTS if now-WINDOW<=r[0]<=now]
    lines=["Ликвидации | последние 15 минут", "Поток: "+state["status"]]
    for s in SYMBOLS:
        fresh=state["connected"] and now-state["heartbeat"].get(s,0)<=15000
        if not fresh:
            lines.append(s+": поток не подтверждён, данные неполные.")
        else:
            seconds=min(900,max(0,(now-state["since"])//1000))
            lines.append(f"{s}: текущее подключение {seconds} сек. в окне 15 мин.")
        for side in ("LONG","SHORT"):
            vals=[r[3] for r in rows if r[1]==s and r[2]==side]
            lines.append(f"{side}: {len(vals)} полученных снимков; крупнейший ~{max(vals):,.0f} USDT." if vals else side+": снимков не получено.")
    lines.append("Binance передаёт выборочные снимки, а не все ликвидации. Отсутствие сообщений не означает отсутствие ликвидаций. После перезапуска окно набирается заново.")
    return "\n".join(lines)

def anomaly(symbol,rows,insight):
    o,p=float(rows[-1][1]),float(rows[-1][4])
    move=100*(p/o-1)
    ratio=insight.get("volume_ratio")
    threshold=1 if symbol=="BTCUSDT" else 2
    notes=[]
    if abs(move)>=threshold: notes.append(f"цена за 15 мин {move:+.2f}%")
    if ratio is not None and ratio>=3: notes.append(f"объём {ratio:.1f}x медианы")
    return notes

def compact_liquidations(symbol,now=None):
    now=int(time.time()*1000) if now is None else now
    with LOCK:
        connected=STATE["connected"]
        since=STATE["since"]
        heartbeat=STATE["heartbeat"].get(symbol,0)
        rows=[r for r in EVENTS if r[1]==symbol and now-WINDOW<=r[0]<=now]
    l=sum(r[2]=="LONG" for r in rows)
    s=sum(r[2]=="SHORT" for r in rows)
    fresh=connected and 0<=now-heartbeat<=15000
    coverage=min(900,max(0,(now-since)//1000)) if fresh else 0
    status="поток неполный/не подтверждён" if not fresh else f"подключение {coverage}/900 сек"
    return f"Ликвидации за последние 15 мин: LONG {l} | SHORT {s} (снимки, не полный рынок; {status})."

def alert(symbol,stamp,notes,brief,move,ratio,now=None):
    now=int(time.time()*1000) if now is None else now
    if not notes or ALERTED.get(symbol)==stamp or not 0<=now-stamp<=120000:
        return None
    ALERTED[symbol]=stamp
    activity=f"Цена за свечу 15м: {move:+.2f}%."
    activity+="\n"+(f"Объём: {ratio:.1f}x медианы." if ratio is not None else "Объём: нет данных.")
    return ("⚠ Необычная активность\n"+brief+"\n\n"+activity+"\n"+
            compact_liquidations(symbol,now)+"\nАномалия сама по себе не сигнал входа.")

def forecast(symbols):
    if not orderflow.DB.exists(): return "ИИ: пока нет наблюдений."
    now=int(time.time()*1000)
    tz=timezone(timedelta(hours=5))
    fmt=lambda x:datetime.fromtimestamp(x/1000,tz).strftime("%d.%m %H:%M")
    lines=["🧠 ALMAR AI | исследовательский прогноз"]
    with closing(sqlite3.connect(orderflow.DB,timeout=5)) as db:
        learning.init(db);db.commit()
        for s in symbols:
            lines.append("\n"+s)
            for h in learning.HORIZONS:
                row=db.execute("""SELECT created_ms,entry_ms,probability,train_n
                FROM model_predictions_v1 WHERE symbol=? AND horizon=? AND model=?
                AND created_ms<=? AND entry_ms+? > ? ORDER BY entry_ms DESC LIMIT 1""",
                (s,h,learning.MODEL,now,h*forecast_review.MIN,now)).fetchone()
                if row is None:
                    lines.append(f"{h} мин: нет активного прогноза. /learn — готовность модели.")
                    continue
                created,entry,p,n=row
                direction="рост" if p>.5 else "падение" if p<.5 else "нейтрально"
                lines.append(f"{h} мин: {direction}; оценка роста {p*100:.0f}%.")
                lines.append(f"Записан {fmt(created)}, до {fmt(entry+h*forecast_review.MIN)} (UTC+5); обучение N={n}.")
    lines.append("\nОценка модели условна и ещё не подтверждена. Не вероятность прибыли и не сигнал сделки.")
    return "\n".join(lines)

def self_test():
    e={"e":"forceOrder","o":{"s":"BTCUSDT","S":"SELL","T":1000,"z":"2","ap":"100","q":"2","p":"101"}}
    assert parse_event(e,1000)[2:4]==("LONG",200.)
    assert parse_event(e,1000+WINDOW+1) is None
    e["o"]["S"]="BUY"
    assert parse_event(e,1000)[2]=="SHORT"
    assert len(anomaly("BTCUSDT",[[0,100,103,99,102]],{"volume_ratio":4}))==2
    assert not anomaly("TRUMPUSDT",[[0,100,102,99,101]],{"volume_ratio":1})

    stamp=2000000
    notice=alert("BTCUSDT",stamp,["volume"],"BTC/USDT\n⚪ ЖДАТЬ\nLONG 3/6 | SHORT 1/6",.25,11.9,now=stamp+1)
    assert "11.9x" in notice and "+0.25%" in notice and "LONG 3/6" in notice
    assert "снимки, не полный рынок" in notice and "поток неполный" in notice
    assert alert("BTCUSDT",stamp,["volume"],"test",.25,11.9,now=stamp+2) is None
    assert alert("TRUMPUSDT",stamp,["volume"],"test",.25,11.9,now=stamp+120001) is None
    ALERTED.clear()
