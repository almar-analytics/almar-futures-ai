"""Read-only order flow diagnostics and prospective observations."""
import math
import json
import sqlite3
import time
from pathlib import Path

DB=Path(__file__).with_name("market_observations.sqlite3")
STEP=900000

def candle_flow(rows):
    window=rows[-96:]
    if len(window)!=96 or any(y[0]-x[0]!=STEP for x,y in zip(window,window[1:])):
        raise ValueError("Missing candles")
    def delta(rs):
        q=sum(float(x[7]) for x in rs)
        b=sum(float(x[10]) for x in rs)
        if not math.isfinite(q+b) or q<=0 or not 0<=b<=q:
            raise ValueError("Invalid candle volume")
        return 2*b-q,100*(2*b-q)/q
    volume=sum(float(x[5]) for x in window)
    quote=sum(float(x[7]) for x in window)
    if not math.isfinite(volume+quote) or min(volume,quote)<=0:
        raise ValueError("Invalid VWAP volume")
    d1,p1=delta(window[-4:])
    d4,p4=delta(window[-16:])
    vwap=quote/volume
    close=float(window[-1][4])
    return dict(vwap=vwap,vwap_gap=100*(close/vwap-1),cvd1=d1,cvd1_pct=p1,cvd4=d4,cvd4_pct=p4)

def book_flow(data,now):
    if abs(now-int(data["T"]))>15000:
        raise ValueError("Stale book")
    bids=sorted([(float(p),float(q)) for p,q in data["bids"]],reverse=True)
    asks=sorted([(float(p),float(q)) for p,q in data["asks"]])
    if not bids or not asks or any(not math.isfinite(p+q) or p<=0 or q<=0 for p,q in bids+asks):
        raise ValueError("Invalid depth")
    bid,ask=bids[0][0],asks[0][0]
    if ask<=bid: raise ValueError("Crossed book")
    mid=(bid+ask)/2
    # Use equal distance on both sides, limited by available depth.
    band=min(.001,(mid-bids[-1][0])/mid,(asks[-1][0]-mid)/mid)
    b=sum(p*q for p,q in bids if p>=mid*(1-band)-mid*1e-12)
    a=sum(p*q for p,q in asks if p<=mid*(1+band)+mid*1e-12)
    if band<=0 or min(a,b)<=0: raise ValueError("Insufficient symmetric depth")
    bp,bq=max(((p,q) for p,q in bids if p>=mid*(1-band)-mid*1e-12),key=lambda x:x[0]*x[1])
    ap,aq=max(((p,q) for p,q in asks if p<=mid*(1+band)+mid*1e-12),key=lambda x:x[0]*x[1])
    return dict(book_pct=100*b/(a+b),book_band=100*band,spread=100*(ask-bid)/mid,mid=mid,book_time=int(data["T"]),
                bid_level=bp,bid_notional=bp*bq,ask_level=ap,ask_notional=ap*aq)

def trade_flow(rows,now):
    if len(rows)<20: raise ValueError("Insufficient trades")
    rows=sorted(rows,key=lambda r:int(r["T"]))
    if abs(now-int(rows[-1]["T"]))>60000: raise ValueError("Stale trades")
    # Only last five minutes, max 500 aggregate records; NOT total market volume.
    rows=[r for r in rows if 0<=now-int(r["T"])<=300000]
    if len(rows)<20: raise ValueError("Insufficient recent trades")
    vals=[]
    for r in rows:
        q=float(r["p"])*float(r["q"])
        if not math.isfinite(q) or q<=0 or type(r["m"]) is not bool:
            raise ValueError("Invalid trade")
        vals.append((q,not r["m"]))
    ordered=sorted(q for q,b in vals)
    threshold=ordered[math.ceil(.95*len(ordered))-1]
    large=[(q,b) for q,b in vals if q>=threshold]
    total=sum(q for q,b in large)
    return dict(trade_n=len(vals),trade_seconds=(int(rows[-1]["T"])-int(rows[0]["T"]))/1000,
                large_threshold=threshold,large_n=len(large),large_buy_pct=100*sum(q for q,b in large if b)/total,
                trade_time=int(rows[-1]["T"]))

def collect(symbol,rows,fetch):
    out={}
    for name,fn in [
        ("candles",lambda:candle_flow(rows)),
        ("depth",lambda:book_flow(fetch("/fapi/v1/depth",{"symbol":symbol,"limit":100}),int(time.time()*1000))),
        ("trades",lambda:trade_flow(fetch("/fapi/v1/aggTrades",{"symbol":symbol,"limit":500}),int(time.time()*1000)))]:
        try: out.update(fn())
        except (RuntimeError,ValueError,KeyError,IndexError,TypeError,OverflowError,ZeroDivisionError):
            out[name+"_unavailable"]=True
    return out

def report(d):
    s="\n\n📊 ORDER FLOW — дополнительная диагностика"
    if "vwap" in d:
        s+=f"\nVWAP за 24ч: {d['vwap']:.8g} USDT; закрытие выше/ниже на {d['vwap_gap']:+.2f}%."
        s+=f"\nCVD за 1ч: {d['cvd1']:+,.0f} USDT ({d['cvd1_pct']:+.1f}% объёма)."
        s+=f"\nCVD за 4ч: {d['cvd4']:+,.0f} USDT ({d['cvd4_pct']:+.1f}% объёма)."
        s+="\nCVD показывает перевес активных покупок (+) или продаж (−) на закрытых свечах."
    else: s+="\nVWAP/CVD: нет данных."
    if "book_pct" in d:
        s+=f"\nСтакан (±{d['book_band']:.3f}%): заявки купить {d['book_pct']:.1f}% / продать {100-d['book_pct']:.1f}% по сумме USDT."
        s+=f"\nСпред: {d['spread']:.4f}%."
        if "bid_level" in d:
            s+=f"\nКрупнейшие уровни в снимке: покупка {d['bid_level']:.8g} (~{d['bid_notional']:,.0f} USDT), продажа {d['ask_level']:.8g} (~{d['ask_notional']:,.0f} USDT). Не гарантированные уровни поддержки/сопротивления."
    else: s+="\nСтакан: нет свежих данных."
    if "large_buy_pct" in d:
        s+=f"\nКрупные агрегированные сделки: от {d['large_threshold']:,.0f} USDT (верхние 5% выборки); покупка {d['large_buy_pct']:.1f}% их объёма."
        s+=f"\nВыборка: {d['trade_n']} записей за {d['trade_seconds']:.1f} сек., не весь рынок."
    else: s+="\nКрупные сделки: нет свежей выборки."
    return s+"\nСтакан изменяется и заявки могут отменяться. Эти показатели не повышают баллы стратегии и не доказывают направление."

def save(symbol,candle,price,long_score,short_score,side,d,observed=None):
    ts=int(time.time()*1000) if observed is None else observed
    with sqlite3.connect(DB,timeout=5) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS observations (
          symbol TEXT, bucket INTEGER, observed_ms INTEGER, candle_ms INTEGER,
          price REAL, long_score INTEGER, short_score INTEGER, side TEXT, metrics TEXT,
          PRIMARY KEY(symbol,bucket))""")
        db.execute("INSERT OR IGNORE INTO observations VALUES (?,?,?,?,?,?,?,?,?)",
                   (symbol,ts//STEP,ts,candle,price,long_score,short_score,side,json.dumps(d,allow_nan=False)))

def count_report():
    if not DB.exists(): return "Новых рыночных наблюдений пока нет."
    with sqlite3.connect(DB,timeout=5) as db:
        rows=db.execute("SELECT symbol,COUNT(*) FROM observations GROUP BY symbol").fetchall()
    return "Новые наблюдения Order Flow (не сделки): "+", ".join(f"{s}: {n}" for s,n in rows)

def self_test():
    rows=[[i*STEP,100,101,99,100,10,(i+1)*STEP-1,1000,10,6,600,0] for i in range(96)]
    d=candle_flow(rows)
    assert d["vwap"]==100 and d["cvd1"]==800 and d["cvd4_pct"]==20
    b=book_flow({"T":1000,"bids":[["99.99","2"],["99.8","2"]],"asks":[["100.01","1"],["100.2","1"]]},1000)
    assert 66<b["book_pct"]<67
    trades=[dict(p="100",q=str(i+1),m=False,T=1000) for i in range(20)]
    assert trade_flow(trades,1000)["large_buy_pct"]==100
