import unittest
from fastapi import HTTPException
import app as core
from business_reconciliation import evaluate,amount
class ReconciliationTests(unittest.TestCase):
 def payload(self):return dict(opening='0',debit='9007199254740993.01',credit='9007199254740993.01',closing='0',source_amount='100',accepted_amount='90',quarantined_amount='10',source_count=10,accepted_count=9,quarantined_count=1)
 def test_exact(self):self.assertEqual(evaluate(self.payload())['status'],'matched')
 def test_differences(self):
  p=self.payload();p.update(closing='0.01',source_count=11,accepted_amount='91');r=evaluate(p);self.assertEqual(r['status'],'difference');self.assertFalse(r['checks']['count_partition']['passed']);self.assertEqual(r['checks']['balance_rollforward']['difference'],'-0.01')
 def test_invalid(self):
  for v in ['NaN','Infinity','1e3','1.001','9999999999999999999']:
   with self.assertRaises(HTTPException):amount(v)
 def test_negative(self):
  p=self.payload();p['debit']='-1'
  with self.assertRaises(HTTPException):evaluate(p)

class RouteTests(unittest.TestCase):
 def test_routes(self):
  import tempfile,os,json
  from pathlib import Path
  from unittest.mock import patch
  from fastapi import FastAPI
  from fastapi.testclient import TestClient
  import app as core,business_reconciliation as mod,enterprise_controls as controls
  with tempfile.TemporaryDirectory(dir='work') as tmp,patch.dict(os.environ,{'FINAGENT_AUTH_MODE':'users'}):
   dbs={o:core.engine('sqlite:///'+str(Path(tmp)/ (o+'.sqlite'))) for o in ['A','B']}
   a=FastAPI();mod.install(a)
   @a.middleware('http')
   async def ctx(r,call):
    org=r.headers.get('org','A');tokens=[core.request_database.set(dbs[org]),core.request_organization.set(org),core.request_actor.set({'id':'tester','role':r.headers.get('role','org_admin')})]
    try:return await call(r)
    finally:
     for var,t in zip([core.request_database,core.request_organization,core.request_actor],tokens):var.reset(t)
   c=TestClient(a);p=ReconciliationTests().payload();p.update(external_id='one',period='2026-01',currency='CNY',data_kind='simulated',source_reference='fixture',source_sha256='a'*64,batch_ids=['batch'])
   url='/api/v1/business/reconciliation/runs';r=c.post(url,json=p);self.assertEqual(r.status_code,201,r.text);jid=r.json()['id'];self.assertEqual(c.post(url,json=p).json()['id'],jid);self.assertEqual(c.post(url,json={**p,'opening':'0.00','closing':'0.00'}).json()['id'],jid)
   self.assertEqual(c.post(url,json={**p,'closing':'1'}).status_code,409);self.assertEqual(c.get(url+'/'+jid,headers={'org':'B'}).status_code,404);self.assertEqual(c.post(url,json=p,headers={'role':'reader'}).status_code,403)
   controls.initialize(dbs['A'])
   with dbs['A'].begin() as conn:
    conn.execute(controls.PERIODS.insert().values(period='2026-01',status='closed',version=1));conn.execute(core.batches.insert().values(id='batch',sha256='b'*64,kind='simulated',details=json.dumps({'accepted_rows':0,'rejected_rows':0})))
   self.assertEqual(c.post(url,json={**p,'external_id':'two'}).status_code,409)
   body=dict(currency='CNY',source_reference='fixture',source_count=0,expected_accepted_debit='0',expected_accepted_credit='0');u='/api/v1/business/reconciliation/batches/batch/check'
   self.assertEqual(c.post(u,json=body).json()['status'],'not_assessed');self.assertFalse(c.post(u,json={**body,'source_count':1}).json()['checks']['source_to_raw']);self.assertEqual(c.post(u,json={**body,'expected_accepted_debit':'-1'}).status_code,422);self.assertEqual(c.post(u,json=body,headers={'org':'B'}).status_code,404)
   for db in dbs.values():db.dispose()

