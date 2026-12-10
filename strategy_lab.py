"""ALMAR STRATEGY LAB 5.0 — research only; never places orders.

Fixed small parameter grid, chronological selection, separate evaluation and
cost stress tests. Previously inspected dates are NOT independent holdout data.
"""
import argparse
import bisect
import itertools
import math
import statistics
import time
from datetime import datetime, timezone
from dataclasses import dataclass
import backtest as bt
import bot

STEP=bt.M15
DAY=bt.DAY
STANDARD=(.0005,.0003)
STRESS=(.00075,.0006)

@dataclass(frozen=True)
class Config:
    tf:int
    family:str
    profile:int
    atr:float
    rr:float

    def __str__(self):
        return f"{self.tf}m {self.family} P{self.profile} SL={self.atr:g}ATR TP={self.rr:g}R"

def configs():
    # 4 timeframes x 3 families x 2 profiles x 2 risk/target pairs = 48
    return [Config(t,f,p,a,r) for t,f,p,(a,r) in itertools.product(
        (15,30,60,240),("BREAKOUT","PULLBACK","RANGE"),(1,2),((1.5,2.0),(2.0,1.5)))]

def aggregate(rows,minutes):
    step=minutes*60000
    count=step//STEP
    result=[]
    for i in range(0,len(rows)-count+1,count):
        group=rows[i:i+count]
        if group[0][0]%step or group[-1][6]!=group[0][0]+step-1:
            raise ValueError("Unaligned aggregate")
        result.append([group[0][0],float(group[0][1]),max(float(x[2]) for x in group),
                       min(float(x[3]) for x in group),float(group[-1][4]),
                       sum(float(x[5]) for x in group),group[-1][6]])
    return result

def average(xs,n,wilder=False):
    out=[None]*len(xs)
    if len(xs)<n: return out
    out[n-1]=sum(xs[:n])/n
    alpha=1/n if wilder else 2/(n+1)
    for i in range(n,len(xs)):
        out[i]=out[i-1]+alpha*(xs[i]-out[i-1])
    return out

def features(rows):
    o,h,l,c,v=([float(r[i]) for r in rows] for i in range(1,6))
    n=len(c)
    es={k:average(c,k) for k in (10,20,30,50,200)}
    tr=[h[0]-l[0]]; plus=[0.]; minus=[0.]; gain=[0.]; loss=[0.]
    for i in range(1,n):
        up=h[i]-h[i-1]; down=l[i-1]-l[i]
        tr.append(max(h[i]-l[i],abs(h[i]-c[i-1]),abs(l[i]-c[i-1])))
        plus.append(up if up>down and up>0 else 0.)
        minus.append(down if down>up and down>0 else 0.)
        gain.append(max(c[i]-c[i-1],0.)); loss.append(max(c[i-1]-c[i],0.))
    atr,dm1,dm2,g,lss=(average(z,14,True) for z in (tr,plus,minus,gain,loss))
    dx=[]
    for i in range(13,n):
        a,b=dm1[i],dm2[i]
        dx.append(100*abs(a-b)/(a+b) if a+b else 0.)
    adx=[None]*13+average(dx,14,True)
    out=[]
    for i in range(n):
        if i<249:
            out.append(None); continue
        recent=c[i-19:i+1]
        mid=statistics.mean(recent)
        sd=statistics.pstdev(recent)
        rsi=100-100/(1+g[i]/lss[i]) if lss[i] else 100 if g[i] else 50
        out.append(dict(t=rows[i][6]+1,o=o[i],h=h[i],l=l[i],p=c[i],atr=atr[i],adx=adx[i],rsi=rsi,
                        e10=es[10][i],e20=es[20][i],e30=es[30][i],e50=es[50][i],e200=es[200][i],
                        hi20=max(h[i-20:i]),lo20=min(l[i-20:i]),
                        hi40=max(h[i-40:i]),lo40=min(l[i-40:i]),
                        mid=mid,lo2=mid-2*sd,hi2=mid+2*sd,
                        lo15=mid-1.5*sd,hi15=mid+1.5*sd,
                        vol=v[i]/max(statistics.mean(v[i-20:i]),1e-12)))
    return out

def choose(f,g,cfg):
    p=f["p"]; risk=cfg.atr*f["atr"]
    if p<=0 or not .002<=risk/p<=.08 or p<=max(cfg.rr,1)*risk:
        return 0,risk
    if f["h"]-f["l"]>3*f["atr"]:
        return 0,risk
    a,b=(f["e20"],f["e50"]) if cfg.profile==1 else (f["e10"],f["e30"])
    strength=25 if cfg.profile==1 else 20
    trend=1 if g["p"]>g["e200"] and g["e50"]>g["e200"] else -1 if g["p"]<g["e200"] and g["e50"]<g["e200"] else 0
    if cfg.family=="BREAKOUT":
        hi,lo=(f["hi20"],f["lo20"]) if cfg.profile==1 else (f["hi40"],f["lo40"])
        if f["adx"]>=strength and f["vol"]>=1 and trend==1 and p>hi and a>b:
            return 1,risk
        if f["adx"]>=strength and f["vol"]>=1 and trend==-1 and p<lo and a<b:
            return -1,risk
    elif cfg.family=="PULLBACK":
        floor,ceil=(50,70) if cfg.profile==1 else (45,70)
        if f["adx"]>=strength and trend==1 and a>b and f["l"]<=a<p and p>f["o"] and floor<=f["rsi"]<=ceil:
            return 1,risk
        if f["adx"]>=strength and trend==-1 and a<b and f["h"]>=a>p and p<f["o"] and 100-ceil<=f["rsi"]<=100-floor:
            return -1,risk
    else:
        lo,hi=(f["lo2"],f["hi2"]) if cfg.profile==1 else (f["lo15"],f["hi15"])
        cutoff=35 if cfg.profile==1 else 45
        if f["adx"]<20 and abs(a-b)<=f["atr"]:
            if f["l"]<=lo<p and p>f["o"] and f["rsi"]<=cutoff and f["mid"]-p>=cfg.rr*risk:
                return 1,risk
            if f["h"]>=hi>p and p<f["o"] and f["rsi"]>=100-cutoff and p-f["mid"]>=cfg.rr*risk:
                return -1,risk
    return 0,risk

def signals(base,by_tf,cfg):
    higher=by_tf[240]
    times=[f["t"] if f else -1 for f in higher]
    first=base[0][0]
    out=[]
    for f in by_tf[cfg.tf]:
        if f is None: continue
        j=bisect.bisect_right(times,f["t"])-1
        if j<0 or higher[j] is None: continue
        side,risk=choose(f,higher[j],cfg)
        if side:
            i=(f["t"]-first)//STEP
            if 0<=i<len(base) and base[i][0]==f["t"]:
                out.append((i,side,f["p"],risk))
    return out

def simulate(base,sigs,cfg,start,end,cost):
    fee,slip=cost
    result=[]; free=0; skipped=0
    for i,sign,reference,risk in sigs:
        t=base[i][0]
        if t<start or t+DAY>end or i<free or i+95>=len(base):
            continue
        raw=float(base[i][1])
        if abs(raw-reference)>.2*risk:
            skipped+=1; continue
        entry=raw*(1+sign*slip)
        stop=entry-sign*risk; target=entry+sign*cfg.rr*risk
        if min(stop,target)<=0:
            skipped+=1; continue
        last=i+95
        exit_price=float(base[last][4])
        for j in range(i,last+1):
            o,h,l=map(float,base[j][1:4])
            if sign*(o-stop)<=0: exit_price=o; break
            if sign*(o-target)>=0: exit_price=target; break
            if (l<=stop if sign==1 else h>=stop): exit_price=stop; break
            if (h>=target if sign==1 else l<=target): exit_price=target; break
        exit_price*=1-sign*slip
        net=(sign*(exit_price-entry)-fee*(entry+exit_price))/risk
        result.append((net,sign,t))
        free=j+1
    return result,skipped

def metrics(trades):
    rs=[x[0] for x in trades]
    gains=sum(x for x in rs if x>0); losses=-sum(x for x in rs if x<0)
    peak=curve=dd=0.
    for x in rs:
        curve+=x; peak=max(peak,curve); dd=max(dd,peak-curve)
    n=len(rs)
    return dict(n=n,net=curve,pf=gains/losses if losses else None,
                dd=dd,win=100*sum(x>0 for x in rs)/n if n else 0,
                mean=curve/n if n else 0)

def line(m):
    pf="n/a" if m["pf"] is None else f"{m['pf']:.2f}"
    return f"N={m['n']} | Net {m['net']:+.2f}R | PF {pf} | DD {m['dd']:.2f}R | Win {m['win']:.1f}%"

def run_symbol(symbol,start,mid,split,end):
    print("\nDownloading "+symbol,flush=True)
    base=bt.download(symbol,"15m",STEP,start-60*DAY,end)
    print("Building indicator series...",flush=True)
    by_tf={tf:features(aggregate(base,tf)) for tf in (15,30,60,240)}
    ranking=[]
    for cfg in configs():
        sigs=signals(base,by_tf,cfg)
        t1,_=simulate(base,sigs,cfg,start,mid,STANDARD)
        t2,_=simulate(base,sigs,cfg,mid,split,STANDARD)
        m1,m2=metrics(t1),metrics(t2)
        combined=metrics(t1+t2)
        s1,_=simulate(base,sigs,cfg,start,mid,STRESS)
        s2,_=simulate(base,sigs,cfg,mid,split,STRESS)
        stress=metrics(s1+s2)
        qualified=(combined["n"]>=50 and min(m1["n"],m2["n"])>=15
                   and min(m1["net"],m2["net"])>0 and (combined["pf"] or 0)>=1.15
                   and min(metrics(s1)["net"],metrics(s2)["net"])>0)
        # Ranking sees training data only; reward worst half expectancy.
        rank=min(m1["mean"],m2["mean"])
        ranking.append((qualified,rank,combined["net"],cfg,sigs,combined,stress))
    ranking.sort(key=lambda x:(x[0], x[5]["n"]>0, x[1], x[2]),reverse=True)
    print("\n"+symbol+" | TOP 3 TRAINING ONLY",flush=True)
    for ok,_,__,cfg,___,m,s in ranking[:3]:
        print(str(cfg)+" | "+("eligible" if ok else "research only"))
        print("Train: "+line(m))
        print("Stress: "+line(s))
    ok,_,__,cfg,sigs,m,s=ranking[0]
    if not ok:
        print("NO CANDIDATE PASSED TRAINING FILTER; later period not used for selection or evaluation.")
        return
    print("\nLOCKED CANDIDATE: "+str(cfg))
    val,_=simulate(base,sigs,cfg,split,end,STANDARD)
    stress,_=simulate(base,sigs,cfg,split,end,STRESS)
    vm,sm=metrics(val),metrics(stress)
    print("Later standard: "+line(vm))
    print("Later stress:   "+line(sm))
    for sign,name in ((1,"LONG"),(-1,"SHORT")):
        print(name+": "+line(metrics([x for x in val if x[1]==sign])))
    passed=(m["n"]+vm["n"]>=200 and vm["n"]>=50 and vm["net"]>0
            and (vm["pf"] or 0)>=1.5 and sm["net"]>0 and (sm["pf"] or 0)>=1.2
            and vm["dd"]<=20 and sm["dd"]<=20)
    print("Research screen: "+("PASS — forward paper testing still required" if passed else "FAIL"))

def self_test():
    assert len(configs())==48 and len(set(configs()))==48
    rows=[[i*STEP,100,102,99,101,10,(i+1)*STEP-1] for i in range(16)]
    agg=aggregate(rows,60)
    assert len(agg)==4 and agg[0][5]==40 and agg[0][6]==4*STEP-1
    cfg=Config(15,"BREAKOUT",1,1.5,2)
    data=[[i*STEP,100,102,99,101,10,(i+1)*STEP-1] for i in range(100)]
    trades,_=simulate(data,[(0,1,100,1)],cfg,0,100*STEP,(0,0))
    assert trades[0][0]==-1 # same candle hit stop and target: stop first
    trades,_=simulate(data,[(0,-1,100,1)],cfg,0,100*STEP,(0,0))
    assert trades[0][0]==-1
    assert metrics([(2,1,0),(-1,-1,1)])["pf"]==2
    assert metrics([])["n"]==0
    print("Strategy Lab self-test OK")

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--days",type=int,default=365)
    p.add_argument("--end",default="2026-12-10",help="Exclusive UTC date YYYY-MM-DD")
    p.add_argument("--symbol",choices=bot.SYMBOLS)
    p.add_argument("--self-test",action="store_true")
    args=p.parse_args()
    self_test()
    if args.self_test:return
    if not 90<=args.days<=365:p.error("days 90-365")
    try:end=int(datetime.strptime(args.end,"%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()*1000)
    except ValueError:p.error("end must be YYYY-MM-DD")
    if end>int(time.time()*1000)//DAY*DAY:p.error("end must be a completed UTC date")
    start=end-args.days*DAY
    mid=start+args.days*3//10*DAY
    split=start+args.days*6//10*DAY
    fmt=lambda x:datetime.fromtimestamp(x/1000,timezone.utc).strftime("%Y-%m-%d")
    print("ALMAR STRATEGY LAB 5.0 | research only")
    print(f"48 configurations per symbol. Train: {fmt(start)}–{fmt(split)}; inner split {fmt(mid)}; later: {fmt(split)}–{fmt(end)} UTC.")
    print("Previously examined history is not independent. No live deployment.")
    print("Standard fees/slippage: 0.05%/0.03%; stress 0.075%/0.06% per execution.")
    print("15m OHLC execution, stop first, 24h maximum. No funding/liquidation; no account leverage.")
    for symbol in [args.symbol] if args.symbol else bot.SYMBOLS:
        try:run_symbol(symbol,start,mid,split,end)
        except (RuntimeError,ValueError,KeyError,IndexError,TypeError) as exc:
            print(symbol+" unavailable: "+str(exc),flush=True)
    print("Finished. Live bot unchanged.")

if __name__=="__main__":
    main()
