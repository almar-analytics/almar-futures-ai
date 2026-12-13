"""On-demand public crypto headlines and BTC sentiment; no trading inputs."""
import json
import re
import time
import urllib.request
import urllib.parse
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone, timedelta

FEEDS=(("CoinDesk","https://www.coindesk.com/arc/outboundfeeds/rss/","coindesk.com"),
       ("Cointelegraph","https://cointelegraph.com/rss","cointelegraph.com"))
INDEX="https://api.alternative.me/fng/?limit=2"
TZ=timezone(timedelta(hours=5))
MAX_BYTES=1000000

def fetch(url):
    req=urllib.request.Request(url,headers={"User-Agent":"ALMAR-News/1.0","Accept":"application/rss+xml, application/xml, application/json, text/xml"})
    with urllib.request.urlopen(req,timeout=6) as response:
        data=response.read(MAX_BYTES+1)
    if len(data)>MAX_BYTES:
        raise ValueError("Response too large")
    return data

def matches(title,pair):
    if pair is None: return True
    if pair=="BTCUSDT":
        return bool(re.search(r"\b(bitcoin|btc)\b",title,re.I))
    if pair=="TRUMPUSDT":
        return bool(re.search(r"\$trump\b|\btrumpusdt\b|\bofficial trump\b|\btrump(?:'s|’s)?\s+(?:meme\s*coin|memecoin|token|coin)\b",title,re.I))
    return False

def parse_rss(raw,source,domain,now,pair=None):
    if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
        raise ValueError("DTD not accepted")
    root=ET.fromstring(raw)
    channel=root.find("channel")
    if channel is None:
        raise ValueError("Invalid RSS channel")
    rows=[]
    for item in channel.findall("item")[:100]:
        title=" ".join((item.findtext("title") or "").split())
        url=(item.findtext("link") or "").strip()
        try:
            dt=parsedate_to_datetime(item.findtext("pubDate") or "")
            if dt.tzinfo is None: continue
            stamp=dt.timestamp()
            link=urllib.parse.urlsplit(url)
            host=link.hostname or ""
            if link.scheme!="https" or not (host==domain or host.endswith("."+domain)):
                continue
            if not title or len(url)>400 or not 0<=now-stamp<=48*3600 or not matches(title,pair):
                continue
            rows.append((stamp,source,title[:220],url))
        except (ValueError,TypeError,OverflowError):
            continue
    return rows

def news_report(pair=None,load=fetch,now=None):
    now=time.time() if now is None else now
    rows=[];failed=[]
    for source,url,domain in FEEDS:
        try:
            rows.extend(parse_rss(load(url),source,domain,now,pair))
        except (OSError,ValueError,ET.ParseError,TypeError):
            failed.append(source)
    lines=["📰 ALMAR NEWS | "+(pair or "Крипторынок"),"Публикации за последние 48 часов (UTC+5)."]
    seen=set()
    for stamp,source,title,url in sorted(rows,reverse=True):
        key=" ".join(re.findall(r"\w+",title.lower()))
        if key in seen: continue
        seen.add(key)
        if len(seen)>4: break
        dt=datetime.fromtimestamp(stamp,TZ).strftime("%d.%m %H:%M")
        lines.append(f"\n{dt} | {source}\n{title}\n{url}")
    if not seen:
        lines.append("\nСвежих подходящих заголовков не найдено.")
    if failed:
        lines.append("\nНедоступны: "+", ".join(failed)+".")
    lines.append("\nЗаголовки на языке источника. Фильтр по названию монеты, без проверки содержания статьи. Это не прогноз и не сигнал сделки.")
    return "\n".join(lines)

LABELS={"Extreme Fear":"крайний страх","Fear":"страх","Neutral":"нейтрально","Greed":"жадность","Extreme Greed":"крайняя жадность"}

def sentiment_report(load=fetch,now=None):
    now=time.time() if now is None else now
    raw=json.loads(load(INDEX))
    if raw.get("metadata",{}).get("error"):
        raise ValueError("Index error")
    rows=[]
    for d in raw["data"][:2]:
        value,stamp=int(d["value"]),int(d["timestamp"])
        if not 0<=value<=100 or not 0<=now-stamp<=72*3600:
            continue
        rows.append((stamp,value,LABELS.get(d["value_classification"],"категория не определена")))
    rows=sorted(set(rows),reverse=True)
    if not rows: raise ValueError("No recent index")
    stamp,value,label=rows[0]
    dt=datetime.fromtimestamp(stamp,TZ).strftime("%d.%m.%Y %H:%M")
    lines=["🌡 Индекс страха и жадности BTC",f"{value}/100 — {label}",f"Дата индекса: {dt} UTC+5."]
    if now-stamp>48*3600: lines.append("Внимание: данные старше 48 часов.")
    if len(rows)>1 and 0<stamp-rows[1][0]<=48*3600:
        lines.append(f"Предыдущее значение: {rows[1][1]}/100 ({value-rows[1][1]:+d} п.).")
    lines.extend(["Источник: Alternative.me — https://alternative.me/crypto/fear-and-greed-index/",
                  "Дневной индекс настроений Bitcoin, не отдельная оценка TRUMP. Не прогноз направления и не сигнал сделки."])
    return "\n".join(lines)

def self_test():
    from email.utils import format_datetime
    now=1800000000
    date=format_datetime(datetime.fromtimestamp(now-100,timezone.utc))
    raw=f"<rss><channel><item><title>Bitcoin news</title><link>https://coindesk.com/news/test</link><pubDate>{date}</pubDate></item></channel></rss>".encode()
    assert len(parse_rss(raw,"CoinDesk","coindesk.com",now,"BTCUSDT"))==1
    assert not parse_rss(raw,"CoinDesk","coindesk.com",now,"TRUMPUSDT")
    assert not parse_rss(raw,"CoinDesk","coindesk.com",now+49*3600)
    assert not parse_rss(raw.replace(b"coindesk.com/",b"coindesk.com.evil/"),"CoinDesk","coindesk.com",now)
    assert matches("Official TRUMP token rises","TRUMPUSDT")
    assert not matches("Trump speaks about tariffs","TRUMPUSDT")
    index=json.dumps({"data":[{"value":"23","timestamp":str(now-1),"value_classification":"Extreme Fear"}]})
    assert "23/100" in sentiment_report(lambda _:index,now)
