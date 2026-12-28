"""Standalone D4 synthetic acceptance. Each execution creates fresh isolated stores."""
import hashlib, json, sqlite3, tempfile, importlib.util
from pathlib import Path
from contextlib import closing
from sqlalchemy import select
from . import phone_data as host

def sha(data):
    return hashlib.sha256(data).hexdigest()

def check(ok):
    if not ok:
        raise RuntimeError("D4 verification failed")

def snapshot(h):
    with closing(sqlite3.connect(":memory:")) as c:
        c.deserialize(h.view("S1","B"))
        c.row_factory=sqlite3.Row
        return dict(c.execute("select p.* from product_snapshots p join applications a using(snapshot_id) where a.application_id='B' and p.snapshot_id='P2'").fetchone())

def main():
    out=Path(tempfile.mkdtemp(dir=host.HERE.parent/"work/d4"))
    def sandbox(n):
        spec=importlib.util.spec_from_file_location("isolated",host.__file__)
        h=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(h)
        h.BATCH="phone-synthetic-d4-r"+str(n)
        h.STORE=out/(h.BATCH+".sqlite3")
        return h
    default=sha(host.STORE.read_bytes())
    with host._platform() as e:
        r=e.get(host.BATCH)
        with e.db().connect() as c:
            raw=c.execute(select(e.FILES.c.content).where(e.FILES.c.id==r["digest"])).scalar_one()
    check(sha(raw)==r["digest"])
    original=out/"original.sqlite3"
    original.write_bytes(raw)
    a,b=sandbox(1),sandbox(2)
    first=a.register_demo(original)
    repeat=a.register_demo(original)
    check((first["inserted"],repeat["inserted"],repeat["duplicates"])==(30,0,30))
    old=snapshot(a)
    check(old==snapshot(host) and old["inventory"]==50)
    frozen=sha(a.STORE.read_bytes())
    with closing(sqlite3.connect(":memory:")) as c:
        c.deserialize(raw)
        check(c.execute("update product_snapshots set inventory=49 where snapshot_id='P2'").rowcount==1)
        c.commit()
        revised=c.serialize()
    candidate=out/"revision2.sqlite3"
    candidate.write_bytes(revised)
    try:
        a.register_demo(candidate)
    except ValueError as err:
        check(str(err)=="immutable batch conflict")
        q=out/"quarantine"
        q.mkdir()
        rejected=q/(sha(revised)+".sqlite3")
        rejected.write_bytes(revised)
        check(rejected.read_bytes()==revised)
    else:
        raise RuntimeError("conflict accepted")
    check(b.register_demo(candidate)["inserted"]==30)
    check(snapshot(b)==dict(old,inventory=49) and snapshot(a)==old)
    for shop in r["views"]:
        check(a.view(shop)==host.view(shop))
        if shop!="S1":
            check(b.view(shop)==a.view(shop))
    check(sha(a.STORE.read_bytes())==frozen and sha(host.STORE.read_bytes())==default)
    report=dict(simulated=True,version="D4-v1",period=r["period"],source=host.BATCH,source_sha256=sha(raw),
        first=first,repeat=repeat,conflict="immutable batch conflict",quarantine=str(rejected.relative_to(out)),
        shop="S1",application="B",snapshot_id="P2",original_snapshot=old,
        revisions=[dict(revision=1,batch=a.BATCH,inventory=50),dict(revision=2,batch=b.BATCH,parent=a.BATCH,inventory=49,sha256=sha(revised))],
        revision_scope="manifest only; separate ODS per batch",original_readable=True,r1_unchanged_sha256=frozen,default_unchanged_sha256=default)
    (out/"report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf8")
    print(out.name,first,repeat,r["digest"])

if __name__=="__main__":
    main()
