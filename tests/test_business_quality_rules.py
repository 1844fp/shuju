import unittest,tempfile,json,os
from pathlib import Path
from unittest.mock import patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
import app as core,business_governance as gov,business_quality_rules as qr
class Tests(unittest.TestCase):
 def test_rules(self):
  with tempfile.TemporaryDirectory(dir='work') as d,patch.dict(os.environ,{'FINAGENT_AUTH_MODE':'users'}):
   db=core.engine('sqlite:///'+str(Path(d)/'db'));app=FastAPI();gov.install(app);qr.install(app)
   @app.middleware('http')
   async def scope(r,call):
    t=core.request_database.set(db);o=core.request_organization.set(r.headers.get('org','A'));a=core.request_actor.set({'id':'admin','role':r.headers.get('role','org_admin')})
    try:return await call(r)
    finally:core.request_database.reset(t);core.request_organization.reset(o);core.request_actor.reset(a)
   with db.begin() as c:
    c.execute(core.batches.insert().values(id='batch',kind='simulated',sha256='a'*64))
    c.execute(core.batches.insert().values(id='corrected',kind='simulated',sha256='b'*64))
    c.execute(core.facts.insert().values(id='fixed',batch_id='corrected',period='2026-01',currency='CNY',debit_cents=10001,credit_cents=0,payload=json.dumps({'posting_date':'2026-01-01','voucher_no':'V','department_code':'D01'})))
    c.execute(core.facts.insert().values(id='fact',batch_id='batch',period='2026-01',currency='CNY',debit_cents=10001,credit_cents=0,payload=json.dumps({'posting_date':'2026-01-01','voucher_no':'V','department_code':''})))
   c=TestClient(app);base='/api/v1/business/quality-rules';p=dict(code='RULE',version=1,kind='missing_department',threshold='0',currency='CNY',data_kind='simulated',source_reference='simulated:policy',approved=True)
   r=c.post(base,json=p);self.assertEqual(r.status_code,201,r.text);rid=r.json()['id'];self.assertEqual(c.post(base,json={**p,'source_reference':'changed'}).status_code,409)
   u=base+'/'+rid+'/run';r=c.post(u,json={'batch_id':'batch'});self.assertEqual(r.status_code,200,r.text);self.assertEqual(len(r.json()['issues']),1);self.assertEqual(c.post(u,json={'batch_id':'batch'}).json()['issues'][0]['id'],r.json()['issues'][0]['id'])
   self.assertEqual(c.post(u,json={'batch_id':'batch'},headers={'org':'B'}).status_code,404);self.assertEqual(c.post(u,json={'batch_id':'batch'},headers={'role':'reader'}).status_code,403)
   original=r.json()['run_id']
   self.assertEqual(c.post(u,json={'batch_id':'batch'}).json()['run_id'],original)
   recheck=c.post(u,json={'batch_id':'corrected','recheck_of':original})
   self.assertEqual(recheck.status_code,200,recheck.text)
   self.assertEqual(recheck.json()['issues'],[])
   self.assertEqual(recheck.json()['evaluated_rows'],1)
   self.assertEqual(recheck.json()['recheck_of'],original)
   history=base+'/'+rid+'/runs'
   self.assertEqual(len(c.get(history).json()),2)
   self.assertEqual(c.get(history,headers={'org':'B'}).status_code,404)
   self.assertEqual(c.post(u,json={'batch_id':'batch','recheck_of':original}).status_code,409)
   r=c.post(base,json={**p,'version':2,'kind':'voucher_amount','threshold':'100'});u=base+'/'+r.json()['id']+'/run';self.assertEqual(len(c.post(u,json={'batch_id':'batch'}).json()['issues']),1)
   self.assertEqual(c.post(base,json={**p,'kind':'eval_sql'}).status_code,422);self.assertEqual(c.post(base,json={**p,'threshold':'NaN'}).status_code,422)
   db.dispose()
