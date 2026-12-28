import unittest,tempfile,json
from pathlib import Path
from fastapi import HTTPException
import app as core
import business_close as b
class Tests(unittest.TestCase):
 def test_balance_snapshot(self):
  with tempfile.TemporaryDirectory(dir='work') as d:
   db=core.engine('sqlite:///'+str(Path(d).resolve()/'db'));t=core.request_database.set(db);o=core.request_organization.set('A');b.statements.meta.create_all(db)
   try:
    with db.begin() as c:
     for code,debit,credit in [('1002','100','0'),('4001','0','100')]:
      p=dict(account_code=code,as_of='2026-01-01',currency='CNY',debit=debit,credit=credit,source_reference='sim',data_kind='simulated');c.execute(b.statements.items.insert().values(id=code,kind='opening',payload=json.dumps(p)))
     c.execute(core.batches.insert().values(id='sim',sha256='sim',kind='simulated'))
     for id,period,currency,debit,credit in [('a','2026-01','CNY',1,0),('future','2026-02','CNY',999,0),('usd','2026-01','USD',99,0)]:
      c.execute(core.facts.insert().values(id=id,business_key=id,batch_id='sim',period=period,currency=currency,category='asset',debit_cents=debit,credit_cents=credit,payload=json.dumps({'posting_date':period+'-02','account_code':'1002'})))
    r=b.calculate('2026-01');self.assertEqual(r['movement_difference'],'0.01');self.assertFalse(r['closing_balanced'])
    req=b.Snapshot(external_id='snap',period='2026-01',expected_hash=r['source_hash']);saved=b.save(req);self.assertEqual(b.save(req),saved)
    with db.begin() as c:c.execute(core.facts.update().where(core.facts.c.id=='future').values(debit_cents=888))
    self.assertEqual(b.calculate('2026-01')['source_hash'],r['source_hash'])
    with db.begin() as c:c.execute(core.facts.update().where(core.facts.c.id=='a').values(debit_cents=2))
    with self.assertRaises(HTTPException):b.save(b.Snapshot(external_id='new',period='2026-01',expected_hash=r['source_hash']))
    self.assertEqual(b.listing()[0],saved)
    self.assertEqual(b.calculate('2026-01','USD')['assessment'],'not_assessed')
   finally:core.request_database.reset(t);core.request_organization.reset(o);db.dispose()
 def test_http_opening_set(self):
  from fastapi import FastAPI
  from fastapi.testclient import TestClient
  with tempfile.TemporaryDirectory(dir='work') as d:
   db=core.engine('sqlite:///'+str(Path(d).resolve()/'db'));a=FastAPI();b.install(a)
   @a.middleware('http')
   async def scoped(req,call):
    t=core.request_database.set(db);o=core.request_organization.set(req.headers.get('org','A'));u=core.request_actor.set({'id':'sim','role':req.headers.get('role','org_admin')})
    try:return await call(req)
    finally:core.request_database.reset(t);core.request_organization.reset(o);core.request_actor.reset(u)
   c=TestClient(a);base='/api/v1/business/close';p=dict(external_id='full',as_of='2026-01-01',currency='CNY',data_kind='simulated',source_reference='sim full opening',lines=[dict(account_code='1002',debit='0',credit='0'),dict(account_code='6001',debit='0',credit='0')])
   self.assertEqual(c.post(base+'/opening-sets',json=p,headers={'role':'reader'}).status_code,403)
   bad={**p,'lines':[dict(account_code='1002',debit='0.01',credit='0')]};self.assertEqual(c.post(base+'/opening-sets',json=bad).status_code,422)
   self.assertEqual(c.post(base+'/opening-sets',json=p).status_code,201)
   with db.begin() as conn:
    conn.execute(core.batches.insert().values(id='s',sha256='s',kind='simulated'))
    for code,dv,cv in [('1002',100,0),('6001',0,100)]:conn.execute(core.facts.insert().values(id=code,business_key=code,batch_id='s',period='2026-01',currency='CNY',category='asset' if code=='1002' else 'revenue',debit_cents=dv,credit_cents=cv,payload=json.dumps({'posting_date':'2026-01-02','account_code':code})))
   q=base+'?period=2026-01&opening_set_id=full';r=c.get(q);self.assertEqual(r.status_code,200,r.text);self.assertEqual(r.json()['assessment'],'assessed');self.assertTrue(r.json()['closing_balanced'])
   self.assertEqual(c.get(q,headers={'org':'B'}).status_code,404)
   self.assertEqual(c.post(base+'/snapshots',json=dict(external_id='full-snap',period='2026-01',opening_set_id='full',expected_hash=r.json()['source_hash'])).status_code,201)
   db.dispose()

class SignoffTests(unittest.TestCase):
 def test_gates_and_immutable_evidence(self):
  with tempfile.TemporaryDirectory(dir='work') as d:
   db=core.engine('sqlite:///'+str(Path(d).resolve()/'db'));t=core.request_database.set(db);o=core.request_organization.set('A');b.meta.create_all(db)
   try:
    r={'source_hash':'a'*64,'assessment':'assessed','movement_balanced':True,'closing_balanced':True,'movement_difference':'0.00','totals':{'closing':'0.00'},'rows':[{'account_code':'1002'}],'period':'2026-01','currency':'CNY','data_kind':'simulated'}
    with db.begin() as c:
     for name,changes in [('ok',{}),('missing',{'assessment':'not_assessed'}),('bad',{'movement_balanced':False,'movement_difference':'0.01'})]:c.execute(b.snapshots.insert().values(id='A|'+name,organization='A',payload=json.dumps({'external_id':name,'result':{**r,**changes}})))
    body=b.Signoff(expected_hash='a'*64,reason='模拟核对完成')
    for name in ('missing','bad'):
     with self.assertRaises(HTTPException):b.signoff(name,body)
    u=core.request_actor.set({'id':'reader','role':'reader'})
    with self.assertRaises(HTTPException):b.signoff('ok',body)
    core.request_actor.reset(u)
    p=b.signoff('ok',body);self.assertEqual(b.signoff('ok',body),p);self.assertEqual(len(b.signoff_list()),1)
    with self.assertRaises(HTTPException):b.signoff('ok',b.Signoff(expected_hash='b'*64,reason='模拟核对完成'))
    other=core.request_organization.set('B')
    self.assertEqual(b.signoff_list(),[])
    with self.assertRaises(HTTPException):b.signoff('ok',body)
    core.request_organization.reset(other)
    self.assertEqual(p['status'],'analytical_snapshot_accepted');self.assertEqual(p['completeness'],'unverified')
   finally:core.request_database.reset(t);core.request_organization.reset(o);db.dispose()
