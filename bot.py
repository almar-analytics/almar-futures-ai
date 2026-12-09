"""ALMAR Futures AI: experimental, read-only market scanner."""
import json
import os
import time
import math
import statistics as st
import urllib.request
import urllib.parse
import urllib.error
from datetime import datetime, timezone

SYMBOLS = os.getenv("SYMBOLS", "BTCUSDT,ETHUSDT,SOLUSDT,TRUMPUSDT").split(",")
BASE = "https://fapi.binance.com"
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT = os.getenv("TELEGRAM_CHAT_ID", "")
PERIOD = 900

def request(url, params=None, post=False):
    data = urllib.parse.urlencode(params or {}).encode()
    if not post and data:
        url += "?" + data.decode()
    req = urllib.request.Request(url, data=data if post else None)
    try:
        with urllib.request.urlopen(req, timeout=25) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code}") from None
    except (urllib.error.URLError, TimeoutError):
        raise RuntimeError("Network unavailable") from None

def telegram(method, params=None):
    if not TOKEN:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN")
    result = request("https://api.telegram.org/bot" + TOKEN + "/" + method, params, True)
    if not result.get("ok"):
        raise RuntimeError("Telegram request failed")
    return result["result"]

def send(message):
    telegram("sendMessage", {"chat_id": CHAT, "text": message})

def ema(values, n):
    if len(values) < n:
        raise ValueError("Not enough samples")
    out = [sum(values[:n]) / n]
    a = 2 / (n + 1)
    for x in values[n:]:
        out.append(a * x + (1 - a) * out[-1])
    return out

def wilder(values, n):
    out = sum(values[:n]) / n
    for x in values[n:]:
        out = (out * (n - 1) + x) / n
    return out

def rsi(values, n=14):
    changes = [b-a for a,b in zip(values, values[1:])]
    gain = wilder([max(x,0) for x in changes], n)
    loss = wilder([max(-x,0) for x in changes], n)
    if loss == 0:
        return 100 if gain else 50
    return 100 - 100 / (1 + gain / loss)

def candles(symbol, interval):
    data = request(BASE + "/fapi/v1/klines", {"symbol":symbol,"interval":interval,"limit":300})
    if not isinstance(data, list):
        raise ValueError("Invalid exchange response")
    now = time.time() * 1000
    rows = [x for x in data if x[6] < now]
    if len(rows) < 250:
        raise ValueError("Not enough closed candles")
    duration = {"15m":900000,"1h":3600000,"4h":14400000}[interval]
    if now - rows[-1][6] > duration + 60000:
        raise ValueError("Stale candles")
    return rows

def indicators(rows):
    c = [float(x[4]) for x in rows]
    h = [float(x[2]) for x in rows]
    l = [float(x[3]) for x in rows]
    v = [float(x[5]) for x in rows]
    m12, m26 = ema(c,12), ema(c,26)
    macd = [a-b for a,b in zip(m12[-len(m26):],m26)]
    hist = macd[-1] - ema(macd,9)[-1]
    tr = [max(h[i]-l[i],abs(h[i]-c[i-1]),abs(l[i]-c[i-1])) for i in range(1,len(c))]
    mid = st.mean(c[-20:])
    sd = st.pstdev(c[-20:])
    return {"price":c[-1],"e20":ema(c,20)[-1],"e50":ema(c,50)[-1],
            "e200":ema(c,200)[-1],"rsi":rsi(c),"macd":hist,
            "atr":wilder(tr,14),"vol":v[-1]/max(st.mean(v[-21:-1]),1e-12),
            "bb_low":mid-2*sd,"bb_high":mid+2*sd}

def analyze(symbol):
    rows = candles(symbol,"15m")
    a = indicators(rows)
    b = indicators(candles(symbol,"1h"))
    d = indicators(candles(symbol,"4h"))
    p = a["price"]
    trend_up = b["e20"] > b["e50"] > b["e200"] and d["price"] > d["e200"]
    trend_down = b["e20"] < b["e50"] < b["e200"] and d["price"] < d["e200"]
    long = [trend_up,p>a["e20"]>a["e50"],50<=a["rsi"]<=68,a["macd"]>0,a["vol"]>=1.2,p<a["bb_high"]]
    short = [trend_down,p<a["e20"]<a["e50"],32<=a["rsi"]<=50,a["macd"]<0,a["vol"]>=1.2,p>a["bb_low"]]
    side = "LONG" if all(long) else "SHORT" if all(short) else "WAIT"
    stamp = datetime.fromtimestamp(rows[-1][6]/1000,timezone.utc).strftime("%d.%m %H:%M UTC")
    out = f"{symbol} | {side}\nСвеча: {stamp}\nЦена закрытия: {p:.8g}\nRSI: {a['rsi']:.1f} | MACD hist: {a['macd']:.5g}\nОбъём: {a['vol']:.2f}x\nLONG {sum(long)}/6 | SHORT {sum(short)}/6"
    if side != "WAIT" and a["atr"]>0:
        risk = 1.5*a["atr"]
        sign = 1 if side=="LONG" else -1
        out += f"\nМодельный вход: {p:.8g}\nSL: {p-sign*risk:.8g}\nTP1: {p+sign*2*risk:.8g}\nTP2: {p+sign*3*risk:.8g}\nR/R: 1:2 / 1:3 до комиссий"
    return side,out,rows[-1][6]

def scan(report_all=False):
    for s in SYMBOLS:
        symbol=s.strip().upper()
        try:
            side, msg, stamp = analyze(symbol)
            print(msg, flush=True)
            if CHAT and TOKEN and (report_all or side!="WAIT"):
                send("ALMAR FUTURES AI | ТЕСТ\n\n"+msg+"\n\nНе торговая команда. Стратегия не проверена.")
        except (RuntimeError,ValueError,KeyError,IndexError,TypeError) as exc:
            print(f"{symbol}: {type(exc).__name__}: {exc}", flush=True)

def main():
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("--once",action="store_true")
    parser.add_argument("--self-test",action="store_true")
    args=parser.parse_args()
    if args.self_test:
        assert ema([10]*30,20)[-1]==10
        assert rsi(list(range(30)))==100
        assert rsi([10]*30)==50
        assert rsi(list(range(30,0,-1)))==0
        print("Indicator smoke tests OK")
        return
    if args.once:
        scan(True)
        return
    if not TOKEN or not CHAT:
        raise SystemExit("Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID first")
    send("ALMAR FUTURES AI: тестовый режим. /scan — анализ, /start — помощь.")
    next_scan=0
    offset=0
    while True:
        try:
            now=time.time()
            if now>=next_scan:
                next_scan=(math.floor(now/PERIOD)+1)*PERIOD+10
                scan()
            updates=telegram("getUpdates",{"offset":offset,"timeout":10,"allowed_updates":json.dumps(["message"])})
            for update in updates:
                offset=max(offset,update["update_id"]+1)
                msg=update.get("message",{})
                if str(msg.get("chat",{}).get("id"))!=CHAT:
                    continue
                cmd=msg.get("text","").split("@")[0].strip()
                if cmd=="/scan":
                    scan(True)
                elif cmd=="/start":
                    send("Команды: /scan — текущие условия. Сигналы проверяются каждые 15 минут. Только тестовый режим.")
        except RuntimeError as exc:
            print(str(exc),flush=True)
            time.sleep(10)

if __name__=="__main__":
    main()
