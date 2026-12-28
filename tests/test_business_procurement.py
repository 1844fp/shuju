import os,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
import app as core,business_procurement as mod,enterprise_controls as controls
class ProcurementTests(unittest.TestCase):
 def test_history_and_controls(self):
  with tempfile.TemporaryDirectory(dir='work') as d,patch.dict(os.environ,{'FINAGENT_AUTH_MODE':'users'}):
   db=core.engine('sqlite:///'+str(Path(d)/'db'));a=FastAPI();mod.install(a)
   @a.middleware('http')
   async def ctx(r,call):
    t=core.request_database.set(db);o=core.request_organization.set(r.headers.get('org','A'));u=core.request_actor.set({'id':'tester','role':r.headers.get('role','org_admin')})
    try:return await call(r)
    finally:core.request_database.reset(t);core.request_organization.reset(o);core.request_actor.reset(u)
   c=TestClient(a);base='/api/v1/business/procurement';p=dict(external_id='order',order_line_id='line',event_type='order',posting_date='2026-01-01',currency='CNY',quantity='10',amount='100',source_reference='simulated:fixture',batch_id='sim-batch',data_kind='simulated')
   def event(e,k,q,a,day='2026-01-02',**kw):return c.post(base+'/events',json={**p,'external_id':e,'event_type':k,'quantity':q,'amount':a,'posting_date':day,**kw})
   def state(day='2026-01-31'):return c.get(base+'/positions',params={'as_of':day}).json()['rows'][0]
   self.assertEqual(c.post(base+'/events',json=p).status_code,201);self.assertEqual(c.post(base+'/events',json={**p,'amount':'100.00'}).status_code,201)
   self.assertEqual(event('order','order','10','101').status_code,409)
   self.assertEqual(event('r','receipt','4','0').status_code,201);self.assertEqual(event('i','invoice','0','40').status_code,201);self.assertEqual(state()['status'],'pending')
   self.assertEqual(event('r2','receipt','6','0','2026-02-01').status_code,201);self.assertEqual(event('i2','invoice','0','60','2026-02-01').status_code,201);self.assertEqual(state()['status'],'pending');self.assertEqual(state('2026-02-28')['status'],'matched')
   self.assertEqual(event('ret','return','5','0','2026-01-15').status_code,409);self.assertEqual(event('red','credit_note','0','41','2026-01-15').status_code,409)
   self.assertEqual(event('extra','receipt','0.000001','0','2026-02-02').status_code,201);self.assertEqual(state('2026-02-28')['status'],'difference')
   self.assertEqual(event('bad','receipt','1.0000001','0').status_code,422);self.assertEqual(event('bad','invoice','0','NaN').status_code,422);self.assertEqual(event('bad','receipt','1','0',currency='USD').status_code,409)
   self.assertEqual(c.get(base+'/positions?as_of=2026-12-31',headers={'org':'B'}).json()['rows'],[]);self.assertEqual(c.post(base+'/events',json=p,headers={'role':'reader'}).status_code,403)
   controls.initialize(db)
   with db.begin() as conn:conn.execute(controls.PERIODS.insert().values(period='2026-03',status='closed',version=1))
   self.assertEqual(event('locked','receipt','1','0','2026-03-01').status_code,409)
   with patch.dict(os.environ,{'FINAGENT_AUTH_MODE':'demo'}):self.assertEqual(event('real','order','1','1',data_kind='uploaded').status_code,403)
   db.dispose()
