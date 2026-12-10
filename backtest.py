"""Historical test of fixed TREND 6 rules; no orders, no secrets."""
import argparse
import bisect
import math
import time
from datetime import datetime,timezone
import bot
import strategy
import market_context

M15=900000
DAY=86400000

def download(symbol,interval,step,start,end):
    cursor=start//step*step
    out=[]
    while cursor<end:
        rows=bot.request(bot.BASE+"/fapi/v1/klines",dict(symbol=symbol,interval=interval,startTime=cursor,endTime=end-1,limit=1000))
        if not rows or not isinstance(rows,list):
            raise RuntimeError("Historical data missing: "+symbol+" "+interval)
        for r in rows:
            if r[6]>=end:
                break
            if r[0]!=cursor or r[6]!=cursor+step-1:
                raise ValueError("Missing/noncontiguous candle: "+symbol+" "+interval)
            out.append(r)
            cursor+=step
        if cursor+step>end:
            break
        if len(rows)<1000:
            raise ValueError("Incomplete historical data: "+symbol+" "+interval)
        time.sleep(.15)
    return out

def simulate(data,hours,four,start,end,fee,slip,candidate=None,hourly_only=False):
    ht=[r[6] for r in hours]
    ft=[r[6] for r in four]
    results=[]; skipped=0; signals=0; i=299
    while i+1<len(data):
        row=data[i]
        ts=row[6]+1
        if ts<start:
            i+=1; continue
        if ts+DAY>end:
            break
        if hourly_only and ts%(4*M15):
            i+=1; continue
        hi=bisect.bisect_right(ht,row[6])
        fi=bisect.bisect_right(ft,row[6])
        if min(hi,fi)<300:
            i+=1; continue
        w=data[i-299:i+1]; h=hours[hi-300:hi]; d=four[fi-300:fi]
        a,b,c=map(bot.indicators,(w,h,d))
        ctx=market_context.local_context(w,h,a["atr"])
        if candidate is None:
            l,s=strategy.evaluate(a,b,c,ctx)
            side=strategy.decision(l,s)
            risk=1.5*a["atr"]
        else:
            side,risk=candidate(w,h,d,a,b,c,ctx)
        if side=="WAIT":
            i+=1; continue
        signals+=1
        sign=1 if side=="LONG" else -1
        nxt=float(data[i+1][1])
        if risk<=0 or abs(nxt-a["price"])>0.2*risk or nxt-2*risk<=0:
            skipped+=1; i+=1; continue
        entry=nxt*(1+sign*slip)
        stop=entry-sign*risk; target=entry+sign*2*risk
        if min(stop,target)<=0:
            skipped+=1; i+=1; continue
        last=i+96
        exit_price=float(data[last][4]); reason="timeout"
        for j in range(i+1,last+1):
            o,hp,lp=map(float,data[j][1:4])
            if sign*(o-stop)<=0:
                exit_price=o; reason="stop"; break
            if sign*(o-target)>=0:
                exit_price=target; reason="target"; break
            if (lp<=stop if sign==1 else hp>=stop):
                exit_price=stop; reason="stop"; break
            if (hp>=target if sign==1 else lp<=target):
                exit_price=target; reason="target"; break
        exit_price*=1-sign*slip
        net=(sign*(exit_price-entry)-fee*(entry+exit_price))/entry
        results.append((net,net*entry/risk,side,reason))
        i=j  # next signal may use this candle only once it closes
    return results,signals,skipped

def summarize(label,result):
    trades,signals,skipped=result
    print("\n"+label)
    print(f"Signals: {signals}; skipped: {skipped}; closed: {len(trades)}")
    if not trades:
        print("No trades; no conclusion."); return
    wins=sum(t[0]>0 for t in trades)
    gross=sum(t[1] for t in trades if t[1]>0)
    loss=-sum(t[1] for t in trades if t[1]<0)
    curve=peak=dd=0
    for t in trades:
        curve+=t[1]; peak=max(peak,curve); dd=max(dd,peak-curve)
    pf=f"{gross/loss:.2f}" if loss else "n/a"
    print(f"Win rate: {100*wins/len(trades):.1f}% | Net R: {curve:+.2f} | Mean R: {curve/len(trades):+.3f} | Profit factor: {pf} | Max drawdown R: {dd:.2f}")
    for side in ("LONG","SHORT"):
        ss=[t for t in trades if t[2]==side]
        print(f"{side}: {len(ss)} trades; net {sum(t[1] for t in ss):+.2f} R")
    if len(trades)<30:
        print("Small sample; insufficient evidence.")

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--days",type=int,default=90)
    p.add_argument("--fee",type=float,default=.05,help="Percent per execution")
    p.add_argument("--slippage",type=float,default=.03,help="Percent per execution")
    args=p.parse_args()
    if not 30<=args.days<=365 or not all(math.isfinite(x) and 0<=x<1 for x in (args.fee,args.slippage)):
        p.error("days 30–365; fees/slippage 0 to less than 1 percent")
    end=int(time.time()*1000)//DAY*DAY
    start=end-args.days*DAY
    split=start+(args.days*2//3)*DAY
    fmt=lambda ts:datetime.fromtimestamp(ts/1000,timezone.utc).strftime("%Y-%m-%d")
    print(f"ALMAR TREND 6 v1 | {fmt(start)} to {fmt(end)} UTC; split {fmt(split)}")
    print(f"Fee {args.fee}% and slippage {args.slippage}% per side. Funding/liquidation excluded.")
    print("15m OHLC, next 15m open, stop first when both touched; not the exact live minute-entry model.")
    for symbol in bot.SYMBOLS:
        print("\nDownloading "+symbol,flush=True)
        try:
            data=download(symbol,"15m",M15,start-300*M15,end)
            h=download(symbol,"1h",4*M15,start-300*4*M15,end)
            f=download(symbol,"4h",16*M15,start-300*16*M15,end)
            for label,a,b in (("Earlier period",start,split),("Later holdout",split,end)):
                summarize(symbol+" | "+label,simulate(data,h,f,a,b,args.fee/100,args.slippage/100))
        except (ValueError,RuntimeError,IndexError,KeyError,TypeError) as exc:
            print(symbol+": test unavailable: "+str(exc),flush=True)
    print("\nHistorical simulation is not proof of future profit. No tuning was performed.")

if __name__=="__main__":
    main()
