"""Research candidate: fixed market-regime rules, not a validated strategy."""
import statistics
import math

NAMES=["рыночный режим","направление цены","сила/импульс","структура цены","подтверждение свечой","допустимый риск"]

def true_ranges(rows):
    return [max(float(r[2])-float(r[3]),abs(float(r[2])-float(prev[4])),abs(float(r[3])-float(prev[4])))
            for prev,r in zip(rows,rows[1:])]

def evaluate(w,h,d,a,b,c,ctx):
    # Hourly signal only, using completed candles.
    if w[-1][6]!=h[-1][6]:
        return "WAIT",0,[False]*6,[False]*6,"between hourly closes"
    p=b["price"]
    o,hi,lo,close=map(float,h[-1][1:5])
    risk=1.5*b["atr"]
    baseline=statistics.median(true_ranges(h[-50:-1]))
    last_range=true_ranges(h[-2:])[0]
    acceptable=(p>0 and risk>0 and baseline>0 and
                last_range<=2.5*baseline and b["atr"]<=2*baseline and
                0.005<=risk/p<=0.05 and p>2*risk)
    adx=ctx["adx"]
    up=c["price"]>c["e200"] and c["e50"]>c["e200"] and b["e20"]>b["e50"] and ctx["bull"]>ctx["bear"]
    down=c["price"]<c["e200"] and c["e50"]<c["e200"] and b["e20"]<b["e50"] and ctx["bear"]>ctx["bull"]
    if adx>=25 and (up or down):
        regime="trend up" if up else "trend down"
        # Pullback and recovery, instead of chasing an already extended candle.
        long=[up, close>b["e20"]>b["e50"],50<=b["rsi"]<=70 and b["macd"]>0,
              lo<=b["e20"], close>o and close-b["e20"]<=b["atr"],acceptable]
        short=[down,close<b["e20"]<b["e50"],30<=b["rsi"]<=50 and b["macd"]<0,
               hi>=b["e20"],close<o and b["e20"]-close<=b["atr"],acceptable]
    elif adx<20 and abs(b["e20"]-b["e50"])<=b["atr"]:
        regime="range"
        mid=(b["bb_low"]+b["bb_high"])/2
        # Re-entry into Bollinger range after a lower/upper band rejection.
        # Require space to the midline for the same 2R target.
        long=[True,lo<=b["bb_low"]<close,b["rsi"]<=45,
              mid-close>=2*risk,close>o,acceptable]
        short=[True,hi>=b["bb_high"]>close,b["rsi"]>=55,
               close-mid>=2*risk,close<o,acceptable]
    else:
        return "WAIT",risk,[False]*6,[False]*6,"uncertain"
    side="LONG" if all(long) else "SHORT" if all(short) else "WAIT"
    if not acceptable:
        regime+=" / risk filter"
    return side,risk,long,short,regime

def candidate(w,h,d,a,b,c,ctx):
    side,risk,_,_,_=evaluate(w,h,d,a,b,c,ctx)
    return side,risk

def self_test():
    # Synthetic data exercise the selection and hard risk gates.
    h=[[i,100,102,99,101,10,i,0,0,5] for i in range(60)]
    w=h[:]
    b=dict(price=101,e20=100,e50=98,e200=90,atr=1.5,rsi=60,macd=1,bb_low=94,bb_high=106)
    c=dict(price=110,e50=105,e200=90)
    ctx=dict(adx=30,bull=30,bear=10)
    side,risk,l,s,reg=evaluate(w,h,h,{},b,c,ctx)
    assert side=="LONG" and sum(l)==6 and risk==2.25
    b["atr"]=.1
    assert evaluate(w,h,h,{},b,c,ctx)[0]=="WAIT"
    b["atr"]=1.5
    ctx["adx"]=22
    assert evaluate(w,h,h,{},b,c,ctx)[0]=="WAIT"
    ctx["adx"]=30
    h[-1][2]=130
    assert evaluate(w,h,h,{},b,c,ctx)[0]=="WAIT"
    assert evaluate(w[:-1],h,h,{},b,c,ctx)[0]=="WAIT"

if __name__=="__main__":
    self_test()
    print("Adaptive rule smoke tests OK")
