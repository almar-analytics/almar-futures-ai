"""Sampled depth persistence and trade-flow diagnostics, read-only."""
import collections
import math
import threading
import time
from decimal import Decimal
import orderflow

SYMBOLS=("BTCUSDT","TRUMPUSDT")
INTERVAL=30
MAX_AGE=90000
LOCK=threading.Lock()
HISTORY={s:collections.deque(maxlen=21) for s in SYMBOLS}

def snapshot(raw,now):
    stats=orderflow.book_flow(raw,now)
    result={"ts":int(raw["T"]),"mid":stats["mid"]}
    for side,level in (("bids","bid_level"),("asks","ask_level")):
        prices={Decimal(p):float(q) for p,q in raw[side]}
        key=Decimal(str(stats[level]))
        # Recover exact price key if float conversion rounded.
        key=min(prices,key=lambda p:abs(p-key))
        result[side]=prices
        result[side+"_top"]=key
    return result

def comparison(old,new,side):
    price=old[side+"_top"]
    current=new[side]
    previous=old[side][price]
    # Missing levels outside the visible depth are not evidence of removal.
    if not min(current)<=price<=max(current):
        return None
    return current.get(price,0.)/previous

def summarize(history,now):
    rows=[r for r in history if 0<=now-r["ts"]<=600000]
    if not rows or now-rows[-1]["ts"]>MAX_AGE:
        return {}
    last=rows[-1]
    out={"depth_samples":len(rows),"depth_sample_span":round((last["ts"]-rows[0]["ts"])/1000),
         "depth_last_ms":last["ts"]}
    for side in ("bids","asks"):
        key=last[side+"_top"]
        qty=last[side][key]
        out[side+"_price"]=float(key)
        out[side+"_value"]=float(key)*qty
        # Count how many recent snapshots show at least half today's quantity
        # at the same price. Do not assume continuous presence between samples.
        eligible=[r for r in rows if min(r[side])<=key<=max(r[side])]
        out[side+"_seen"]=sum(r[side].get(key,0.)>=.5*qty for r in eligible)
        out[side+"_eligible"]=len(eligible)
        if len(rows)>1 and 0<last["ts"]-rows[-2]["ts"]<=MAX_AGE:
            ratio=comparison(rows[-2],last,side)
            if ratio is not None:
                out[side+"_prev_ratio"]=ratio
    return out

def current(symbol):
    with LOCK:
        rows=list(HISTORY[symbol])
    return summarize(rows,int(time.time()*1000))

def run(fetch, on_sample=None):
    while True:
        started=time.monotonic()
        for s in SYMBOLS:
            try:
                raw=fetch(s)
                row=snapshot(raw,int(time.time()*1000))
                with LOCK:
                    hist=HISTORY[s]
                    previous=hist[-1] if hist else None
                    accepted=previous is None or row["ts"]>previous["ts"]
                    if accepted:
                        hist.append(row)
                if accepted and on_sample is not None:
                    try:
                        on_sample(s,previous,row)
                    except Exception as exc:
                        print("Level research: "+type(exc).__name__,flush=True)
            except (RuntimeError, OSError, ValueError, KeyError, TypeError, IndexError, ArithmeticError):
                pass
        time.sleep(max(1,INTERVAL-(time.monotonic()-started)))

def start(fetch,on_sample=None):
    threading.Thread(target=run,args=(fetch,on_sample),daemon=True,name="depth-sampler").start()

def flow_bias(flow):
    cvd=flow.get("cvd1_pct")
    large=flow.get("large_buy_pct")
    if not all(type(x) in (float,int) and math.isfinite(x) for x in (cvd,large)):
        return 0
    if cvd>=10 and large>=60: return 1
    if cvd<=-10 and large<=40: return -1
    return 0

def describe(symbol,stats,flow=None):
    lines=[symbol+" | крупные уровни стакана"]
    if not stats:
        lines.append("Нет свежих снимков. Мониторинг ещё набирает данные или связь недоступна.")
    else:
        lines.append(f"Снимков: {stats['depth_samples']}; интервал {stats['depth_sample_span']} сек.")
        for side,label in (("bids","Покупка"),("asks","Продажа")):
            lines.append(f"{label}: {stats[side+'_price']:.8g} (~{stats[side+'_value']:,.0f} USDT).")
            lines.append(f"На этом уровне ≥50% текущего объёма: {stats[side+'_seen']}/{stats[side+'_eligible']} доступных снимков.")
            ratio=stats.get(side+"_prev_ratio")
            if ratio is not None and ratio<=.2:
                lines.append(f"Предыдущий крупный уровень сократился на {(1-ratio)*100:.0f}% между двумя снимками.")
        lines.append("Сокращение может быть исполнением или отменой. Нельзя установить владельца, намерение или манипуляцию; между снимками возможны изменения.")
    if flow is not None:
        bias=flow_bias(flow)
        lines.append("Активные сделки: "+("согласованный перевес покупок" if bias==1 else "согласованный перевес продаж" if bias==-1 else "нет подтверждённого согласованного перевеса")+".")
        lines.append("Это CVD 1ч и верхние 5% агрегированных сделок выборки, не идентификация крупных кошельков.")
    lines.append("Исследование; не сигнал входа.")
    return "\n".join(lines)

def self_test():
    a={"T":1000,"bids":[["99.99","10"],["99.90","1"]],"asks":[["100.01","8"],["100.10","1"]]}
    b={"T":31000,"bids":[["99.99","1"],["99.90","1"]],"asks":[["100.01","8"],["100.10","1"]]}
    old,new=snapshot(a,1000),snapshot(b,31000)
    assert comparison(old,new,"bids")==.1
    d=summarize([old,new],31000)
    assert d["depth_samples"]==2 and d["asks_seen"]==2
    assert "90%" in describe("BTCUSDT",d)
    assert not summarize([old,new],200000)
    assert flow_bias({"cvd1_pct":12,"large_buy_pct":65})==1
    assert flow_bias({"cvd1_pct":12,"large_buy_pct":35})==0
    assert flow_bias({"cvd1_pct":-12,"large_buy_pct":35})==-1


FLOW_CACHE={}

def remember_flow(symbol,flow):
    with LOCK:
        FLOW_CACHE[symbol]=(int(time.time()*1000),dict(flow))

def report(symbol):
    now=int(time.time()*1000)
    with LOCK:
        cached=FLOW_CACHE.get(symbol)
    flow=None
    if cached and 0<=now-cached[0]<=900000:
        candidate=cached[1]
        if 0<=now-candidate.get("trade_time",0)<=900000:
            flow=candidate
    result=describe(symbol,current(symbol),flow)
    if flow is not None:
        result+=f"\nДанные активных сделок: возраст последней записи {(now-flow['trade_time'])//1000} сек."
    else:
        result+="\nНет свежей выборки активных сделок."
    return result
