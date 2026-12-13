"""SMC 08:00 v1: fixed research interpretation, not an exact reproduction.
08:00–09:00 UTC+5 reference, 1m sweep / inverse FVG / order block.
Standalone historical simulation; no live trades, orders or Telegram changes."""
import argparse
import math
import time
from datetime import datetime, timezone, timedelta
import bot
import backtest

MIN=60000
HOUR=60*MIN
DAY=24*HOUR
OFFSET=5*HOUR
START_HOUR=8
ENTRY_WINDOW=3*HOUR
HOLD=6*HOUR
BUFFER=.0005
MIN_RISK=.0015
MAX_RISK=.02

def reference_start(day):
    return day-OFFSET+START_HOUR*HOUR

def ohlc(row):
    return tuple(map(float,row[1:5]))

def fvg(a,b,c):
    # Three consecutive completed candles, wick-to-wick gap.
    _,ah,al,_=ohlc(a)
    _,ch,cl,_=ohlc(c)
    if cl>ah: return (1,ah,cl)
    if ch<al: return (-1,ch,al)
    return None

def hourly_context(hours,boundary,side):
    """A confirmed pivot or unfilled hourly FVG near reference boundary.
    Only hourly candles already closed at reference close are passed in."""
    if len(hours)<5: return False
    tol=boundary*.0025
    for k in range(2,len(hours)-2):
        row=hours[k]
        price=float(row[3 if side==1 else 2])
        others=[float(hours[j][3 if side==1 else 2]) for j in (k-2,k-1,k+1,k+2)]
        pivot=all(price<x for x in others) if side==1 else all(price>x for x in others)
        if pivot and abs(price-boundary)<=tol:
            return True
    for k in range(2,len(hours)):
        gap=fvg(*hours[k-2:k+1])
        if gap is None or gap[0]!=side: continue
        _,lo,hi=gap
        if not lo-tol<=boundary<=hi+tol: continue
        # Reject gaps already fully filled after formation.
        if side==1 and any(float(r[3])<=lo for r in hours[k+1:]): continue
        if side==-1 and any(float(r[2])>=hi for r in hours[k+1:]): continue
        return True
    return False

def find_setup(rows,lo,hi,allow_long,allow_short):
    """First sweep closing inside range, then IFVG close, with a prior
    opposite-body OB that the inversion candle closes beyond.
    No lookahead: entry can only be at following minute open."""
    setup=None; gaps=[]
    for i,r in enumerate(rows):
        o,h,l,c=ohlc(r)
        if i>=2:
            g=fvg(*rows[i-2:i+1])
            if g: gaps.append((i,*g))
        gaps=[g for g in gaps if i-g[0]<=30]
        if setup is None:
            # Ignore a candle that swept both extremes.
            if l<lo and h>hi: continue
            if allow_long and l<lo and lo<c<hi:
                setup=(i,1,l)
            elif allow_short and h>hi and lo<c<hi:
                setup=(i,-1,h)
            continue
        start,side,extreme=setup
        if i-start>30: return None
        if (side==1 and h>=hi) or (side==-1 and l<=lo):
            return None
        extreme=min(extreme,l) if side==1 else max(extreme,h)
        setup=(start,side,extreme)
        if not lo<c<hi: continue
        # IFVG: a previously formed opposite gap closed through its far edge,
        # on a candle strictly later than formation and than sweep.
        for formed,d,a,b in reversed(gaps):
            if formed>=i or d!=-side or formed<start-10: continue
            prior=float(rows[i-1][4])
            inversion=(prior<=b<c) if side==1 else (prior>=a>c)
            if not inversion: continue
            # OB proxy: most recent opposite-body candle between sweep and
            # inversion, whose entire range is crossed by inversion close.
            ob=None
            for j in range(i-1,start-1,-1):
                bo,bh,bl,bc=ohlc(rows[j])
                if (side==1 and bc<bo) or (side==-1 and bc>bo):
                    ob=(bh,bl);break
            if ob is None or not (c>ob[0] if side==1 else c<ob[1]): continue
            stop=min(extreme,ob[1])*(1-BUFFER) if side==1 else max(extreme,ob[0])*(1+BUFFER)
            return i,side,stop,hi if side==1 else lo
    return None

def exit_trade(rows,first,last,side,entry,stop,target,fee,slip):
    risk=side*(entry-stop)
    exit_price=float(rows[last][4]);reason="timeout"
    for j in range(first,last+1):
        o,h,l,_=ohlc(rows[j])
        if side*(o-stop)<=0: exit_price=o;reason="stop";break
        if side*(o-target)>=0: exit_price=target;reason="target";break
        if (l<=stop if side==1 else h>=stop):
            exit_price=stop;reason="stop";break
        if (h>=target if side==1 else l<=target):
            exit_price=target;reason="target";break
    exit_price*=1-side*slip
    net=(side*(exit_price-entry)-fee*(entry+exit_price))/entry
    return net,net*entry/risk,"LONG" if side==1 else "SHORT",reason

def simulate(data,hours,start,end,fee,slip):
    if not data or not hours: return [],0,0
    origin=int(data[0][0]);ho=int(hours[0][0])
    trades=[];signals=skips=0
    # One setup/attempt per symbol per local day. No cross-period trades.
    day=((start+OFFSET)//DAY)*DAY
    while reference_start(day)<end:
        ref=reference_start(day);close=ref+HOUR
        day+=DAY
        if ref<start or close+ENTRY_WINDOW+HOLD>end: continue
        a=(ref-origin)//MIN;b=(close-origin)//MIN
        k=(close-ho)//HOUR
        if a<0 or b>=len(data) or k<24 or k>len(hours): continue
        window=data[a:b]
        if len(window)!=60: continue
        lo=min(float(r[3]) for r in window)
        hi=max(float(r[2]) for r in window)
        if hi<=lo: continue
        hist=hours[k-24:k]
        allow_long=hourly_context(hist,lo,1)
        allow_short=hourly_context(hist,hi,-1)
        search=data[b:b+ENTRY_WINDOW//MIN]
        setup=find_setup(search,lo,hi,allow_long,allow_short)
        if setup is None: continue
        i,side,stop,target=setup
        signals+=1
        first=b+i+1
        if first>=len(data): skips+=1;continue
        last=first+HOLD//MIN-1
        if last>=len(data) or int(data[last][6])>=end: skips+=1;continue
        raw=float(data[first][1]);entry=raw*(1+side*slip)
        risk=side*(entry-stop);reward=side*(target-entry)
        # Skip if next open is outside reference range or reward/risk < 2.
        if not lo<entry<hi or not MIN_RISK*entry<=risk<=MAX_RISK*entry or reward<2*risk:
            skips+=1;continue
        trades.append(exit_trade(data,first,last,side,entry,stop,target,fee,slip))
    return trades,signals,skips

def self_test():
    def row(i,o,h,l,c): return [i*MIN,o,h,l,c,0,(i+1)*MIN-1]
    assert reference_start(0)==3*HOUR
    assert fvg(row(0,100,101,99,100),row(1,99,100,97,98),row(2,96,97,95,96))==(-1,97.,99.)
    # Bearish gap forms on sweep; next bullish inversion crosses OB range.
    rows=[row(0,102,103,101,102),row(1,101,102,98,99),
          row(2,99,100,97,98.5),row(3,98.5,104,98,103)]
    # Reference [98,110]; first eligible sweep is bar 2.
    assert find_setup(rows,98,110,True,False)[:2]==(3,1)
    assert find_setup(rows[:3],98,110,True,False) is None
    assert find_setup(rows,98,110,False,True) is None
    # Both stop and target touched: pessimistic stop-first ordering.
    t=exit_trade([row(0,100,104,98,100)],0,0,1,100,99,102,0,0)
    assert t[3]=="stop" and abs(t[1]+1)<1e-10
    t=exit_trade([row(0,100,102,96,100)],0,0,-1,100,101,98,0,0)
    assert t[3]=="stop" and abs(t[1]+1)<1e-10
    print("SMC 08:00 smoke tests OK")

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--days",type=int,default=90)
    p.add_argument("--fee",type=float,default=.05,help="percent per execution")
    p.add_argument("--slippage",type=float,default=.03,help="percent per execution")
    p.add_argument("--self-test",action="store_true")
    a=p.parse_args()
    if a.self_test:self_test();return
    if not 30<=a.days<=365 or not all(math.isfinite(x) and 0<=x<1 for x in (a.fee,a.slippage)):
        p.error("days 30–365; costs 0–<1 percent")
    end=(int(time.time()*1000)+OFFSET)//DAY*DAY-OFFSET
    start=end-a.days*DAY;split=start+(a.days*2//3)*DAY
    tz=timezone(timedelta(hours=5))
    fmt=lambda t:datetime.fromtimestamp(t/1000,tz).strftime("%Y-%m-%d")
    print(f"ALMAR SMC 08:00 v1 | {fmt(start)} to {fmt(end)} UTC+5 | later period {fmt(split)}")
    print("Reference 08:00–09:00 UTC+5; setups 09:00–12:00; one attempt/day, max 6h hold.")
    print(f"Fee {a.fee}% / slippage {a.slippage}% each execution; target opposite reference boundary, min 2R.")
    print("Fixed pivot/FVG/IFVG/OB proxies; no funding, liquidation or order book simulation.")
    for s in bot.SYMBOLS:
        try:
            print("Downloading "+s,flush=True)
            d=backtest.download(s,"1m",MIN,start,end)
            h=backtest.download(s,"1h",HOUR,start-2*DAY,end)
            for label,x,y,mult in (("Earlier",start,split,1),("Later holdout",split,end,1),("Later double costs",split,end,2)):
                backtest.summarize(s+" | "+label,simulate(d,h,x,y,a.fee*mult/100,a.slippage*mult/100))
        except (RuntimeError,ValueError,IndexError,KeyError,TypeError) as e:
            print(s+": test unavailable: "+str(e),flush=True)
    print("Research only. No orders. Historical results cannot establish future returns.")

if __name__=="__main__":main()
