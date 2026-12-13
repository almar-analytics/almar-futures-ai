"""Fixed combined research scenario. Never changes TREND6, journal or orders."""
import math
import time
import sqlite3
from contextlib import closing
import level_reactions
import big_trades

WINDOW=900000
REACTION_AGE=300000

def zone(symbol,now,mid):
    if not level_reactions.DB.exists(): return None
    with closing(sqlite3.connect(level_reactions.DB,timeout=3)) as db:
        row=db.execute("""SELECT side,zone_low,zone_high,quote_value,result,end_ts,ts
            FROM approaches WHERE symbol=? AND ts BETWEEN ? AND ?
            ORDER BY ts DESC,side LIMIT 1""",(symbol,now-WINDOW,now)).fetchone()
    if not row: return None
    side,lo,hi,value,result,end,ts=row
    bias=0
    if (result in ("away","through") and end is not None and 0<=now-end<=REACTION_AGE
            and mid is not None and level_reactions.classify(side,lo,hi,mid)==result):
        bias=1 if (side=="bids" and result=="away") or (side=="asks" and result=="through") else -1
    return dict(side=side,lo=lo,hi=hi,value=value,result=result,bias=bias,ts=ts)

def trades(symbol,now):
    if not big_trades.DB.exists(): return None
    with closing(sqlite3.connect(big_trades.DB,timeout=3)) as db:
        rows=db.execute("""SELECT side,SUM(amount),COUNT(*) FROM big_trades_v1
            WHERE symbol=? AND ts BETWEEN ? AND ? AND observed_ms<=?
            GROUP BY side""",(symbol,now-WINDOW,now,now)).fetchall()
    d={s:(v,n) for s,v,n in rows}
    buy,bn=d.get("BUY",(0.,0)); sell,sn=d.get("SELL",(0.,0))
    total=buy+sell
    bias=(1 if buy/total>=.6 else -1 if sell/total>=.6 else 0) if total>0 else 0
    return dict(buy=buy,sell=sell,n=bn+sn,bias=bias)

def decide(l,s,z,t,blocked=False):
    technical=1 if l>=4 and l-s>=2 else -1 if s>=4 and s-l>=2 else 0
    if blocked or not technical or not z or not t: return 0
    return technical if technical==z["bias"]==t["bias"] else 0

def evaluate(symbol,l,s,flow,blocked=False,now=None):
    now=int(time.time()*1000) if now is None else now
    mid=flow.get("mid")
    if not isinstance(mid,(int,float)) or not math.isfinite(mid) or mid<=0 or not 0<=now-flow.get("book_time",0)<=60000:
        mid=None
    try: z=zone(symbol,now,mid)
    except (OSError,sqlite3.Error): z=None
    try: t=trades(symbol,now)
    except (OSError,sqlite3.Error): t=None
    result=decide(l,s,z,t,blocked or mid is None)
    label={1:"🟢 LONG", -1:"🔴 SHORT",0:"⚪ ЖДАТЬ"}[result]
    lines=[label+" — сводный сценарий (демо)",f"Техника: LONG {l}/6 | SHORT {s}/6"]
    if z:
        side="покупки" if z["side"]=="bids" else "продажи"
        reaction={None:"ожидается", "away":"отход", "through":"проход за зону","near":"рядом","missing":"нет данных"}.get(z["result"],"нет данных")
        lines.append(f"Зона {side}: {z['lo']:.8g}–{z['hi']:.8g}; прежний объём {z['value']:,.0f} USDT.")
        lines.append("Реакция: "+reaction+("; подтверждается текущим снимком" if z["bias"] else "; направленного подтверждения нет"))
    else: lines.append("Зона: свежего события приближения нет.")
    if t: lines.append(f"Крупные исполнения 15м: покупка {t['buy']:,.0f} / продажа {t['sell']:,.0f} USDT ({t['n']} записей).")
    else: lines.append("Крупные исполнения: данные недоступны.")
    if mid is None: lines.append("Нет свежей середины стакана.")
    if blocked: lines.append("Проверка риска TREND6 не пройдена.")
    lines.append("Все три условия совпали." if result else "Нет согласования техники, реакции зоны и крупных исполнений.")
    lines.append("Исполнения — полученная выборка; зоны могли измениться. Правило не проверено, только демо.")
    metrics={"combined_v1":result,"combined_zone_bias":z["bias"] if z else None,
             "combined_big_bias":t["bias"] if t else None,
             "combined_big_buy":t["buy"] if t else None,"combined_big_sell":t["sell"] if t else None}
    return "\n".join(lines),metrics

def self_test():
    assert decide(4,2,{"bias":1},{"bias":1})==1
    assert decide(2,5,{"bias":-1},{"bias":-1})==-1
    assert decide(5,1,{"bias":0},{"bias":1})==0
    assert decide(5,1,{"bias":1},{"bias":-1})==0
    assert decide(5,1,{"bias":1},{"bias":1},True)==0
    assert decide(5,1,None,{"bias":1})==0
    from tempfile import TemporaryDirectory
    from pathlib import Path
    from unittest.mock import patch
    with TemporaryDirectory() as folder, patch.object(level_reactions,"DB",Path(folder)/"levels.sqlite3"), patch.object(big_trades,"DB",Path(folder)/"trades.sqlite3"):
        now=1000000
        with closing(sqlite3.connect(level_reactions.DB)) as db:
            level_reactions.init(db)
            db.execute("INSERT INTO approaches VALUES (?,?,?,?,?,?,?,?,?,?)",
                       ("BTCUSDT","bids",650000,99.8,99.9,4000000,100,"away",100.2,950000))
            db.commit()
        with closing(sqlite3.connect(big_trades.DB)) as db:
            big_trades.init(db)
            db.execute("INSERT INTO big_trades_v1 VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       ("BTCUSDT",1,980000,"BUY",100,6000,600000,None,None,None,990000))
            db.commit()
        msg,m=evaluate("BTCUSDT",4,1,{"mid":100.2,"book_time":now},now=now)
        assert m["combined_v1"]==1 and "🟢 LONG" in msg
        assert evaluate("BTCUSDT",4,1,{"mid":99.8,"book_time":now},now=now)[1]["combined_v1"]==0
        assert evaluate("BTCUSDT",4,1,{"mid":100.2,"book_time":now-61000},now=now)[1]["combined_v1"]==0
