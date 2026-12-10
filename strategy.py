"""ALMAR TREND 6 v1: fixed experimental trend/breakout rules."""
NAMES=["тренд 4H","тренд и сила ADX 1H","направление EMA 15M","RSI и MACD","объём и активные сделки","пробой диапазона"]
def evaluate(a,b,d,ctx):
    p=a["price"]
    share=ctx["buy_share"]
    strength=ctx["adx"]>=25
    long=[d["price"]>d["e200"] and d["e20"]>d["e50"],
          b["e20"]>b["e50"]>b["e200"] and strength and ctx["bull"]>ctx["bear"],
          p>a["e20"]>a["e50"],
          50<=a["rsi"]<=75 and a["macd"]>0,
          a["vol"]>=1.2 and share is not None and share>50,
          p>ctx["high"]]
    short=[d["price"]<d["e200"] and d["e20"]<d["e50"],
           b["e20"]<b["e50"]<b["e200"] and strength and ctx["bear"]>ctx["bull"],
           p<a["e20"]<a["e50"],
           25<=a["rsi"]<=50 and a["macd"]<0,
           a["vol"]>=1.2 and share is not None and share<50,
           p<ctx["low"]]
    return long,short

def decision(long,short):
    return "LONG" if all(long) else "SHORT" if all(short) else "WAIT"

def score_report(long,short):
    lines=["ALMAR TREND 6 v1 — совпадение условий"]
    for label,checks,icon in (("LONG",long,"🟢"),("SHORT",short,"🔴")):
        n=sum(checks)
        grade=["нет подтверждений","очень слабое","слабое","неопределённость","формируется","сильное, ждать","все условия"][n]
        lines.append(f"{icon} {label} {n}/6 | "+("■"*n+"□"*(6-n))+" — "+grade)
    lines.append("Критерии (LONG / SHORT):")
    for name,l,s in zip(NAMES,long,short):
        lines.append(f"{'✓' if l else '–'} / {'✓' if s else '–'}  {name}")
    lines.append("Баллы не являются вероятностью прибыли.")
    return "\n".join(lines)

def self_test():
    a=dict(price=110,e20=105,e50=100,rsi=62,macd=1,vol=1.5)
    b=dict(e20=105,e50=100,e200=90)
    d=dict(price=110,e20=105,e50=100,e200=90)
    ctx=dict(buy_share=60,adx=30,bull=30,bear=10,high=109,low=95)
    l,s=evaluate(a,b,d,ctx)
    assert sum(l)==6 and sum(s)==0 and decision(l,s)=="LONG"
    ctx["adx"]=15
    l,s=evaluate(a,b,d,ctx)
    assert sum(l)==5 and decision(l,s)=="WAIT"
    a=dict(price=90,e20=95,e50=100,rsi=38,macd=-1,vol=1.5)
    b=dict(e20=95,e50=100,e200=110)
    d=dict(price=90,e20=95,e50=100,e200=110)
    ctx=dict(buy_share=40,adx=30,bull=10,bear=30,high=109,low=91)
    l,s=evaluate(a,b,d,ctx)
    assert sum(s)==6 and sum(l)==0 and decision(l,s)=="SHORT"
