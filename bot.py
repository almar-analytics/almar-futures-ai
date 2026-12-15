"""ALMAR Futures AI: experimental, read-only market scanner."""
import json
import http.client
import journal
import market_context
import strategy
import orderflow
import forecast_review
import learning
import market_insight
import live_insight
import volume_research
import news_insight
import depth_monitor
import liquidity_map
import level_reactions
import regime_research
import adaptive_model
import big_trades
import combined_scan
import risk_alerts
import os
import time
import math
import statistics as st
import urllib.request
import urllib.parse
import urllib.error
from datetime import datetime, timezone, timedelta

SYMBOLS = ["BTCUSDT", "TRUMPUSDT"]
BASE = "https://fapi.binance.com"
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT = os.getenv("TELEGRAM_CHAT_ID", "")
PERIOD = 900
AUTO_LAST = {}
AUTO_DIRECTION = {}
AUTO_REPEAT = 3600  # repeat same direction no more often than hourly
ZONE_RECHECK_DELAY = 330  # allow the sampled five-minute reaction to be recorded

def auto_ready(last, now):
    return last is None or now-last >= PERIOD

def should_notify(direction, last, previous_direction, now):
    # No automatic WAIT/anomaly-only notices. Direction changes still obey cooldown.
    return direction in (-1,1) and auto_ready(last,now) and (
        previous_direction!=direction or last is None or now-last>=AUTO_REPEAT)

def zone_notice_symbols(notices):
    return {symbol for notice in notices for symbol in SYMBOLS
            if notice.splitlines() and symbol in notice.splitlines()[0].split()}

def request(url, params=None, post=False):
    data = urllib.parse.urlencode(params or {}).encode()
    if not post and data:
        url += "?" + data.decode()
    # Retry read-only calls, but never blindly retry sendMessage:
    # the remote server could have accepted it before disconnecting.
    attempts = 3 if not post or url.endswith("/getUpdates") else 1
    for attempt in range(attempts):
        try:
            req = urllib.request.Request(url, data=data if post else None)
            with urllib.request.urlopen(req, timeout=25) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            failure = f"HTTP {exc.code}"
            retryable = exc.code in (408, 500, 502, 503, 504)
        except (OSError, http.client.HTTPException, ValueError) as exc:
            failure = "Network/response error: " + type(exc).__name__
            retryable = True
        if not retryable or attempt+1 >= attempts:
            raise RuntimeError(failure) from None
        print(f"{failure}; retry {attempt+2}/{attempts}", flush=True)
        time.sleep(2 ** (attempt+1))

def telegram(method, params=None):
    if not TOKEN:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN")
    result = request("https://api.telegram.org/bot" + TOKEN + "/" + method, params, True)
    if not result.get("ok"):
        raise RuntimeError("Telegram request failed")
    return result["result"]

def bot_commands():
    return [
        {"command":"scan","description":"LONG / SHORT / ЖДАТЬ"},
        {"command":"forecast","description":"Прогноз и обучение ИИ"},
        {"command":"analysis","description":"Аналитика рынка"},
        {"command":"stats","description":"Статистика эффективности"},
        {"command":"calc","description":"Калькулятор сделки"}
    ]

SECTIONS={
    "analysis":[[("📊 Подробный анализ","detail"),("⚡ Ликвидации","liquidations")],
                [("🐋 Крупные заявки","whales"),("🗺 Карта заявок","liquidity")],
                [("📰 Новости","news"),("🌡 Настроения BTC","sentiment")],
                [("Связь BTC и TRUMP","correlation"),("Крупные сделки","bigtrades")]],
    "stats":[[("Точность направления","quality"),("Веса модели","weights")],
             [("Аномальные объёмы","anomalies"),("Реакции на зоны","levels")],
             [("Режимы рынка","regimes")]],
    "forecast":[[("Обучение ИИ","learn"),("Сравнение моделей","adaptive")]],
}
MENU_ACTIONS={command for rows in SECTIONS.values() for row in rows for _,command in row}

def section_menu(section):
    return {"inline_keyboard":[[{"text":label,"callback_data":"menu:"+command} for label,command in row]
                               for row in SECTIONS[section]]}

def callback_command(data):
    if isinstance(data,str) and data.startswith("menu:") and data[5:] in MENU_ACTIONS:
        return "/"+data[5:]
    return None

def setup_menu():
    telegram("setMyCommands", {"commands":json.dumps(bot_commands(),ensure_ascii=False)})
    telegram("setChatMenuButton", {"chat_id":CHAT,"menu_button":json.dumps({"type":"commands"})})

def send(message, markup=None):
    payload = {"chat_id": CHAT, "text": message}
    if markup is not None:
        payload["reply_markup"] = json.dumps(markup,ensure_ascii=False)
    telegram("sendMessage", payload)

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

def short_report(symbol, side, stamp, p, risk, long, short, guard, trend):
    pair=symbol[:-4]+"/USDT" if symbol.endswith("USDT") else symbol
    l,s=sum(long),sum(short)
    lines=[pair+" | "+stamp,
           {"LONG":"🟢 LONG — сценарий роста (тест)",
            "SHORT":"🔴 SHORT — сценарий падения (тест)",
            "WAIT":"⚪ ЖДАТЬ — вход не подтверждён"}[side],
           f"LONG {l}/6 | SHORT {s}/6",
           f"Цена закрытия: {p:.8g} USDT"]
    if side=="WAIT":
        if guard:
            lines.append("Причина: "+guard)
        elif max(l,s)==6:
            lines.append("Причина: не пройдена проверка риска.")
        elif l==s:
            lines.append("Причина: нет явного перевеса.")
        else:
            bias,checks=("роста",long) if l>s else ("падения",short)
            names=["тренд 4ч","сила тренда 1ч","направление цены","импульс","объём","пробой уровня"]
            missing=[name for name,ok in zip(names,checks) if not ok]
            lines.append("Больше условий в пользу "+bias+".")
            lines.append("Не подтверждены: "+", ".join(missing)+".")
    else:
        sign=1 if side=="LONG" else -1
        lines.extend(["Причина: все 6 условий совпали.",
                      f"Виртуальный вход: {p:.8g}",
                      f"Стоп (SL): {p-sign*risk:.8g}",
                      f"Цель (TP1): {p+sign*2*risk:.8g}",
                      f"Цель (TP2): {p+sign*3*risk:.8g}"])
        if guard: lines.append(guard)
    lines.append("Стратегия не прошла тест. Только демо; баллы — не вероятность прибыли.")
    return "\n".join(lines)

def selected_pairs(parts):
    if len(parts)==1:
        return None
    if len(parts)!=2:
        raise ValueError("Укажи BTC или TRUMP.")
    name=parts[1].upper().replace("/","")
    if name in ("BTC","TRUMP"): name+="USDT"
    if name not in SYMBOLS: raise ValueError("Доступны BTC и TRUMP.")
    return [name]

def analyze(symbol, details=None):
    rows = candles(symbol,"15m")
    a = indicators(rows)
    hour = candles(symbol,"1h")
    b = indicators(hour)
    d = indicators(candles(symbol,"4h"))
    p = a["price"]
    trend_up = b["e20"] > b["e50"] > b["e200"] and d["price"] > d["e200"]
    trend_down = b["e20"] < b["e50"] < b["e200"] and d["price"] < d["e200"]
    ctx = market_context.local_context(rows,hour,a["atr"])
    long, short = strategy.evaluate(a,b,d,ctx)
    side = strategy.decision(long,short)
    extra = market_context.external(symbol,lambda path, params: request(BASE+path,params))
    flow = orderflow.collect(symbol,rows,lambda path, params: request(BASE+path,params))
    guard = ""
    if side != "WAIT":
        quote = request(BASE + "/fapi/v1/ticker/price", {"symbol":symbol})
        live = float(quote["price"])
        age = time.time() - float(quote["time"])/1000
        if not math.isfinite(live) or live <= 0 or age > 60 or age < -60:
            side = "WAIT"
            guard = "Свежая рыночная цена не подтверждена."
        elif a["atr"] <= 0 or abs(live-p) > 0.3*a["atr"]:
            side = "WAIT"
            guard = f"Цена уже сместилась от сигнала (сейчас {live:.8g}); не догонять движение."
        else:
            guard = f"Последняя цена при проверке: {live:.8g} USDT. Цена исполнения может отличаться."
    stamp = datetime.fromtimestamp((rows[-1][6]+1)/1000,timezone.utc).astimezone(timezone(timedelta(hours=5))).strftime("%d.%m %H:%M UTC+5")
    labels = {
        "LONG": "🟢 LONG — возможный вход на рост",
        "SHORT": "🔴 SHORT — возможный вход на падение",
        "WAIT": "⚪ ЖДАТЬ — пока не входить"
    }
    if trend_up:
        trend = "Основной тренд восходящий."
    elif trend_down:
        trend = "Основной тренд нисходящий."
    else:
        trend = "На графиках 1 и 4 часа нет согласованного тренда."
    if a["macd"] > 0:
        impulse = "Импульс больше направлен вверх."
    elif a["macd"] < 0:
        impulse = "Импульс больше направлен вниз."
    else:
        impulse = "Выраженного импульса нет."
    if a["rsi"] >= 70:
        momentum = "Цена могла вырасти слишком быстро; возможен откат."
    elif a["rsi"] <= 30:
        momentum = "Цена могла упасть слишком быстро; возможен отскок."
    else:
        momentum = "Нет выраженной перекупленности или перепроданности."
    volume = "Объём подтверждает движение." if a["vol"] >= 1.2 else "Объём недостаточен для подтверждения по нашей стратегии."
    names = strategy.NAMES
    pair = symbol[:-4]+"/USDT" if symbol.endswith("USDT") else symbol
    out = f"{labels[side]}\n{pair}\n\nЦена закрытия: {p:.8g} USDT\nСвеча закрылась: {stamp}\n\nПочему:\n• {trend}\n• {impulse}\n• {momentum} (RSI {a['rsi']:.1f})\n• {volume} ({a['vol']:.2f}x от среднего)\n\nУсловия стратегии: LONG {sum(long)}/6 | SHORT {sum(short)}/6"
    if side == "WAIT":
        if guard and (all(long) or all(short)):
            out += "\nУсловия совпали, но проверка актуальности не пройдена."
        elif sum(long) == sum(short):
            out += "\nПреимущество по числу условий отсутствует."
        else:
            bias = "LONG" if sum(long)>sum(short) else "SHORT"
            checks = long if bias=="LONG" else short
            missing = [name for name, ok in zip(names, checks) if not ok]
            out += "\nБольше условий за "+bias+", но это не сигнал входа.\nНе хватает: "+", ".join(missing)+"."
        out += "\n\nИтог: пропустить вход по этой стратегии и дождаться нового анализа."
    elif math.isfinite(a["atr"]) and a["atr"] > 0 and p>4.5*a["atr"]:
        risk = 1.5*a["atr"]
        sign = 1 if side=="LONG" else -1
        out += f"\n\nПлан виртуальной сделки:\nВход (цена свечи): {p:.8g}\nStop Loss (ограничение убытка): {p-sign*risk:.8g}\nTake Profit 1 (цель): {p+sign*2*risk:.8g}\nTake Profit 2 (цель): {p+sign*3*risk:.8g}\nРиск/цель: 1:2 / 1:3 до комиссий.\n\nИтог: все условия совпали; можно проверить сценарий на демо, не на реальных деньгах."
    else:
        side = "WAIT"
        out = f"⚪ ЖДАТЬ — невозможно рассчитать риск.\n{pair}"
    if guard:
        out += "\n\n" + guard
    out += "\n\n" + strategy.score_report(long,short)
    out += market_context.report(ctx,extra,side).replace("не новые условия входа", "не дополнительные баллы")
    out += orderflow.report(flow)
    insight = market_insight.diagnostics(rows,ctx)
    insight["volatility_ratio_v1"]=regime_research.volatility(rows)
    depth = depth_monitor.current(symbol)
    depth_monitor.remember_flow(symbol,flow)
    notes = live_insight.anomaly(symbol,rows,insight)
    out += market_insight.describe(insight)
    combined, combined_metrics = combined_scan.evaluate(symbol,sum(long),sum(short),flow,blocked=(side=="WAIT" and (max(sum(long),sum(short))==6 or bool(guard))))
    brief = pair+" | "+stamp+"\n"+combined
    brief += f"\nЦена закрытия: {p:.8g} USDT"
    if side!="WAIT" and combined_metrics["combined_v1"]==(1 if side=="LONG" else -1):
        sign=1 if side=="LONG" else -1
        risk=1.5*a["atr"]
        brief+=f"\nВиртуальный вход: {p:.8g} | SL: {p-sign*risk:.8g} | TP1: {p+sign*2*risk:.8g} | TP2: {p+sign*3*risk:.8g}"
    out += "\n\n"+combined
    if details is not None:
        details.update(ref=p, risk=1.5*a["atr"], long_score=sum(long), short_score=sum(short), flow={**flow, **extra, **insight, **depth, "flow_agreement":depth_monitor.flow_bias(flow), **combined_metrics}, notes=notes, candle_move=100*(p/float(rows[-1][1])-1), volume_ratio=insight["volume_ratio"], brief=brief)
    return side,out,rows[-1][6]

def refresh_journal():
    return journal.refresh(lambda symbol, start, end: request(BASE + "/fapi/v1/klines", {"symbol":symbol,"interval":"1m","startTime":start,"endTime":end,"limit":1000}))

def refresh_quality():
    return forecast_review.refresh(
        lambda symbol,start,end: request(BASE+"/fapi/v1/klines",{"symbol":symbol,"interval":"1m","startTime":start,"endTime":end,"limit":1000}),
        SYMBOLS)

def scan(report_all=False, selected=None, detailed=False, event_symbols=()):
    try:
        for error in refresh_journal():
            print("Journal: "+error, flush=True)
    except (OSError, ValueError) as exc:
        print("Journal unavailable: "+type(exc).__name__, flush=True)
    for s in (SYMBOLS if selected is None else selected):
        symbol=s.strip().upper()
        try:
            details = {}
            side, msg, stamp = analyze(symbol, details)
            print(msg, flush=True)
            try:
                orderflow.save(symbol,stamp,details["ref"],details["long_score"],details["short_score"],side,details["flow"])
                learning.record(symbol)
                adaptive_model.record(symbol)
            except (OSError, ValueError, orderflow.sqlite3.Error) as exc:
                print("Observation store: "+type(exc).__name__,flush=True)
            notice=None
            combined_direction=details["flow"]["combined_v1"]
            allowed=should_notify(combined_direction,AUTO_LAST.get(symbol),AUTO_DIRECTION.get(symbol),time.monotonic())
            if CHAT and TOKEN and not report_all and allowed:
                notice=live_insight.alert(symbol,stamp,details["notes"],details["brief"],
                                          details["candle_move"],details["volume_ratio"])
            if CHAT and TOKEN and (report_all or allowed):
                body=notice or (("ALMAR INTELLIGENCE 20.2 | ИССЛЕДОВАНИЕ\n\n"+msg+"\n\nСтратегия TREND 6 не прошла годовой тест. Только виртуальная проверка.") if detailed else details["brief"])
                if not report_all and symbol in event_symbols and not notice:
                    body="🔎 Проверка реакции на зону\n"+body
                send(body)
                if not report_all:
                    AUTO_LAST[symbol]=time.monotonic()
                    AUTO_DIRECTION[symbol]=combined_direction
            # Continue the virtual TREND6 journal even when a notification is suppressed.
            if CHAT and TOKEN and side != "WAIT":
                try:
                    journal.register(symbol, side, stamp, details["ref"], details["risk"], strategy_id="trend6-v1")
                except (OSError, ValueError) as exc:
                    print("Journal unavailable: "+type(exc).__name__, flush=True)
        except (RuntimeError,ValueError,KeyError,IndexError,TypeError) as exc:
            print(f"{symbol}: {type(exc).__name__}: {exc}", flush=True)
            if report_all and CHAT and TOKEN:
                try:
                    send(f"{symbol} | ⚪ Анализ недоступен: не удалось получить или обработать данные. Повтори запрос позже.")
                except RuntimeError:
                    pass

    try:
        for error in refresh_quality():
            print("Quality: "+error,flush=True)
    except (OSError, ValueError, orderflow.sqlite3.Error) as exc:
        print("Quality store: "+type(exc).__name__,flush=True)

def calculate_trade(side, entry, stop, target, margin, leverage, fee):
    if side not in ("LONG","SHORT"):
        raise ValueError("Укажи LONG или SHORT.")
    vals = (entry,stop,target,margin,leverage,fee)
    if not all(math.isfinite(x) for x in vals) or min(vals[:5]) <= 0 or leverage < 1 or not 0 <= fee < 100:
        raise ValueError("Проверь числа: положительные цены, маржа, плечо от 1, комиссия в процентах.")
    sign = 1 if side=="LONG" else -1
    if sign*(entry-stop)<=0 or sign*(target-entry)<=0:
        raise ValueError("Для LONG стоп ниже входа, цель выше. Для SHORT наоборот.")
    notional=margin*leverage
    qty=notional/entry
    rate=fee/100
    gain=sign*(target-entry)*qty-rate*qty*(entry+target)
    loss=sign*(stop-entry)*qty-rate*qty*(entry+stop)
    if not all(math.isfinite(x) for x in (notional,qty,gain,loss)):
        raise ValueError("Слишком большие числа.")
    return notional,gain,loss

def calc_message(parts):
    if len(parts)!=8:
        return "Формат:\n/calc LONG вход стоп цель маржа плечо комиссия%\nПример расчёта (не сигнал):\n/calc LONG 100 98 104 20 1 0.05\n0.05 означает 0,05% за каждое исполнение. Введи свою фактическую ставку."
    side=parts[1].upper()
    entry,stop,target,margin,lev,fee=[float(x.replace(",", ".")) for x in parts[2:]]
    size,gain,loss=calculate_trade(side,entry,stop,target,margin,lev,fee)
    rr=gain/abs(loss)
    return f"🧮 Ручной расчёт {side}\nРазмер позиции: {size:.2f} USDT\nРезультат при цели: {gain:+.2f} USDT\nРезультат при стопе: {loss:+.2f} USDT\nДоход/риск после комиссий: {rr:.2f}\nКомиссия на каждое исполнение: {fee:g}%\nБез funding, проскальзывания и ликвидации. Фактический убыток может быть больше. Не открывает сделку."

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
        assert calculate_trade("LONG",100,98,104,20,1,0)==(20,0.8,-0.4)
        assert calculate_trade("SHORT",100,102,96,20,1,0)==(20,0.8,-0.4)
        journal.self_test()
        market_context.self_test()
        strategy.self_test()
        orderflow.self_test()
        forecast_review.self_test()
        learning.self_test()
        market_insight.self_test()
        live_insight.self_test()
        volume_research.self_test()
        news_insight.self_test()
        depth_monitor.self_test()
        liquidity_map.self_test()
        level_reactions.self_test()
        regime_research.self_test()
        adaptive_model.self_test()
        big_trades.self_test()
        combined_scan.self_test()
        risk_alerts.self_test()
        assert auto_ready(None,0) and auto_ready(0,900) and not auto_ready(0,899)
        assert not should_notify(0,None,None,0)
        assert should_notify(1,None,None,0)
        assert not should_notify(1,0,1,3599)
        assert should_notify(1,0,1,3600)
        assert not should_notify(-1,0,1,899)
        assert should_notify(-1,0,1,900)
        assert zone_notice_symbols(["🔎 BTCUSDT | 18:00","🔎 BTCUSDT | 18:01","🔎 TRUMPUSDT | 18:01","unknown"])==set(SYMBOLS)
        assert selected_pairs(["/scan","btc"])==["BTCUSDT"]
        assert selected_pairs(["/detail","TRUMP/USDT"])==["TRUMPUSDT"]
        brief=short_report("BTCUSDT","WAIT","12.12 20:00 UTC+5",100,1,[True]*5+[False],[False]*6,"","")
        assert "LONG 5/6" in brief and "пробой уровня" in brief and "Виртуальный вход" not in brief
        brief=short_report("BTCUSDT","SHORT","12.12 20:00 UTC+5",100,1,[False]*6,[True]*6,"","")
        assert "Стоп (SL): 101" in brief and "Цель (TP1): 98" in brief
        assert "Только демо" in brief
        assert [x["command"] for x in bot_commands()]==["scan","forecast","analysis","stats","calc"]
        assert callback_command("menu:detail")=="/detail"
        assert callback_command("menu:calc") is None
        assert callback_command("menu:unknown") is None
        assert set(MENU_ACTIONS)=={"detail","liquidations","whales","liquidity","news","sentiment","correlation","quality","weights","anomalies","levels","learn","regimes","adaptive","bigtrades"}
        for section in SECTIONS:
            assert all(callback_command(b["callback_data"]) for row in section_menu(section)["inline_keyboard"] for b in row)
        from unittest.mock import patch
        with patch("urllib.request.urlopen", side_effect=http.client.RemoteDisconnected("test")) as mock, patch("time.sleep"):
            try:
                request(BASE+"/fapi/v1/klines")
            except RuntimeError as exc:
                assert "RemoteDisconnected" in str(exc)
            else:
                raise AssertionError("Network error not handled")
            assert mock.call_count == 3
        with patch("urllib.request.urlopen", side_effect=http.client.RemoteDisconnected("test")) as mock:
            try:
                request("https://example.invalid/sendMessage", post=True)
            except RuntimeError:
                pass
            else:
                raise AssertionError("Network error not handled")
            assert mock.call_count == 1
        print("Indicator, calculator, journal, network, market context, order flow, forecast review, learning, market insight, live insight, volume research, news, depth monitor, liquidity map, level reactions, regime research, adaptive model, big trades, combined scan and risk alert smoke tests OK")
        return
    if args.once:
        scan(True)
        return
    if not TOKEN or not CHAT:
        raise SystemExit("Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID first")
    try:
        setup_menu()
    except RuntimeError as exc:
        print("Telegram menu: "+str(exc),flush=True)
    try:
        send("ALMAR INTELLIGENCE 20.2: команды доступны в меню Telegram. Ручной режим, стратегия экспериментальная.", {"remove_keyboard":True})
    except RuntimeError as exc:
        print("Startup notification: "+str(exc),flush=True)
    big_trades.start(lambda s: request(BASE+"/fapi/v1/openInterest",{"symbol":s}))
    risk_alerts.start(send)
    live_insight.start()
    depth_monitor.start(lambda s: request(BASE+"/fapi/v1/depth",{"symbol":s,"limit":1000}),level_reactions.observe)
    next_scan=0
    zone_due={}
    offset=0
    while True:
        try:
            # Both monitors continue storing events; never push raw notices.
            big_trades.drain()
            now=time.time()
            for symbol in zone_notice_symbols(level_reactions.drain()):
                zone_due[symbol]=now+ZONE_RECHECK_DELAY
            due=[symbol for symbol,deadline in zone_due.items() if now>=deadline]
            if now>=next_scan:
                next_scan=(math.floor(now/PERIOD)+1)*PERIOD+10
                scan(event_symbols=due)
            elif due:
                scan(selected=due,event_symbols=due)
            for symbol in due:
                zone_due.pop(symbol,None)
            updates=telegram("getUpdates",{"offset":offset,"timeout":10,"allowed_updates":json.dumps(["message","callback_query"])})
            for update in updates:
                offset=max(offset,update["update_id"]+1)
                callback=update.get("callback_query")
                if callback:
                    if str(callback.get("message",{}).get("chat",{}).get("id"))!=CHAT or str(callback.get("from",{}).get("id"))!=CHAT:
                        continue
                    telegram("answerCallbackQuery",{"callback_query_id":callback["id"]})
                    data=callback.get("data","")
                    allowed={s.strip().upper() for s in SYMBOLS}
                    if data.startswith("scan:") and data[5:] in allowed:
                        scan(True,[data[5:]])
                        continue
                    raw=callback_command(data)
                    if raw is None:
                        continue
                else:
                    msg=update.get("message",{})
                    if str(msg.get("chat",{}).get("id"))!=CHAT:
                        continue
                    raw=msg.get("text","").strip()
                allowed={s.strip().upper() for s in SYMBOLS}
                candidate=raw.replace("/","").upper()
                if candidate in allowed:
                    scan(True,[candidate])
                    continue
                raw={"Анализ всех монет":"/scan","Статистика":"/stats","Калькулятор":"/calc","Помощь":"/start"}.get(raw,raw)
                parts=raw.split()
                cmd=parts[0].split("@")[0] if parts else ""
                if cmd=="/analysis":
                    send("📊 Аналитика рынка | выбери отчёт",section_menu("analysis"))
                elif cmd=="/risk":
                    send(risk_alerts.report())
                elif cmd=="/bigtrades":
                    try:
                        send(big_trades.report(selected_pairs(parts) or SYMBOLS))
                    except (OSError, ValueError, orderflow.sqlite3.Error):
                        send("История крупных сделок пока недоступна.")
                elif cmd=="/adaptive":
                    try:
                        pairs=selected_pairs(parts) or SYMBOLS
                        errors=refresh_quality()
                        send(adaptive_model.report(pairs)+("\nЧасть исходов недоступна." if errors else ""))
                    except (OSError, ValueError, orderflow.sqlite3.Error):
                        send("Сравнение моделей пока недоступно.")
                elif cmd=="/regimes":
                    try:
                        pairs=selected_pairs(parts) or SYMBOLS
                        errors=refresh_quality()
                        for s in pairs:
                            send(regime_research.report(s)+("\nЧасть исходов недоступна." if errors else ""))
                    except (OSError, ValueError, orderflow.sqlite3.Error):
                        send("Исследование режимов пока недоступно.")
                elif cmd=="/levels":
                    try:
                        send(level_reactions.report(selected_pairs(parts) or SYMBOLS))
                    except (OSError, ValueError, orderflow.sqlite3.Error):
                        send("Статистика уровней пока недоступна.")
                elif cmd=="/liquidity":
                    try:
                        pairs=selected_pairs(parts) or SYMBOLS
                        send("\n\n".join(liquidity_map.report(s) for s in pairs))
                    except (ValueError, KeyError, ArithmeticError):
                        send("Доступны /liquidity BTC и /liquidity TRUMP. Проверь свежесть данных.")
                elif cmd=="/whales":
                    try:
                        pairs=selected_pairs(parts) or SYMBOLS
                        send("\n\n".join(depth_monitor.report(s) for s in pairs))
                    except (ValueError, KeyError):
                        send("Доступны /whales BTC и /whales TRUMP.")
                elif cmd=="/news":
                    try:
                        pairs=selected_pairs(parts)
                        send(news_insight.news_report(pairs[0] if pairs else None))
                    except (OSError, ValueError, TypeError):
                        send("Новости недоступны или неверная монета. /news BTC или /news TRUMP.")
                elif cmd=="/sentiment":
                    try:
                        send(news_insight.sentiment_report())
                    except (OSError, ValueError, KeyError, IndexError, TypeError):
                        send("Свежий индекс настроений пока недоступен.")
                elif cmd=="/anomalies":
                    try:
                        pairs=selected_pairs(parts) or SYMBOLS
                        errors=refresh_quality()
                        result=volume_research.report(pairs)
                        if errors:
                            result+="\nЧасть исходов пока недоступна."
                        send(result)
                    except (OSError, ValueError, orderflow.sqlite3.Error):
                        send("Исследование объёмов недоступно. Проверь /learn или повтори запрос.")
                elif cmd=="/forecast":
                    try:
                        send(live_insight.forecast(selected_pairs(parts) or SYMBOLS),section_menu("forecast"))
                    except (OSError, ValueError, orderflow.sqlite3.Error):
                        send("Прогноз пока недоступен.")
                elif cmd=="/liquidations":
                    send(live_insight.liquidation_report())
                elif cmd=="/weights":
                    try:
                        send(market_insight.weights_report(SYMBOLS))
                    except (OSError, ValueError, orderflow.sqlite3.Error):
                        send("Веса модели пока недоступны.")
                elif cmd=="/correlation":
                    try:
                        send(market_insight.correlation_report(candles("BTCUSDT","1h"),candles("TRUMPUSDT","1h")))
                    except (RuntimeError, ValueError, KeyError, IndexError, TypeError):
                        send("Корреляция недоступна: не хватает корректных данных.")
                elif cmd=="/learn":
                    try:
                        errors=refresh_quality()
                        msg=learning.report(SYMBOLS)
                        if errors:
                            msg+="\nЧасть исходов пока недоступна."
                        send(msg)
                    except (OSError, ValueError, orderflow.sqlite3.Error) as exc:
                        send("Модель пока недоступна. Проверь журнал программы.")
                elif cmd=="/quality":
                    try:
                        send(forecast_review.report(SYMBOLS,refresh_quality()))
                    except (OSError, ValueError, orderflow.sqlite3.Error) as exc:
                        send("Проверка направления пока недоступна. Проверь журнал программы.")
                elif cmd=="/stats":
                    try:
                        send(journal.summary(refresh_journal())+"\n\n"+orderflow.count_report(),section_menu("stats"))
                    except (OSError, ValueError, orderflow.sqlite3.Error) as exc:
                        send("Журнал пока недоступен. Проверь лог программы.")
                elif cmd=="/calc":
                    try:
                        send(calc_message(parts))
                    except ValueError as exc:
                        send("Ошибка расчёта: "+str(exc))
                elif cmd in ("/scan","/detail"):
                    try:
                        pairs=selected_pairs(parts)
                    except ValueError as exc:
                        send(str(exc))
                    else:
                        scan(True,pairs,detailed=(cmd=="/detail"))
                elif cmd=="/start":
                    send("ALMAR | 5 основных команд:\n/scan — короткий анализ\n/forecast — прогноз и обучение ИИ\n/analysis — аналитика рынка\n/stats — статистика\n/calc — калькулятор сделки\n\nПодробные отчёты доступны кнопками. Старые команды работают вручную. Бот не открывает сделки.", {"remove_keyboard":True})
        except RuntimeError as exc:
            print(str(exc),flush=True)
            time.sleep(10)

if __name__=="__main__":
    main()
