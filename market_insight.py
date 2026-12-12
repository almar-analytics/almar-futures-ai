"""ALMAR 9: descriptive market diagnostics; does not change signal rules."""
import math
import statistics as st
import sqlite3
import time
from contextlib import closing
import orderflow
import learning

def diagnostics(rows, ctx):
    if len(rows)<21:
        raise ValueError("Not enough candles")
    prev=rows[-21:-1]
    o,hi,lo,p=map(float,rows[-1][1:5])
    volumes=[float(r[7]) for r in prev]
    volume=float(rows[-1][7])
    median=st.median(volumes)
    ratio=volume/median if median>0 else None
    upper=max(float(r[2]) for r in prev)
    lower=min(float(r[3]) for r in prev)
    # Intracandle excursion followed by a close back inside the old range.
    reject_up=hi>upper and lower<=p<upper
    reject_down=lo<lower and lower<p<=upper
    adx=ctx["adx"]
    regime=("выраженный тренд вверх" if ctx["bull"]>ctx["bear"] else
            "выраженный тренд вниз" if ctx["bear"]>ctx["bull"] else "направление неясно") if adx>=25 else (
            "возможный боковик" if adx<20 else "переходный рынок")
    return dict(volume_ratio=ratio, rejection_up=reject_up, rejection_down=reject_down, regime=regime)

def describe(d):
    lines=["\n\n🔎 ALMAR 9 — состояние рынка", "Режим 1ч: "+d["regime"]+"."]
    v=d["volume_ratio"]
    if v is not None:
        lines.append(f"Объём 15м: {v:.2f}x медианы 20 предыдущих свечей"+(" — аномально высокий (от 3x)." if v>=3 else "."))
    else:
        lines.append("Объём: недостаточно данных.")
    if d["rejection_up"]:
        lines.append("Цена выходила выше сопротивления, но закрылась обратно в диапазоне.")
    if d["rejection_down"]:
        lines.append("Цена выходила ниже поддержки, но закрылась обратно в диапазоне.")
    if not d["rejection_up"] and not d["rejection_down"]:
        lines.append("На последней свече возврата после пробоя диапазона не обнаружено.")
    lines.append("Это признаки возможного ложного пробоя, а не подтверждение разворота.")
    return "\n".join(lines)

def correlation(left,right,n=48):
    def returns(rows):
        out={}
        for a,b in zip(rows,rows[1:]):
            if int(b[0])-int(a[0])!=3600000:
                continue
            x,y=float(a[4]),float(b[4])
            if min(x,y)>0 and math.isfinite(x+y):
                out[int(b[0])]=math.log(y/x)
        return out
    a,b=returns(left),returns(right)
    common=sorted(set(a)&set(b))[-n:]
    if len(common)!=n or any(y-x!=3600000 for x,y in zip(common,common[1:])):
        raise ValueError("Incomplete aligned hourly history")
    x,y=[a[t] for t in common],[b[t] for t in common]
    if st.pstdev(x)==0 or st.pstdev(y)==0:
        raise ValueError("Zero return variance")
    return st.correlation(x,y),len(common)

def correlation_report(left,right):
    r,n=correlation(left,right)
    desc="чаще двигались в одном направлении" if r>=.5 else "чаще двигались противоположно" if r<=-.5 else "связь слабая или умеренная"
    return f"BTC / TRUMP\nКорреляция часовых доходностей: {r:+.2f}\nПериод: {n} последних закрытых часовых интервалов.\nМонеты: {desc}. Корреляция не предсказывает следующее движение."

def weights_report(symbols):
    if not orderflow.DB.exists():
        return "Нет базы наблюдений."
    lines=["🧠 Веса модели ALMAR (исследование)"]
    now=int(time.time()*1000)
    with closing(sqlite3.connect(orderflow.DB,timeout=5)) as db:
        learning.init(db); db.commit()
        for symbol in symbols:
            lines.append("\n"+symbol)
            for h in learning.HORIZONS:
                samples=learning.training(db,symbol,h,now)
                lines.append(f"{h} мин | {len(samples)} исходов")
                if not learning.eligible(samples):
                    lines.append("Недостаточно данных для расчёта весов.")
                    continue
                w=learning.fit(samples)
                # Index 1 is score difference, then each value and its availability flag.
                vals=[w[1]]+[w[2+2*i] for i in range(7)]
                for name,v in sorted(zip(learning.NAMES,vals),key=lambda x:abs(x[1]),reverse=True):
                    lines.append(f"{name}: {v:+.3f}")
    lines.append("\nКоэффициенты текущей исследовательской модели: знак показывает связь с оценкой роста при прочих равных. Размер зависит от шкалы и взаимосвязи признаков. Это не доказательство полезности или прибыльности. Правила входа не меняются.")
    return "\n".join(lines)

def self_test():
    rows=[[i,100,102,98,100,1,i,100] for i in range(21)]
    rows[-1]=[20,100,104,99,101,1,20,400]
    d=diagnostics(rows,dict(adx=30,bull=25,bear=10))
    assert d["rejection_up"] and not d["rejection_down"] and d["volume_ratio"]==4
    a=[[i*3600000,0,0,0,100+i*i] for i in range(49)]
    b=[[r[0],0,0,0,r[4]*2] for r in a]
    r,n=correlation(a,b)
    assert abs(r-1)<1e-10 and n==48
    try:
        correlation(a[:-1],b)
    except ValueError:
        pass
    else:
        raise AssertionError("Missing interval not rejected")
