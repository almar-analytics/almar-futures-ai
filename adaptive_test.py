"""Test adaptive rules in research mode with cost sensitivity and explicit date ranges."""
import argparse
import math
import time
from datetime import datetime, timezone
import adaptive
import bot
import backtest as bt

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--days",type=int,default=365)
    parser.add_argument("--end",help="Exclusive UTC date YYYY-MM-DD")
    parser.add_argument("--symbol",choices=bot.SYMBOLS)
    args=parser.parse_args()
    if not 30<=args.days<=365:
        parser.error("days must be between 30 and 365")
    try:
        end=int(datetime.strptime(args.end,"%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()*1000) if args.end else int(time.time()*1000)//bt.DAY*bt.DAY
    except ValueError:
        parser.error("end must be YYYY-MM-DD")
    if end>int(time.time()*1000)//bt.DAY*bt.DAY:
        parser.error("end date cannot be in the future")
    start=end-args.days*bt.DAY
    split=start+(args.days*2//3)*bt.DAY
    fmt=lambda x:datetime.fromtimestamp(x/1000,timezone.utc).strftime("%Y-%m-%d")
    adaptive.self_test()
    print("ALMAR ADAPTIVE v1 | research only",flush=True)
    print(f"{fmt(start)} to {fmt(end)} UTC; split {fmt(split)}")
    print("No tuning; previously viewed dates are research data, not an independent holdout.")
    print("1H signal / 4H trend, next 15m open, 1.5 hourly ATR stop, 2R target, 24h limit.")
    print("Funding and liquidation excluded; OHLC simulation, not real executions.")
    for symbol in [args.symbol] if args.symbol else bot.SYMBOLS:
        try:
            print("\nDownloading "+symbol,flush=True)
            data=bt.download(symbol,"15m",bt.M15,start-300*bt.M15,end)
            h=bt.download(symbol,"1h",4*bt.M15,start-300*4*bt.M15,end)
            f=bt.download(symbol,"4h",16*bt.M15,start-300*16*bt.M15,end)
            for label,fee,slip in (("Standard",.0005,.0003),("Stress",.00075,.0006)):
                alltrades=[]; signals=skipped=0
                for period,lo,hi in (("Earlier",start,split),("Later",split,end)):
                    name=f"{symbol} | {label} | {period}"
                    print("\nTesting "+name,flush=True)
                    result=bt.simulate(data,h,f,lo,hi,fee,slip,adaptive.candidate,hourly_only=True)
                    bt.summarize(name,result)
                    alltrades.extend(result[0]);signals+=result[1];skipped+=result[2]
                bt.summarize(symbol+" | "+label+" | TOTAL",(alltrades,signals,skipped))
                gains=sum(t[1] for t in alltrades if t[1]>0)
                losses=-sum(t[1] for t in alltrades if t[1]<0)
                passed=len(alltrades)>=200 and losses>0 and gains/losses>=1.5 and sum(t[1] for t in alltrades)>0
                print("Preliminary screen: "+("PASS (not validation)" if passed else "FAIL"),flush=True)
        except (RuntimeError,ValueError,TypeError,KeyError,IndexError) as exc:
            print(symbol+": unavailable: "+str(exc),flush=True)
    print("\nLive bot unchanged. No trading recommendation.")

if __name__=="__main__":
    main()
