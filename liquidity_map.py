"""Visible liquidity zones from sampled public depth, not liquidation estimates."""
import math
import time
from decimal import Decimal
import depth_monitor

WIDTH=Decimal("0.0005") # 0.05% distance buckets
LIMIT=Decimal("0.01") # at most 1% from midpoint

def zones(row,side):
    mid=Decimal(str(row["mid"]))
    groups={}
    for price,qty in row[side].items():
        distance=(mid-price)/mid if side=="bids" else (price-mid)/mid
        if not 0<=distance<=LIMIT:
            continue
        bucket=int(distance/WIDTH)
        group=groups.setdefault(bucket,[])
        group.append((price,qty))
    out=[]
    for group in groups.values():
        low=min(p for p,q in group)
        high=max(p for p,q in group)
        value=sum(float(p)*q for p,q in group)
        nearest=high if side=="bids" else low
        distance=abs(nearest-mid)/mid*100
        out.append((low,high,value,float(distance)))
    return sorted(out,key=lambda z:(-z[2],z[3]))[:3]

def previous_value(history,side,low,high,latest):
    # Compare the exact same absolute price range only if the older
    # returned depth brackets it. Otherwise its absence is unknown.
    for row in reversed(history):
        age=latest-row["ts"]
        if not 0<age<=90000: continue
        prices=row[side]
        if min(prices)<=low<=high<=max(prices):
            value=sum(float(p)*q for p,q in prices.items() if low<=p<=high)
            return value,age//1000
    return None

def describe(symbol,history,now):
    if not history or not 0<=now-history[-1]["ts"]<=depth_monitor.MAX_AGE:
        return symbol+" | карта заявок\nНет свежего снимка стакана."
    row=history[-1]
    mid=row["mid"]
    lines=[symbol+" | карта видимых заявок",
           f"Середина стакана: {mid:.8g} USDT | снимок {(now-row['ts'])//1000} сек. назад."]
    for side,label in (("asks","🔴 Продажа выше цены"),("bids","🟢 Покупка ниже цены")):
        lines.append(label)
        found=zones(row,side)
        if not found:
            lines.append("  Нет видимых уровней в пределах 1%.")
        for low,high,value,distance in found:
            price=f"{float(low):.8g}" if low==high else f"{float(low):.8g}–{float(high):.8g}"
            msg=f"  {price} | ~{value:,.0f} USDT | {distance:.5f}% от середины"
            prev=previous_value(history[:-1],side,low,high,row["ts"])
            if prev is not None:
                old,age=prev
                if old>0:
                    msg+=f" | объём {(value/old-1)*100:+.2f}% за {age} сек."
                else:
                    msg+=f" | в снимке {age} сек. назад объём 0"
            lines.append(msg)
        coverage=max(abs(float(p)/mid-1) for p in row[side])*100
        lines.append(f"  Видимая глубина стороны: до {coverage:.3f}%.")
    lines.append("До 3 зон на сторону; группы по расстоянию 0,05%, только видимые уровни в пределах 1%. Не карта будущих ликвидаций. Заявки могут исчезнуть; это не подтверждённая поддержка/сопротивление и не сигнал.")
    return "\n".join(lines)

def report(symbol):
    with depth_monitor.LOCK:
        history=list(depth_monitor.HISTORY[symbol])
    return describe(symbol,history,int(time.time()*1000))

def self_test():
    D=Decimal
    first={"ts":1000,"mid":100.,"bids":{D("99.99"):2,D("99.97"):3,D("99.9"):1},"asks":{D("100.01"):4,D("100.03"):2,D("100.1"):1}}
    last={**first,"ts":31000,"bids":{D("99.99"):4,D("99.97"):6,D("99.9"):1}}
    z=zones(last,"bids")
    assert len(z)==2 and z[0][:2]==(D("99.97"),D("99.99"))
    assert math.isclose(z[0][2],999.78)
    assert previous_value([first],"bids",D("99.97"),D("99.99"),31000)[1]==30
    assert previous_value([first],"bids",D("99.8"),D("99.99"),31000) is None
    assert "+100.00%" in describe("BTCUSDT",[first,last],31000)
    assert "Нет свежего" in describe("BTCUSDT",[last],200000)
