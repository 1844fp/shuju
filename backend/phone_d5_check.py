import json
from .phone_d5 import service
from .phone_d4 import sha, check
from .phone_bulk import db
from . import phone_reader, phone_data

def main():
    root=service.STORE.parent
    default=sha(phone_data.STORE.read_bytes())
    raw=(root/"t4.sqlite3").read_bytes()
    check(sha(raw)=="471d79bdfa29acc606791bd7bf0fd5cf0432775c3a94147f56857db27c4e41c6")
    first=service._register_synthetic(raw,32)
    frozen=sha(service.STORE.read_bytes())
    repeat=service._register_synthetic(raw,32)
    check(repeat["duplicates"]==32 and repeat["inserted"]==0)
    rows={}
    query="""select a.application_id,a.shop_id,a.activity_id,a.rule_set_id,a.rule_version,
        a.snapshot_id,p.captured_at,a.submitted_at,t.starts_at,t.ends_at,a.review_status,a.review_id,a.review_reason
        from applications a join product_snapshots p using(snapshot_id) join activities t using(activity_id)
        where application_id=?"""
    with db(raw) as src:
        for app in ("T4-16","T4-17","D16"):
            with db(phone_reader.view("S6",app,"d5",1)) as c:
                cur=c.execute(query,(app,))
                row=cur.fetchone()
                check(row==src.execute(query,(app,)).fetchone() and row[6]<=row[7])
                check(row[10:12]==(("approved","REV00016") if app=="D16" else ("pending",None)))
                check(row[2:5]==(("T2","R","v2") if app=="D16" else ("T4","R4","v1")))
                rows[app]=dict(zip([x[0] for x in cur.description],row))
                check(c.execute("select distinct shop_id from applications").fetchall()==[("S6",)])
            try: phone_reader.view("S1",app,"d5",1)
            except PermissionError: pass
            else: raise AssertionError()
    check(phone_reader.view("S6",None,"d5",1)==phone_reader.view("S6","D16","d5",1))
    check(sha(phone_data.STORE.read_bytes())==default and sha(service.STORE.read_bytes())==frozen)
    with service._platform() as e: period=e.get(service.BATCH)["period"]
    report=dict(batch=service.BATCH,alias="d5",revision=1,simulated=True,source="app.db.t4.build",sha256=sha(raw),period=period,first=first,repeat=repeat,cases=rows,cross_shop_denied=3,list_verified=True,stable_ods=frozen,default_hash=default)
    with (root/"report.jsonl").open("a",encoding="utf8") as f: print(json.dumps(report,ensure_ascii=False),file=f)
    print(first,repeat,rows)

if __name__=="__main__":
    main()
