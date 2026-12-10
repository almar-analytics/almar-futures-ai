"""Research only: two fixed hourly alternatives; never changes live bot."""
import argparse
import time
import math
import bot
import backtest as bt

def direction(d):
    if d["price"]>d["e200"] and d["e50"]>d["e200"]:
        return 1
    if d["price"]<d["e200"] and d["e50"]<d["e200"]:
        return -1
    return 0

def breakout(w,h,d,a,b,c,ctx):
    if w[-1][6]!=h[-1][6]:
        return "WAIT",0
    sign=direction(c)
    high=max(float(x[2]) for x in h[-21:-1])
    low=min(float(x[3]) for x in h[-21:-1])
    if sign==1 and b["price"]>high:
        return "LONG",1.5*b["atr"]
    if sign==-1 and b["price"]<low:
        return "SHORT",1.5*b["atr"]
    return "WAIT",0

def pullback(w,h,d,a,b,c,ctx):
    if w[-1][6]!=h[-1][6]:
        return "WAIT",0
    sign=direction(c)
    o,hi,lo,close=map(float,h[-1][1:5])
    if sign==1 and b["e20"]>b["e50"] and lo<=b["e20"]<close and close>o and 50<=b["rsi"]<=70:
        return "LONG",1.5*b["atr"]
    if sign==-1 and b["e20"]<b["e50"] and hi>=b["e20"]>close and close<o and 30<=b["rsi"]<=50:
        return "SHORT",1.5*b["atr"]
    return "WAIT",0

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--days",type=int,default=365)
    p.add_argument("--fee",type=float,default=.05)
    p.add_argument("--slippage",type=float,default=.03)
    args=p.parse_args()
    if not 30<=args.days<=365 or not all(math.isfinite(x) and 0<=x<1 for x in (args.fee,args.slippage)):
        p.error("days 30-365; fee and slippage in percent from 0 to <1")
    end=int(time.time()*1000)//bt.DAY*bt.DAY
    start=end-args.days*bt.DAY
    split=start+(args.days*2//3)*bt.DAY
    print("Research comparison only. Previously inspected history is not an independent holdout.",flush=True)
    print(f"Fee {args.fee}% and slippage {args.slippage}% per side. Funding/liquidation excluded.")
    print("Closed 1H signals, 4H trend filter, next 15m open, stop 1.5 hourly ATR, target 2R, max 24h. Stop first if both touched.")
    for symbol in bot.SYMBOLS:
        print("\nDownloading "+symbol,flush=True)
        try:
            data=bt.download(symbol,"15m",bt.M15,start-300*bt.M15,end)
            h=bt.download(symbol,"1h",4*bt.M15,start-300*4*bt.M15,end)
            f=bt.download(symbol,"4h",16*bt.M15,start-300*16*bt.M15,end)
            for name,rule in (("DONCHIAN 20H",breakout),("EMA20 PULLBACK 1H",pullback)):
                for period,a,b in (("Earlier",start,split),("Later",split,end)):
                    print("\nTesting "+symbol+" | "+name+" | "+period,flush=True)
                    bt.summarize(symbol+" | "+name+" | "+period,bt.simulate(data,h,f,a,b,args.fee/100,args.slippage/100,rule))
        except (RuntimeError,ValueError,IndexError,KeyError,TypeError) as exc:
            print(symbol+": unavailable: "+str(exc),flush=True)
    print("\nThese are research candidates, not validated strategies. Live bot is unchanged.")
if __name__=="__main__":
    main()
