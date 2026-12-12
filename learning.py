"""ALMAR AI 8: fixed, regularized logistic research model, no trading actions."""
import json
import math
import sqlite3
import time
from contextlib import closing
import orderflow
import forecast_review as review

HORIZONS=(60,240)
MIN_TRAIN=60
MIN_CLASS=15
MIN_EVAL=50
MODEL="logistic-v1"
NAMES=("перевес баллов","CVD 1ч","CVD 4ч","отклонение VWAP","стакан","крупные сделки","funding","open interest")

def scaled(value,scale,offset=0):
    if not isinstance(value,(int,float)) or not math.isfinite(value):
        return 0.,0.
    return max(-1.,min(1.,(value-offset)/scale)),1.

def features(l,s,raw):
    d=json.loads(raw) if isinstance(raw,str) else raw
    if not isinstance(d,dict):
        raise ValueError("Invalid metrics")
    x=[max(-1.,min(1.,(l-s)/6))]
    for name,scale,offset in (
        ("cvd1_pct",50,0),("cvd4_pct",50,0),("vwap_gap",2,0),
        ("book_pct",50,50),("large_buy_pct",50,50),("funding",.05,0),("oi",5,0)):
        x.extend(scaled(d.get(name),scale,offset))
    return x

def sigmoid(z):
    return 1/(1+math.exp(-max(-35,min(35,z))))

def predict(w,x):
    return sigmoid(w[0]+sum(a*b for a,b in zip(w[1:],x)))

def fit(samples):
    # Fixed optimizer and L2 penalty; no parameter search.
    n=len(samples)
    w=[0.]*(len(samples[0][0])+1)
    for _ in range(100):
        grad=[0.]*len(w)
        for x,y in samples:
            e=predict(w,x)-y
            grad[0]+=e
            for i,v in enumerate(x,1):
                grad[i]+=e*v
        for i in range(len(w)):
            w[i]-=.35*(grad[i]/n+(.08*w[i] if i else 0))
    return w

def init(db):
    review.init(db)
    db.execute("""CREATE TABLE IF NOT EXISTS model_predictions_v1 (
        symbol TEXT, bucket INTEGER, horizon INTEGER, model TEXT,
        created_ms INTEGER, entry_ms INTEGER, probability REAL,
        train_n INTEGER, baseline INTEGER, PRIMARY KEY(symbol,bucket,horizon,model))""")

def training(db,symbol,h,observed):
    rows=db.execute("""SELECT o.long_score,o.short_score,o.metrics,r.move_pct,r.entry_ms,r.exit_ms
        FROM outcomes_v1 r JOIN observations o ON o.symbol=r.symbol AND o.bucket=r.bucket
        WHERE r.symbol=? AND r.horizon=? AND r.exit_ms<=?
        AND r.entry_ms>=? ORDER BY r.entry_ms""",
        (symbol,h,observed,observed-90*86400000)).fetchall()
    result=[]; free=-1
    for l,s,raw,m,entry,exit in rows:
        if entry<free or not math.isfinite(m) or m==0:
            continue
        result.append((features(l,s,raw),int(m>0)))
        free=exit
    return result

def eligible(samples):
    return len(samples)>=MIN_TRAIN and min(sum(y for _,y in samples),sum(1-y for _,y in samples))>=MIN_CLASS

def record(symbol,now=None):
    if not orderflow.DB.exists():
        return
    # Only observations recorded in the current minute can yield a prospective
    # prediction. Never create historical predictions after their entry time.
    clock=lambda:int(time.time()*1000) if now is None else int(now)
    with closing(sqlite3.connect(orderflow.DB,timeout=5)) as db:
        init(db); db.commit()
        row=db.execute("""SELECT bucket,observed_ms,long_score,short_score,metrics
            FROM observations WHERE symbol=? ORDER BY observed_ms DESC LIMIT 1""",(symbol,)).fetchone()
        if row is None: return
        bucket,obs,l,s,raw=row
        entry=review.entry_time(obs)
        if not obs<=clock()<entry: return
        x=features(l,s,raw)
        baseline=1 if l>s else -1 if l<s else 0
        for h in HORIZONS:
            last=db.execute("""SELECT MAX(entry_ms) FROM model_predictions_v1
                WHERE symbol=? AND horizon=? AND model=?""",(symbol,h,MODEL)).fetchone()[0]
            if last is not None and entry<last+h*review.MIN:
                continue
            samples=training(db,symbol,h,obs)
            if not eligible(samples): continue
            p=predict(fit(samples),x)
            created=clock()
            if not obs<=created<entry: continue
            with db:
                db.execute("INSERT OR IGNORE INTO model_predictions_v1 VALUES (?,?,?,?,?,?,?,?,?)",
                    (symbol,bucket,h,MODEL,created,entry,p,len(samples),baseline))

def quality(rows):
    # Same non-flat observations for probability and directional baselines.
    valid=[(p,b,m) for p,b,m in rows if m!=0 and math.isfinite(m)]
    n=len(valid)
    if not n: return "нет завершённых прогнозов с изменением цены"
    accuracy=sum((p>=.5)==(m>0) for p,b,m in valid)/n
    brier=sum((p-int(m>0))**2 for p,b,m in valid)/n
    up=sum(m>0 for p,b,m in valid)/n
    paired=[(p,b,m) for p,b,m in valid if b]
    msg=f"N={n}; точность {100*accuracy:.1f}%; Brier {brier:.3f} (0 лучше, 0.25 — постоянные 50%); всегда рост {100*up:.1f}%, всегда падение {100*(1-up):.1f}%."
    if paired:
        a=sum((p>=.5)==(m>0) for p,b,m in paired)/len(paired)
        c=sum((b>0)==(m>0) for p,b,m in paired)/len(paired)
        msg+=f" На одинаковых {len(paired)} наблюдениях: модель {100*a:.1f}%, баллы {100*c:.1f}%."
    if n<MIN_EVAL: msg+=" Мало новых данных."
    return msg

def report(symbols):
    if not orderflow.DB.exists(): return "ALMAR AI 8.0: пока нет наблюдений."
    now=int(time.time()*1000)
    lines=["🧠 ALMAR AI 8.0 | модель направления (исследование)"]
    with closing(sqlite3.connect(orderflow.DB,timeout=5)) as db:
        init(db);db.commit()
        for symbol in symbols:
            lines.append("\n"+symbol)
            for h in HORIZONS:
                samples=training(db,symbol,h,now)
                n=len(samples); ups=sum(y for _,y in samples)
                lines.append(f"{h} мин: обучение {n}/{MIN_TRAIN} неперекрывающихся исходов, рост {ups}, падение {n-ups}.")
                if not eligible(samples):
                    lines.append("  Накопление данных; модель не выдаёт прогноз.")
                else:
                    lines.append("  Обучение доступно; прогнозы записываются при новом сканировании.")
                rows=db.execute("""SELECT p.probability,p.baseline,r.move_pct FROM model_predictions_v1 p
                    JOIN outcomes_v1 r ON p.symbol=r.symbol AND p.bucket=r.bucket AND p.horizon=r.horizon
                    AND p.entry_ms=r.entry_ms
                    WHERE p.symbol=? AND p.horizon=? AND p.model=? AND p.created_ms<p.entry_ms
                    ORDER BY p.entry_ms""",(symbol,h,MODEL)).fetchall()
                count=db.execute("SELECT COUNT(*) FROM model_predictions_v1 WHERE symbol=? AND horizon=? AND model=?",(symbol,h,MODEL)).fetchone()[0]
                lines.append(f"  Записано прогнозов: {count}, оценено: {len(rows)}; без изменения: {sum(m==0 for _,_,m in rows)}.")
                lines.append("  "+quality(rows))
    lines.append("\nМодель учится только на исходах, известных до прогноза. Прогнозы не перекрываются внутри монеты и горизонта; точность не равна доходности. Комиссии, funding и исполнение не моделируются. Торговые правила не меняются.")
    return "\n".join(lines)

def self_test():
    x=features(6,0,{"cvd1_pct":50})
    assert x[0]==1 and x[1:3]==[1,1] and len(x)==15
    assert scaled(None,1)==(0.,0.)
    w=fit([([1.],1),([-1.],0)]*30)
    assert predict(w,[1.])>.5>predict(w,[-1.])
    assert not eligible([([1.],1)]*60)
    assert eligible([([1.],1),([-1.],0)]*30)
    assert "100.0%" in quality([(.8,1,1),(.2,-1,-1)])
    with closing(sqlite3.connect(":memory:")) as db:
        init(db)
        db.execute("""CREATE TABLE observations(symbol TEXT,bucket INTEGER,observed_ms INTEGER,candle_ms INTEGER,price REAL,long_score INTEGER,short_score INTEGER,side TEXT,metrics TEXT)""")
        for i in range(3):
            start=(i*30+1)*review.MIN
            db.execute("INSERT INTO observations VALUES (?,?,?,?,?,?,?,?,?)",("BTCUSDT",i,start-1,0,100,3,2,"WAIT","{}"))
            db.execute("INSERT INTO outcomes_v1 VALUES (?,?,?,?,?,?,?,?)",("BTCUSDT",i,60,start,start+60*review.MIN,100,101,1))
        assert len(training(db,"BTCUSDT",60,61*review.MIN))==1
        assert len(training(db,"BTCUSDT",60,121*review.MIN))==2
