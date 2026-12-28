"""Local, content-bound review of cross-split evaluation pairs."""
from hashlib import sha256
import json


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS ai_pair_review(
        fingerprint TEXT PRIMARY KEY, pair_json TEXT NOT NULL, origin TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','same','different')),
        reviewer TEXT, reason TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        resolved_at TEXT)""")


def identity(a,b):
    payload = json.dumps(sorted((a,b),key=lambda r:r["id"]),ensure_ascii=False,sort_keys=True,separators=(",",":"))
    return sha256(payload.encode()).hexdigest(),payload


def enqueue(db,a,b,origin):
    key,payload=identity(a,b)
    db.execute("INSERT OR IGNORE INTO ai_pair_review(fingerprint,pair_json,origin) VALUES(?,?,?)",
               (key,payload,origin))
    return key


def resolve(db,key,status,reviewer,reason):
    if status not in {"same","different"} or not reviewer.strip() or not reason.strip():
        raise ValueError("decision, reviewer and reason required")
    with db:
        setup(db)
        result=db.execute("""UPDATE ai_pair_review SET status=?,reviewer=?,reason=?,resolved_at=CURRENT_TIMESTAMP
                            WHERE fingerprint=? AND status='pending'""",(status,reviewer.strip(),reason.strip(),key))
        if not result.rowcount:
            row=db.execute("SELECT status,reviewer,reason FROM ai_pair_review WHERE fingerprint=?",(key,)).fetchone()
            if row != (status,reviewer.strip(),reason.strip()):
                raise ValueError("unknown review or conflicting decision")


def gate(db,records,normalized,matches):
    setup(db)
    states={}
    tracked=set()
    for key,pair,status in db.execute("SELECT fingerprint,pair_json,status FROM ai_pair_review"):
        states[key]=status
        tracked.add(tuple(r["id"] for r in json.loads(pair)))
    blocked=[]
    groups={}
    for row in sorted(records,key=lambda r:r["id"]):
        text=normalized(row["prompt"])
        for split,others in groups.items():
            if split==row["split"]:
                continue
            for other,othertext in others:
                if text==othertext:
                    raise ValueError("identical normalized prompt in multiple splits")
                ids=tuple(sorted((row["id"],other["id"])))
                if ids not in tracked and not matches(text,othertext):
                    continue
                key,_=identity(row,other)
                status=states.get(key)
                if status=="different":
                    continue
                if not status:
                    enqueue(db,row,other,"revision" if ids in tracked else "matcher")
                blocked.append(key)
        groups.setdefault(row["split"],[]).append((row,text))
    return blocked
