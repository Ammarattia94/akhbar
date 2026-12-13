"""Compare equally aged observations, retaining schedule constraints and exploration."""
from datetime import datetime,timezone,timedelta
import json
from pathlib import Path
from statistics import median
import hashlib

def instant(s):
    return datetime.fromisoformat(s.replace("Z","+00:00"))

def remember(previous,posts,now):
    recent={}
    for mid,row in previous.items():
        if row.get("at") and now-instant(row["at"])<timedelta(days=90):
            recent[mid]=row
    for mid,row in posts.items():
        if not row.get("at") or not row.get("read") or not row.get("kind"): continue
        age=(instant(row["read"])-instant(row["at"])).total_seconds()/3600
        if not 24<=age<36 or mid in recent: continue
        if not all(isinstance(row.get(k),int) and row[k]>=0 for k in ("likes","comments")): continue
        recent[mid]={k:row[k] for k in ("at","kind","comments","likes")}
    return recent

def winner(rows,choices,key):
    # Keep one in five decisions exploratory. Re-evaluate from scratch every run.
    if int(hashlib.sha256(key.encode()).hexdigest()[:8],16)%5==0: return
    scores=[]
    for choice in sorted(set(choices)):
        group=sorted((x for x in rows.values() if x["kind"]==choice),key=lambda r:r["at"],reverse=True)[:12]
        if len(group)<5: continue
        values=[x["likes"]+x["comments"] for x in group]
        scores.append((median(values),median(values[:3]),choice))
    if len(scores)<2: return
    top,other=sorted(scores,reverse=True)[:2]
    if top[0]>=max(other[0]*1.2,other[0]+1) and top[1]>=other[1] and top[1]>=top[0]*0.7:
        return top[2]

def learned():
    try:
        return json.loads((Path(__file__).resolve().parents[1]/"state/stats.json").read_text(encoding="utf8")).get("strategy24",{})
    except (ValueError,OSError): return {}

def prioritize(items,labels,seed):
    # Move one proven option one slot earlier within the eligible subset.
    win=winner(learned(),labels,seed)
    if not win: return items
    i=labels.index(win)
    if i==0: return items
    reordered=list(items)
    reordered[i-1],reordered[i]=reordered[i],reordered[i-1]
    print("Strategy: moved a stronger comparable format one place earlier")
    return reordered

def rotate(games,slot,day):
    # Freeze eligibility to yesterday so the day's mapping stays stable.
    if not slot or not games: return games
    rows={k:r for k,r in learned().items() if instant(r["at"]).date()<day-timedelta(days=2)}
    times=sorted(t for t in games if games[t]!="who")
    if len(times)<2: return games
    win=winner(rows,[games[t] for t in times],str(day))
    if not win: return games
    # Among game slots with enough history use the best-performing hour.
    from zoneinfo import ZoneInfo
    by_hour={k:{**v,"kind":instant(v["at"]).astimezone(ZoneInfo("Africa/Cairo")).strftime("%H:00")} for k,v in rows.items()}
    best=winner(by_hour,times,str(day))
    if not best or games[best]==win: return games
    old=next(t for t in times if games[t]==win)
    result=dict(games)
    result[best],result[old]=result[old],result[best]
    print("Strategy: swapped two game formats within the configured slots")
    return result
