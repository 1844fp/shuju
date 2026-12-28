"""D4-v2. Trusted local shop scope only. No HTTP or default database writes."""
from .phone_d4 import host, sha, check, closing, sqlite3, importlib, json, select
from sqlalchemy.exc import IntegrityError

ROOT=host.HERE.parent/'work'
OUT=ROOT/'d4single'
HASH={1:'171351678915ceca00a1898e3ae98e972869d818b06f53d46e7805f75983eb6a',
      2:'e3b1acdb550938db0bc672fa2a14fb9f1c68da21f2ed8f55a5d5fb246f596d71'}

def bind(n):
    if type(n)!=int or n not in HASH:
        raise LookupError()
    spec=importlib.util.spec_from_file_location('sandbox',host.__file__)
    h=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(h)
    h.STORE=OUT/'ods.sqlite3'
    h.BATCH=f'phone-synthetic-d4-single-r{n}'
    return h

class ParentRevisionPending(ValueError):
    """Retry the same revision after its parent has been registered."""


def register(n,raw):
    h=bind(n)
    with h._platform(True) as e, e.core.current_db().begin() as c, closing(sqlite3.connect(':memory:')) as src:
        sql=c.exec_driver_sql
        sql('BEGIN IMMEDIATE')
        e.META.create_all(c)
        sql('create table if not exists phone_revision(shop text not null, app text not null, rev integer not null, batch text not null, snapshot text not null, parent text, primary key(shop,app,rev))')
        for table,key in [(e.RUNS.name,'id=new.id'),(e.FILES.name,'id=new.id or digest=new.digest'),(e.BATCH_LINKS.name,'batch_id=new.batch_id'),('phone_revision','shop=new.shop and app=new.app and rev=new.rev')]:
            for op in ('update','delete','insert'):
                cond=f'when exists(select 1 from {table} where {key})' if op=='insert' else ''
                sql(f"create trigger if not exists guard_{table}_{op} before {op} on {table} {cond} begin select raise(abort,'immutable'); end")
        prior=c.execute(select(e.RUNS.c.payload).where(e.RUNS.c.id==h.BATCH)).scalar()
        if prior and json.loads(prior)['digest']!=sha(raw):
            raise ValueError('immutable batch conflict')
        check(sha(raw)==HASH[n])
        if prior:
            return 0
        src.deserialize(raw)
        rows=list(src.execute('select shop_id,application_id,snapshot_id from applications'))
        parent=bind(1).BATCH if n==2 else None
        if parent:
            if not c.execute(select(e.RUNS.c.id).where(e.RUNS.c.id==parent)).scalar():
                raise ParentRevisionPending(parent)
            check(set(map(tuple,sql('select shop,app,snapshot from phone_revision where batch=? and rev=1',(parent,))))==set(rows))
        def save(data,role):
            k=e.sha(data)
            old=c.execute(select(e.FILES.c.content).where(e.FILES.c.id==k)).scalar()
            if old is None:
                c.execute(e.FILES.insert().values(id=k,digest=k,content=data,metadata=e.dump(dict(role=role,simulated=True))))
            else:
                check(old==data)
            return k
        run=dict(id=h.BATCH,version='D4-v2',source=host.BATCH,simulated=True,parent=parent,revision=n,
            period=src.execute('select min(submitted_at),max(submitted_at) from applications').fetchone(),
            digest=save(raw,'original'),owners={a:s for s,a,p in rows},
            views={s:save(h._tenant(src,s),'tenant-view') for s in sorted({s for s,a,p in rows})})
        c.execute(e.RUNS.insert().values(id=h.BATCH,payload=e.dump(run)))
        c.execute(e.BATCH_LINKS.insert().values(batch_id=h.BATCH,run_id=h.BATCH))
        sql('insert into phone_revision values(?,?,?,?,?,?)',[(s,a,n,h.BATCH,p,parent) for s,a,p in rows])
        return len(rows)

def lookup(shop,app,revision):
    h=bind(revision)
    with h._platform() as e,e.db().connect() as c:
        row=c.exec_driver_sql('select batch,snapshot,parent from phone_revision where shop=? and app=? and rev=?',(shop,app,revision)).one_or_none()
        if row is None:
            raise PermissionError()
        check(row.batch==h.BATCH)
    with closing(sqlite3.connect(':memory:')) as db:
        db.deserialize(h.view(shop,app))
        db.row_factory=sqlite3.Row
        snap=db.execute('select p.* from product_snapshots p join applications a using(snapshot_id) where a.shop_id=? and a.application_id=? and p.snapshot_id=?',(shop,app,row.snapshot)).fetchone()
        return dict(batch=row.batch,parent=row.parent,revision=revision,shop=shop,application=app,snapshot=dict(snap))

def main():
    before=sha(host.STORE.read_bytes())
    src=ROOT/'d4/tmpxq7ox0vv'
    x,y=[(src/f).read_bytes() for f in ('original.sqlite3','revision2.sqlite3')]
    counts=[register(1,x),register(1,x),register(2,y),register(2,y)]
    check(counts[1::2]==[0,0])
    h=bind(1)
    frozen=sha(h.STORE.read_bytes())
    for n,data in [(1,y),(2,x)]:
        try: register(n,data)
        except ValueError as err: check(str(err)=='immutable batch conflict')
        else: raise AssertionError()
    with h._platform(True) as e,e.db().connect() as c:
        for t,k in [(e.RUNS.name,'id'),(e.FILES.name,'id'),(e.BATCH_LINKS.name,'batch_id'),('phone_revision','rev')]:
            for stmt in [f'update {t} set {k}={k}',f'delete from {t}',f'insert or replace into {t} select * from {t} limit 1']:
                try: c.exec_driver_sql(stmt)
                except IntegrityError as err: check('immutable' in str(err))
                else: raise AssertionError()
                finally: c.rollback()
        rows=c.exec_driver_sql('select shop,app,rev from phone_revision').all()
        check(len(rows)==60 and len(c.execute(select(e.RUNS)).all())==2)
        for n in HASH:
            batch=bind(n).BATCH
            check(c.execute(select(e.BATCH_LINKS.c.run_id).where(e.BATCH_LINKS.c.batch_id==batch)).scalar_one()==batch)
            check(sha(c.execute(select(e.FILES.c.content).where(e.FILES.c.id==HASH[n])).scalar_one())==HASH[n])
        period=e.get(h.BATCH)['period']
    for s,a,n in rows:
        check(lookup(s,a,n)['parent']==(None if n==1 else h.BATCH))
        try: lookup('S2' if s=='S1' else 'S1',a,n)
        except PermissionError: pass
        else: raise AssertionError()
    b=[lookup('S1','B',n) for n in HASH]
    check(b[0]['snapshot']['snapshot_id']=='P2' and b[0]['snapshot']['inventory']==50 and b[1]['snapshot']==dict(b[0]['snapshot'],inventory=49))
    check(sha(h.STORE.read_bytes())==frozen and sha(host.STORE.read_bytes())==before)
    report=dict(version='D4-v2',simulated=True,source=host.BATCH,period=period,source_hashes=HASH,ods=str(h.STORE),inserted=counts,B=b,own_pass=60,cross_denied=60,conflicts_rejected=2,sql_mutations_rejected=12,ods_after_rejections_unchanged=frozen,default_unchanged=before)
    with (OUT/'report.jsonl').open('a',encoding='utf8') as f:
        print(json.dumps(report,ensure_ascii=False),file=f)
    print('PASS',counts)

if __name__=='__main__':
    main()
