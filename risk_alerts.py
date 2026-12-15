"""Independent mark-price movement alarms and feed watchdog, no orders."""
import collections
import math
import threading
import time
from datetime import datetime, timezone, timedelta

SYMBOLS=("BTCUSDT","TRUMPUSDT")
# (seconds, percentage change from a sampled price within window)
RULES=((60,1.),(300,2.),(900,3.))
STALE=20
MAX_GAP=5
REPEAT=120
LOCK=threading.Lock()

class Monitor:
    def __init__(self,started):
        self.started=started
        self.rows={s:collections.deque(maxlen=1100) for s in SYMBOLS}
        self.seen={}
        self.lost=set()
        self.last={}
        self.pending={}
        self.failures=0

    def tick(self,s,ts,p,now):
        if s not in self.rows or not math.isfinite(p) or p<=0:return
        rows=self.rows[s]
        if rows and ts<=rows[-1][0]:return
        if rows and (ts-rows[-1][0]>MAX_GAP*1000 or now-self.seen.get(s,now)>MAX_GAP):
            rows.clear()
        self.seen[s]=now
        rows.append((ts,p))
        while rows and ts-rows[0][0]>RULES[-1][0]*1000:
            rows.popleft()
        for direction in (1,-1):
            best=None
            for rank,(seconds,threshold) in enumerate(RULES,1):
                candidates=[(t,q) for t,q in rows if 0<ts-t<=seconds*1000]
                if not candidates:continue
                base_t,base=(min(candidates,key=lambda r:r[1]) if direction==1 else max(candidates,key=lambda r:r[1]))
                move=100*(p/base-1)
                if direction*move>=threshold:
                    best=(rank,seconds,move,base_t,base)
            if best is None:continue
            rank,seconds,move,base_t,base=best
            previous=self.last.get((s,direction))
            # Escalation can bypass the repeat delay; no duplicate at same rank.
            if previous and now-previous[0]<REPEAT and rank<=previous[1]:continue
            self.last[(s,direction)]=(now,rank)
            stamp=datetime.fromtimestamp(ts/1000,timezone(timedelta(hours=5))).strftime("%d.%m %H:%M:%S")
            text=(f"🚨 РЕЗКОЕ {'ПОВЫШЕНИЕ' if direction==1 else 'ПАДЕНИЕ'} ЦЕНЫ | {s}\n"
                  f"Mark price: {base:.8g} → {p:.8g} USDT ({move:+.2f}%)\n"
                  f"За {(ts-base_t)/1000:.0f} сек. | {stamp} UTC+5\n"
                  f"Порог {RULES[rank-1][1]:g}% за {seconds//60} мин.\n"
                  f"{'Риск для SHORT' if direction==1 else 'Риск для LONG'}. Движение уже началось; не прогноз и не сигнал входа.")
            self.pending[(s,direction)]=(now,text)

    def watchdog(self,now):
        for s in SYMBOLS:
            if now-self.seen.get(s,self.started)>=STALE:
                if s not in self.lost:
                    self.lost.add(s)
                    self.rows[s].clear()
                    self.pending[(s,"feed")]=(now,f"⚠️ {s}: нет свежей mark price Binance ≥{STALE} сек. Предупреждения о движении могут не работать.")
                    self.pending.pop((s,1),None);self.pending.pop((s,-1),None)
            elif s in self.lost:
                self.lost.remove(s)
                # If an outage was not delivered yet, the recovery text still
                # records it. Never imply continuous monitoring across gaps.
                self.pending[(s,"feed")]=(now,f"✅ {s}: поток Binance восстановлен после перерыва. История движения набирается заново.")

    def take(self,now):
        result=[]
        for key,(created,msg) in self.pending.items():
            if key[1]=="feed" or 0<=now-created<=60:
                result.append(msg)
        self.pending.clear()
        return result

    def status(self,now):
        lines=["Контроль резких движений | Mark price Binance"]
        for s in SYMBOLS:
            age=now-self.seen[s] if s in self.seen else None
            rows=self.rows[s]
            span=(rows[-1][0]-rows[0][0])//1000 if rows else 0
            if age is None or age>=STALE:
                lines.append(s+": нет свежих данных.")
            else:
                lines.append(f"{s}: поток активен, возраст {age:.1f} сек.; непрерывная история {span} сек.; цена {rows[-1][1]:.8g}." if rows else f"{s}: поток восстанавливается.")
        lines.append(f"Ошибки отправки предупреждений: {self.failures} с запуска.")
        lines.append("Пороги: 1%/1м, 2%/5м, 3%/15м от наблюдаемого экстремума. После перерыва отсчёт заново. Доставка зависит от связи и Telegram.")
        return "\n".join(lines)

MONITOR=Monitor(time.monotonic())

def observe(d,wall_ms=None,now=None):
    try:
        if d.get("e")!="markPriceUpdate":return
        wall_ms=int(time.time()*1000) if wall_ms is None else wall_ms
        now=time.monotonic() if now is None else now
        ts=int(d["E"]);p=float(d["p"])
        if not -2000<=wall_ms-ts<=5000:return
        with LOCK:MONITOR.tick(d["s"],ts,p,now)
    except (ValueError,KeyError,TypeError,OverflowError):return

def reset():
    with LOCK:
        for rows in MONITOR.rows.values():rows.clear()

def worker(send):
    while True:
        with LOCK:
            now=time.monotonic()
            MONITOR.watchdog(now)
            notices=MONITOR.take(now)
        for msg in notices:
            try:send(msg)
            except Exception as exc:
                with LOCK:MONITOR.failures+=1
                print("Risk warning delivery failed: "+type(exc).__name__,flush=True)
        time.sleep(1)

def start(send):
    global MONITOR
    with LOCK:MONITOR=Monitor(time.monotonic())
    threading.Thread(target=worker,args=(send,),daemon=True,name="risk-alerts").start()

def report():
    with LOCK:return MONITOR.status(time.monotonic())

def self_test():
    m=Monitor(0)
    s="TRUMPUSDT"
    m.tick(s,0,100,0)
    m.tick(s,1000,101.1,1)
    notes=m.take(1)
    assert len(notes)==1 and "Риск для SHORT" in notes[0]
    m.tick(s,2000,101.2,2)
    assert not m.take(2)
    m.tick(s,3000,103.1,3)
    assert "3% за 15 мин" in m.take(3)[0]
    m.tick(s,4000,99,4)
    assert "Риск для LONG" in m.take(4)[0]
    m.watchdog(25)
    assert len(m.take(25))==2
    m.watchdog(26)
    assert not m.take(26)
    m.tick(s,27000,110,27)
    m.watchdog(27)
    assert "восстановлен" in m.take(27)[0]
    assert len(m.rows[s])==1
    assert "поток активен" in m.status(27)
    # A gap must not fabricate a continuous price change.
    n=Monitor(0);n.tick(s,0,100,0);n.tick(s,10000,120,10)
    assert not n.take(10)
