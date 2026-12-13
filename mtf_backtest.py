"""MTF v1: fixed testable interpretation of 4h direction / 30m zones / 5m reaction.
Historical OHLC simulation only. Does not modify live strategy or send orders."""
import argparse
import math
import time
from datetime import datetime,timezone
import bot
import backtest

M5=300000
M30=6*M5
H4=48*M5
DAY=86400000
HOLD=144  # 12 hours
MAX_ZONE_AGE=48 # 24h of 30m bars

def ema_update(old,x,n):
    return x if old is None else old+2/(n+1)*(x-old)

def trend_series(rows):
    out=[]; fast=slow=long=None
    for i,r in enumerate(rows):
        p=float(r[4])
        fast=ema_update(fast,p,20);slow=ema_update(slow,p,50);long=ema_update(long,p,200)
        side=1 if p>long and fast>slow else -1 if p<long and fast<slow else 0
        out.append(side if i>=299 else 0)
    return out

def zones_at(rows,j,side):
    # Pivot at k is known only after TWO later 30m candles have closed.
    zones=[]
    for k in range(j-2,max(1,j-MAX_ZONE_AGE)-1,-1):
        if k<2: break
        o,h,l,c=map(float,rows[k][1:5])
        other=[rows[t] for t in (k-2,k-1,k+1,k+2)]
        if side==1 and all(l<float(r[3]) for r in other):
            lo,hi=l,min(o,c)
        elif side==-1 and all(h>float(r[2]) for r in other):
            lo,hi=max(o,c),h
        else: continue
        if not 0<lo<hi: continue
        # Discard zones broken by any subsequent closed 30m candle.
        closes=[float(r[4]) for r in rows[k+1:j+1]]
        if (min(closes)<lo if side==1 else max(closes)>hi): continue
        if any(max(lo,a)<=min(hi,b) for a,b in zones): continue
        zones.append((lo,hi))
        if len(zones)==4: break
    return zones

def reaction(row,previous,zones,side):
    o,h,l,c=map(float,row[1:5]);prev=float(previous[4])
    for lo,hi in zones:
        if side==1 and prev>hi and l<=hi and l>=lo and c>hi and c>o:
            stop=min(lo,l)*(1-.0005)
        elif side==-1 and prev<lo and h>=lo and h<=hi and c<lo and c<o:
            stop=max(hi,h)*(1+.0005)
        else: continue
        risk=side*(c-stop)
        if .0015*c<=risk<=.02*c: return stop
    return None

def close_trade(rows,i,side,entry,stop,target,slip,fee):
    last=i+HOLD
    exit_price=float(rows[last][4]);reason="timeout";j=last
    for j in range(i+1,last+1):
        o,h,l=map(float,rows[j][1:4])
        if side*(o-stop)<=0: exit_price=o;reason="stop";break
        if side*(o-target)>=0: exit_price=target;reason="target";break
        if (l<=stop if side==1 else h>=stop): exit_price=stop;reason="stop";break
        if (h>=target if side==1 else l<=target): exit_price=target;reason="target";break
    exit_price*=1-side*slip
    net=(side*(exit_price-entry)-fee*(entry+exit_price))/entry
    risk=side*(entry-stop)
    return j,(net,net*entry/risk,"LONG" if side==1 else "SHORT",reason)

def simulate(data,mid,high,start,end,fee,slip):
    trends=trend_series(high); j=k=-1; i=1; cached=None; zones=[]
    trades=[];signals=skips=0
    while i+HOLD<len(data):
        r=data[i];ts=int(r[6])+1
        if ts<start: i+=1;continue
        if ts+HOLD*M5>end: break
        # Direction and zone must already be known before the reaction candle opens.
        opened=int(r[0])
        while j+1<len(mid) and mid[j+1][6]<opened:j+=1
        while k+1<len(high) and high[k+1][6]<opened:k+=1
        if j<4 or k<299 or not trends[k]: i+=1;continue
        side=trends[k]
        if cached!=(j,side):
            zones=zones_at(mid,j,side);cached=(j,side)
        stop=reaction(r,data[i-1],zones,side)
        if stop is None:i+=1;continue
        signals+=1
        close=float(r[4]);nxt=float(data[i+1][1])
        old_risk=side*(close-stop)
        entry=nxt*(1+side*slip);risk=side*(entry-stop)
        if abs(entry-close)>.2*old_risk or not .0015*entry<=risk<=.02*entry:
            skips+=1;i+=1;continue
        target=entry+side*2*risk
        i,trade=close_trade(data,i,side,entry,stop,target,slip,fee)
        trades.append(trade)
    return trades,signals,skips

def self_test():
    rows=[[i*M30,100,103,99,101,0,(i+1)*M30-1] for i in range(7)]
    rows[2][3]=98
    assert zones_at(rows,3,1)==[]
    assert zones_at(rows,4,1)==[(98.,100.)]
    rows[5][4]=97
    assert zones_at(rows,5,1)==[]
    assert reaction([0,100,102,99.5,101],[0,101,102,100,101],[(99.2,100)],1) is not None
    assert reaction([0,100,102,98,101],[0,101,102,100,101],[(99.2,100)],1) is None
    data=[[i*M5,100,104,98,100,0,(i+1)*M5-1] for i in range(HOLD+1)]
    j,t=close_trade(data,0,1,100,99,102,0,0)
    assert j==1 and t[3]=="stop" and abs(t[1]+1)<1e-10
    print("MTF smoke tests OK")

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--days",type=int,default=90)
    p.add_argument("--fee",type=float,default=.05)
    p.add_argument("--slippage",type=float,default=.03)
    p.add_argument("--self-test",action="store_true")
    a=p.parse_args()
    if a.self_test:self_test();return
    if not 30<=a.days<=365 or not all(math.isfinite(x) and 0<=x<1 for x in (a.fee,a.slippage)):p.error("days 30–365; costs 0–<1 percent")
    end=int(time.time()*1000)//DAY*DAY;start=end-a.days*DAY;split=start+(a.days*2//3)*DAY
    fmt=lambda t:datetime.fromtimestamp(t/1000,timezone.utc).strftime("%Y-%m-%d")
    print(f"ALMAR MTF v1 | {fmt(start)} — {fmt(end)} UTC | later period {fmt(split)}")
    print(f"Fee {a.fee}% / slippage {a.slippage}% each execution. 2R target, max 12h; stop first on ambiguous candles.")
    print("Fixed rules; no tuning. Funding, liquidation, market depth not simulated.")
    for s in bot.SYMBOLS:
        try:
            print("Downloading "+s,flush=True)
            d=backtest.download(s,"5m",M5,start-DAY,end)
            m=backtest.download(s,"30m",M30,start-2*DAY,end)
            h=backtest.download(s,"4h",H4,start-300*H4,end)
            for label,x,y,mult in (("Earlier",start,split,1),("Later holdout",split,end,1),("Later double costs",split,end,2)):
                result=simulate(d,m,h,x,y,a.fee*mult/100,a.slippage*mult/100)
                backtest.summarize(s+" | "+label,result)
        except (RuntimeError,ValueError,IndexError,KeyError,TypeError) as e:
            print(s+": test unavailable: "+str(e),flush=True)
    print("Research only; no orders. Historical results cannot establish future returns.")

if __name__=="__main__":main()
