"""Local trusted service only. Run python -B -m backend.phone_bulk."""
from . import phone_data as host
from collections import Counter
from contextlib import closing
import hashlib, json, sqlite3
from sqlalchemy import select

B = "phone-synthetic-bulk-618-r1"
H = "d0a9cfed466d443d8cae1ecbe4a6a8d88b1f8a37931b78d1f81cd4ed20444f6e"
root = host.STORE.parent

def check(ok):
    if not ok:
        raise ValueError("batch verification failed")

def db(raw):
    c = sqlite3.connect(":memory:")
    c.deserialize(raw)
    c.execute("pragma query_only=on")
    return closing(c)

def stored(e):
    check(e.get(B)["digest"] == H)
    with e.db().connect() as c:
        check(c.execute(select(e.BATCH_LINKS.c.run_id).where(e.BATCH_LINKS.c.batch_id==B)).scalar_one()==B)
        raw=c.execute(select(e.FILES.c.content).where(e.FILES.c.id==H)).scalar_one()
    check(e.sha(raw)==H)
    return raw

def view(shop, application):
    with host._platform() as e, db(stored(e)) as c:
        if not c.execute("select 1 from applications where shop_id=? and application_id=?", (shop,application)).fetchone():
            raise PermissionError()
        return host._tenant(c,shop)

def default(e):
    run=e.get(host.BATCH)
    check(len(run["owners"])==30)
    return run, [hashlib.sha256(host.view(s)).hexdigest() for s in sorted(run["views"])]

def main():
    raw=(root/"bulk/phone.sqlite3").read_bytes()
    check(hashlib.sha256(raw).hexdigest()==H)
    with host._platform(True) as e, db(raw) as c:
        before=default(e)
        check(c.execute("pragma integrity_check").fetchone()==("ok",) and not c.execute("pragma foreign_key_check").fetchone())
        pairs=list(c.execute("select application_id,shop_id from applications order by application_id"))
        check(len(pairs)==len(dict(pairs))==10000)
        run=dict(id=B,digest=H,simulated=True,source="pdd app.db.bulk seed 618 regenerated locally",version="1",period=c.execute("select min(submitted_at),max(submitted_at) from applications").fetchone())
        results=[]
        for _ in range(2):
            with e.db().begin() as conn:
                if conn.execute(select(e.RUNS.c.id).where(e.RUNS.c.id==B)).scalar():
                    check(stored(e)==raw)
                    results.append(0)
                else:
                    conn.execute(e.FILES.insert().values(id=H,digest=H,content=raw,metadata=e.dump(dict(batch=B,role="original",simulated=True))))
                    conn.execute(e.RUNS.insert().values(id=B,payload=e.dump(run)))
                    conn.execute(e.BATCH_LINKS.insert().values(batch_id=B,run_id=B))
                    results.append(10000)
        check(stored(e)==raw and results[-1]==0)
        missing={}
        for t in ("applications","product_snapshots","shops","goods","skus","activities","activity_rules","rule_chunks","tool_faults"):
            q=c.execute("select * from "+t)
            missing[t]=dict(Counter(k[0] for row in q for k,v in zip(q.description,row) if v is None or isinstance(v,str) and not v.strip()))
        shops=dict((s,a) for a,s in pairs)
        sample=list(shops)[:10]
        for i,s in enumerate(sample):
            with db(view(s,shops[s])) as tenant:
                check(set(tenant.execute("select application_id,shop_id from applications"))=={p for p in pairs if p[1]==s})
            try:
                view(s,shops[sample[i-1]])
            except PermissionError:
                continue
            raise RuntimeError("scope failure")
        check(default(e)==before)
        report=dict(**run,inserted=results,repeat_duplicates=10000,unique_applications=len(pairs),participating_shops=len(shops),ods_byte_match=True,own_allowed_cross_denied=len(sample),default_30_unchanged=True,null_or_blank_nonzero=missing)
        print(json.dumps(report,indent=2))
        with (root/"bulk-audit.jsonl").open("a",encoding="utf8") as f:
            print(json.dumps(report),file=f)

if __name__=="__main__":
    main()
