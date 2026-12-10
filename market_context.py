"""Additional diagnostics for the existing experimental strategy."""
import math
import time

def smooth(xs,n):
    out=[sum(xs[:n])/n]
    for x in xs[n:]:
        out.append((out[-1]*(n-1)+x)/n)
    return out

def adx(rows,n=14):
    h,l,c=([float(r[i]) for r in rows] for i in (2,3,4))
    if len(c)<2*n+1:
        raise ValueError("Insufficient ADX samples")
    tr=[]; plus=[]; minus=[]
    for i in range(1,len(c)):
        up=h[i]-h[i-1]; down=l[i-1]-l[i]
        tr.append(max(h[i]-l[i],abs(h[i]-c[i-1]),abs(l[i]-c[i-1])))
        plus.append(up if up>down and up>0 else 0)
        minus.append(down if down>up and down>0 else 0)
    t,p,m=map(lambda xs:smooth(xs,n),(tr,plus,minus))
    di=[(100*a/z,100*b/z) if z>0 else (0,0) for a,b,z in zip(p,m,t)]
    dx=[100*abs(a-b)/(a+b) if a+b else 0 for a,b in di]
    return smooth(dx,n)[-1],di[-1][0],di[-1][1]

def local_context(rows,hour,atr):
    p=float(rows[-1][4])
    prev=rows[-21:-1]
    hprev=hour[-25:-1]
    v=sum(float(r[5]) for r in rows[-4:])
    buys=sum(float(r[9]) for r in rows[-4:])
    strength,bull,bear=adx(hour)
    return dict(price=p,low=min(float(r[3]) for r in prev),high=max(float(r[2]) for r in prev),
                hour_low=min(float(r[3]) for r in hprev),hour_high=max(float(r[2]) for r in hprev),
                buy_share=100*buys/v if v>0 and 0<=buys<=v else None,
                adx=strength,bull=bull,bear=bear,atr_pct=100*atr/p if p>0 else 0)

def external(symbol,fetch):
    result={"oi":None,"funding":None,"basis":None}
    try:
        rows=fetch("/futures/data/openInterestHist",{"symbol":symbol,"period":"15m","limit":8})
        rows=sorted(rows,key=lambda r:int(r["timestamp"]))
        latest=rows[-1]
        ts=int(latest["timestamp"])
        old=min(rows,key=lambda r:abs(int(r["timestamp"])-(ts-3600000)))
        a,b=float(old["sumOpenInterest"]),float(latest["sumOpenInterest"])
        now=int(time.time()*1000)
        if 0<=now-ts<=1800000 and abs(ts-int(old["timestamp"])-3600000)<=60000 and min(a,b)>0 and all(math.isfinite(x) for x in (a,b)):
            result["oi"]=(b/a-1)*100
    except (RuntimeError,ValueError,TypeError,KeyError,IndexError,ZeroDivisionError):
        pass
    try:
        row=fetch("/fapi/v1/premiumIndex",{"symbol":symbol})
        f=float(row["lastFundingRate"]); mark=float(row["markPrice"]); index=float(row["indexPrice"])
        if abs(int(time.time()*1000)-int(row["time"]))<=120000 and all(math.isfinite(x) for x in (f,mark,index)) and min(mark,index)>0:
            result["funding"]=100*f
            result["basis"]=100*(mark/index-1)
    except (RuntimeError,ValueError,TypeError,KeyError,IndexError,ZeroDivisionError):
        pass
    return result

def report(ctx,extra,side):
    a=ctx["adx"]
    strength="слабый / возможен боковик" if a<20 else "умеренный" if a<25 else "выраженный"
    direction="вверх" if ctx["bull"]>ctx["bear"] else "вниз" if ctx["bear"]>ctx["bull"] else "нейтрально"
    p=ctx["price"]
    text=f"\n\n🔎 Углублённый анализ\nADX 1ч: {a:.1f} — {strength}; DI: {direction}.\nATR 15м: {ctx['atr_pct']:.2f}% цены (типичный размах свечи).\nОриентиры 15м (20 предыдущих свечей): {ctx['low']:.8g} – {ctx['high']:.8g}.\nОриентиры 1ч (24 предыдущих свечи): {ctx['hour_low']:.8g} – {ctx['hour_high']:.8g}."
    if p>ctx["high"] or p<ctx["low"]:
        text+="\nЦена вышла за прежний диапазон 15м. Возможен ложный пробой."
    share=ctx["buy_share"]
    text+=f"\nАктивные покупки за час: {share:.1f}% объёма; продажи {100-share:.1f}%." if share is not None else "\nБаланс активных сделок: нет данных."
    oi=extra["oi"]; funding=extra["funding"]
    text+=f"\nОткрытый интерес за час: {oi:+.2f}%." if oi is not None else "\nОткрытый интерес: нет свежих данных."
    if oi is not None and oi!=0:
        text+=" Число открытых контрактов выросло." if oi>0 else " Число открытых контрактов сократилось."
        text+=" Само по себе это не определяет направление цены."
    if funding is not None:
        text+=f"\nFunding (последняя ставка): {funding:+.4f}%."
        text+=" LONG платят SHORT." if funding>0 else " SHORT платят LONG." if funding<0 else ""
        text+=f"\nОтклонение mark от index: {extra['basis']:+.3f}%."
    else:
        text+="\nFunding: нет свежих данных."
    cautions=[]
    if a<20: cautions.append("слабый тренд")
    if side in ("LONG","SHORT"):
        sign=1 if side=="LONG" else -1
        if (ctx["bull"]-ctx["bear"])*sign<=0: cautions.append("DI не поддерживает направление")
        if share is not None and (share-50)*sign<0: cautions.append("активные сделки не поддерживают направление")
    if oi is None or funding is None: cautions.append("часть данных недоступна")
    if cautions: text+="\n⚠ Дополнительные риски: "+", ".join(cautions)+"."
    text+="\nЭто дополнительные наблюдения, не вероятность прибыли и не новые условия входа."
    return text

def self_test():
    rows=[[0,100+i,101+i,99+i,100+i,10,0,0,0,6] for i in range(50)]
    a,p,m=adx(rows)
    assert 99.9<=a<=100.00001 and p>m
    ctx=local_context(rows,rows,2)
    assert ctx["buy_share"]==60 and ctx["high"]==149
    flat=[[0,100,100,100,100,10,0,0,0,5] for _ in range(50)]
    assert adx(flat)==(0,0,0)
