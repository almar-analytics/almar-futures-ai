"""Forward-only simulated signal journal, separate from real trades."""
import json
import math
import os
import time
from pathlib import Path

PATH = Path(__file__).with_name("signal_journal.json")
MINUTE = 60000
DAY = 1440 * MINUTE
FEE = 0.0005  # illustrative fee per execution; not account-specific

def load():
    if not PATH.exists():
        return []
    return json.loads(PATH.read_text(encoding="utf-8"))

def save(records):
    temp = PATH.with_suffix(".tmp")
    temp.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, PATH)

def register(symbol, side, candle, ref, risk, now=None, strategy_id="legacy"):
    if side not in ("LONG", "SHORT") or not all(math.isfinite(x) and x > 0 for x in (ref, risk)):
        return False
    records = load()
    if any(r["symbol"] == symbol and (r["candle"] == candle or r["status"] in ("pending", "open")) for r in records):
        return False
    now = int(time.time()*1000) if now is None else now
    start = (now // MINUTE + 1) * MINUTE
    records.append(dict(symbol=symbol, side=side, candle=candle, ref=ref, risk=risk, strategy_id=strategy_id,
                        status="pending", start=start, cursor=start, end=start+DAY))
    save(records)
    return True

def close(r, price, status):
    sign = 1 if r["side"] == "LONG" else -1
    entry = r["entry"]
    net = sign*(price-entry)/entry - FEE*(1+price/entry)
    r.update(status=status, exit=price, net_pct=net*100, net_r=net*entry/r["risk"])

def apply_candle(r, row):
    ts = int(row[0])
    if ts != r["cursor"]:
        return False
    o,h,l,c = map(float, (row[1],row[2],row[3],row[4]))
    if not all(math.isfinite(x) and x>0 for x in (o,h,l,c)) or l>min(o,c) or h<max(o,c):
        return False
    sign = 1 if r["side"] == "LONG" else -1
    if r["status"] == "pending":
        if abs(o-r["ref"]) > 0.2*r["risk"] or o-2*r["risk"] <= 0:
            r["status"]="skipped"
            return True
        r.update(status="open", entry=o, stop=o-sign*r["risk"], target=o+sign*2*r["risk"])
    sl,tp = r["stop"],r["target"]
    hit_sl = l<=sl if sign==1 else h>=sl
    hit_tp = h>=tp if sign==1 else l<=tp
    # An adverse opening gap is priced at the open. If both levels are
    # crossed in a minute, use the conservative stop-first convention.
    if sign*(o-sl)<=0:
        close(r,o,"loss")
    elif sign*(o-tp)>=0:
        close(r,tp,"win")
    elif hit_sl:
        close(r,sl,"loss")
    elif hit_tp:
        close(r,tp,"win")
    elif ts+MINUTE>=r["end"]:
        close(r,c,"expired")
    r["cursor"]=ts+MINUTE
    return True

def refresh(fetch, now=None):
    now = int(time.time()*1000) if now is None else now
    records=load()
    errors=[]
    for r in records:
        if r["status"] not in ("pending","open"):
            continue
        try:
            for _ in range(2):
                if r["cursor"]+MINUTE>now:
                    break
                rows=fetch(r["symbol"],r["cursor"],min(r["end"]-1,now-1))
                if not isinstance(rows,list):
                    raise ValueError("Invalid minute data")
                progressed=False
                for row in rows:
                    if int(row[6])>=now:
                        break
                    if not apply_candle(r,row):
                        raise ValueError("Missing or invalid minute candle")
                    progressed=True
                    if r["status"] not in ("pending","open"):
                        break
                if not progressed or r["status"] not in ("pending","open"):
                    break
        except (RuntimeError,ValueError,IndexError,KeyError,TypeError) as exc:
            errors.append(r["symbol"]+": "+type(exc).__name__)
    save(records)
    return errors

def summary(errors=None):
    all_rows=load()
    rows=[r for r in all_rows if r.get("strategy_id")=="trend6-v1"]
    closed=[r for r in rows if r["status"] in ("win","loss","expired")]
    wins=sum(r["net_pct"]>0 for r in closed)
    losses=sum(r["net_pct"]<0 for r in closed)
    text="📊 ALMAR TREND 6 v1 — статистика (виртуально)\n"
    text+=f"Сохранено сигналов прежних версий (не входят в отчёт): {len(all_rows)-len(rows)}\n"
    text+=f"Записано: {len(rows)}\nОжидают входа: {sum(r['status']=='pending' for r in rows)}\nОткрыто: {sum(r['status']=='open' for r in rows)}\nПропущено (цена ушла): {sum(r['status']=='skipped' for r in rows)}\n"
    text+=f"\nЗавершено: {len(closed)}\nВ плюс: {wins}\nВ минус: {losses}\nБез прибыли/убытка: {len(closed)-wins-losses}"
    if closed:
        text+=f"\nДоля прибыльных: {100*wins/len(closed):.1f}%\nСумма результата: {sum(r['net_r'] for r in closed):+.2f} R\nСредний результат на позицию: {sum(r['net_pct'] for r in closed)/len(closed):+.2f}%"
        for symbol in sorted({r["symbol"] for r in rows}):
            subset=[r for r in closed if r["symbol"]==symbol]
            if subset:
                text+=f"\n{symbol}: {sum(r['net_pct']>0 for r in subset)}/{len(subset)} в плюс"
    if errors:
        text+="\n\nЧасть данных ещё не получена: "+", ".join(errors)
    return text+"\n\nМодель: одна позиция на монету, вход на открытии следующей полной минутной свечи после сигнала, TP1=2R, стоп=1R, выход через 24ч, если уровни не достигнуты. Если стоп и цель внутри одной свечи — стоп первым. Комиссия 0,05% за исполнение; без funding, проскальзывания и плеча. Это не реальные сделки и не доказательство будущей прибыли."

def self_test():
    base=dict(side="LONG",ref=100,risk=1,start=0,cursor=0,end=DAY,status="pending")
    a=base.copy()
    assert apply_candle(a,[0,100,102,99,101,0,59999])
    assert a["status"]=="loss" and a["net_r"] < -1
    b=base.copy()
    assert apply_candle(b,[0,100,102,99.5,101,0,59999])
    assert b["status"]=="win" and 1.8<b["net_r"]<2
    c=base.copy()
    assert apply_candle(c,[0,101,102,100,101,0,59999]) and c["status"]=="skipped"
    d=dict(base,side="SHORT")
    assert apply_candle(d,[0,100,100.5,98,99,0,59999]) and d["status"]=="win"
