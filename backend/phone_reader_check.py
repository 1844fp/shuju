from . import phone_reader as r
from .phone_d4 import sha, check, json
from .phone_bulk import db

def denied(error,*args):
    try: r.view(*args)
    except error: return
    raise AssertionError(args)

def main():
    stores=[r.phone_data.STORE,r.phone_single.bind(1).STORE]
    before=[sha(p.read_bytes()) for p in stores]
    raw=r.export_bulk()
    check(sha(raw)==r.phone_bulk.H)
    with db(raw) as c:
        check(c.execute("pragma integrity_check").fetchone()==("ok",))
        check(c.execute("select count(*),count(distinct application_id) from applications").fetchone()==(10000,10000))
        s,a=c.execute("select shop_id,application_id from applications limit 1").fetchone()
    results=[]
    for batch,n,shop,app,qty in [('demo',1,'S1','B',50),('bulk',1,s,a,None),('d4',1,'S1','B',50),('d4',2,'S1','B',49)]:
        listing=r.view(shop,None,batch,n)
        check(listing==r.view(shop,app,batch,n))
        with db(listing) as c:
            for t in ['shops','applications','goods']:
                check(c.execute('select distinct shop_id from '+t).fetchall()==[(shop,)])
            check(c.execute('select count(*) from applications where application_id=?',(app,)).fetchone()==(1,))
            if qty: check(c.execute("select inventory from product_snapshots where snapshot_id='P2'").fetchone()==(qty,))
        for sc,aid in [('S2' if shop=='S1' else 'S1',app),(shop,''),(shop,' '),('',None),(' ',None),(None,None),('missing',None),(shop,'missing'),('',app)]:
            denied(PermissionError,sc,aid,batch,n)
        h=r.phone_single.bind(n) if batch=='d4' else r.phone_data
        with h._platform() as e:
            run=e.get(r.phone_bulk.B if batch=='bulk' else h.BATCH)
        results.append(dict(batch=run['id'],period=run['period'],revision=n,source=run['digest']))
    for b,n in [('demo',2),('bulk',2),('d4',True),('d4','1'),('d4',3),('unknown',1)]:
        denied(ValueError,'S1','B',b,n)
    check(before==[sha(p.read_bytes()) for p in stores])
    report=dict(version='reader-v2',simulated=True,passed=results,list_matches=4,denied=42,export_count=10000,export_sha256=sha(raw),unchanged=before)
    (stores[0].parents[1]/'reader-v2/report.json').write_text(json.dumps(report,indent=2))
    print('PASS')

if __name__=='__main__': main()
