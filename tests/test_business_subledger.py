import unittest,tempfile
from pathlib import Path
from datetime import date
from fastapi import HTTPException
import app as core
import business_subledger as s
class Tests(unittest.TestCase):
 def test_history(self):
  with tempfile.TemporaryDirectory(dir='work') as d:
   db=core.engine('sqlite:///'+str(Path(d).resolve()/'db'));token=core.request_database.set(db);org=core.request_organization.set('A')
   try:
    p=dict(external_id='o',document_id='d',event_type='opening',kind='receivable',posting_date='2026-01-01',due_date='2026-01-31',amount='100',currency='CNY',counterparty='模拟客户',source_reference='fixture',batch_id='sim')
    s.create(s.Event(**p));s.create(s.Event(**p))
    s.create(s.Event(**{**p,'external_id':'s','event_type':'settlement','posting_date':'2026-03-01','amount':'40'}))
    self.assertEqual(s.aging(date(2026,2,1))['totals']['receivable'],'100.00')
    self.assertEqual(s.aging(date(2026,3,1))['totals']['receivable'],'60.00')
    with self.assertRaises(HTTPException):s.create(s.Event(**{**p,'external_id':'bad','event_type':'settlement','amount':'70'}))
    s.create(s.Event(**{**p,'external_id':'r','event_type':'reversal','posting_date':'2026-04-01','amount':'40','reverses':'s'}))
    self.assertEqual(s.aging(date(2026,4,1))['totals']['receivable'],'100.00')
    other=core.request_organization.set('B')
    self.assertEqual(s.aging(date(2026,4,1))['rows'],[]);core.request_organization.reset(other)
   finally:core.request_database.reset(token);core.request_organization.reset(org);db.dispose()

class FixtureMixin:
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(dir='work');self.db=core.engine('sqlite:///'+str(Path(self.tmp.name).resolve()/'db'));self.t=core.request_database.set(self.db);self.o=core.request_organization.set('guard')
  self.p=dict(external_id='o',document_id='d',event_type='opening',kind='receivable',posting_date='2026-01-01',due_date='2026-01-31',amount='100',currency='CNY',counterparty='模拟',source_reference='fixture',batch_id='sim')
 def tearDown(self):
  core.request_database.reset(self.t);core.request_organization.reset(self.o);self.db.dispose();self.tmp.cleanup()

class GuardTests(FixtureMixin,unittest.TestCase):
 def test_precision_permissions(self):
  from unittest.mock import patch
  for value in ['NaN','Infinity','0','-1','0.001','1000000000000000000']:
   with self.assertRaises(HTTPException):s.create(s.Event(**{**self.p,'amount':value}))
  with patch.dict('os.environ',{'FINAGENT_AUTH_MODE':'users'}):
   token=core.request_actor.set({'id':'reader','role':'reader'})
   try:
    with self.assertRaises(HTTPException) as cm:s.create(s.Event(**self.p))
    self.assertEqual(cm.exception.status_code,403)
   finally:core.request_actor.reset(token)
  with self.assertRaises(HTTPException):s.create(s.Event(**{**self.p,'data_kind':'uploaded'}))
 def test_locked_period(self):
  s.scope()
  with self.db.begin() as c:c.execute(s.controls.PERIODS.insert().values(period='2026-01',status='closed',version=1))
  with self.assertRaises(HTTPException) as cm:s.create(s.Event(**self.p))
  self.assertEqual(cm.exception.status_code,409)
 def test_backdated_overpayment(self):
  s.create(s.Event(**self.p))
  s.create(s.Event(**{**self.p,'external_id':'march','event_type':'settlement','posting_date':'2026-03-01','amount':'80'}))
  with self.assertRaises(HTTPException):s.create(s.Event(**{**self.p,'external_id':'feb','event_type':'settlement','posting_date':'2026-02-01','amount':'30'}))
  self.assertEqual(s.aging(date(2026,3,1))['totals']['receivable'],'20.00')

def concurrent_settle(url, name, barrier, queue):
 db=core.engine(url);t=core.request_database.set(db);o=core.request_organization.set('guard')
 try:
  barrier.wait(timeout=20)
  try:
   s.create(s.Event(external_id=name,document_id='d',event_type='settlement',kind='receivable',posting_date='2026-02-01',due_date='2026-01-31',amount='60',currency='CNY',counterparty='模拟',source_reference='fixture',batch_id='sim'))
   queue.put('accepted')
  except HTTPException as e:queue.put(e.status_code)
 except Exception as e:queue.put(type(e).__name__)
 finally:core.request_database.reset(t);core.request_organization.reset(o);db.dispose()

class ConcurrentTests(FixtureMixin,unittest.TestCase):
 def test_process_race(self):
  import multiprocessing
  s.create(s.Event(**self.p));ctx=multiprocessing.get_context('spawn');barrier=ctx.Barrier(2);queue=ctx.Queue()
  processes=[ctx.Process(target=concurrent_settle,args=(str(self.db.url),name,barrier,queue)) for name in ['a','b']]
  try:
   for p in processes:p.start()
   results=[queue.get(timeout=30),queue.get(timeout=30)]
   self.assertCountEqual(results,['accepted',409])
   self.assertEqual(s.aging(date(2026,2,1))['totals']['receivable'],'40.00')
  finally:
   for p in processes:
    p.join(timeout=5)
    if p.is_alive():p.terminate();p.join()
   queue.close()

class BudgetTests(FixtureMixin,unittest.TestCase):
 def test_budget_versions(self):
  p=dict(external_id='v1',period='2026-01',department='sales',currency='CNY',amount='100.10',source_reference='sim budget',batch_id='sim')
  s.budget_create(s.Budget(**p))
  with self.assertRaises(HTTPException):s.budget_compare('v1','v1')
  s.budget_approve('v1')
  with self.assertRaises(HTTPException):s.budget_create(s.Budget(**{**p,'amount':'200'}))
  s.budget_create(s.Budget(**{**p,'external_id':'v2','parent_id':'v1','amount':'120.20'}));s.budget_approve('v2')
  self.assertEqual(s.budget_compare('v1','v2')['difference'],'20.10')
  self.assertEqual(len(s.budget_list()),2)
  with self.assertRaises(HTTPException):s.budget_create(s.Budget(**{**p,'external_id':'v3','parent_id':'v1','currency':'USD'}))

 def test_zero_budget_execution(self):
  import json
  p=dict(external_id='zero',period='2026-01',department='sales',currency='CNY',amount='0',source_reference='sim budget',batch_id='sim')
  s.budget_create(s.Budget(**p));s.budget_approve('zero')
  self.assertIsNone(s.budget_execution('zero')['actual'])
  with self.db.begin() as c:
   for bid,kind,period,department,currency in [('sim','simulated','2026-01','sales','CNY'),('real','uploaded','2026-01','sales','CNY'),('other','simulated','2026-02','sales','CNY'),('usd','simulated','2026-01','sales','USD'),('dept','simulated','2026-01','other','CNY')]:
    c.execute(core.batches.insert().values(id=bid,sha256=bid,kind=kind))
    c.execute(core.facts.insert().values(id=bid,business_key=bid,batch_id=bid,period=period,currency=currency,category='expense',debit_cents=1234,credit_cents=0,payload=json.dumps({'department_code':department})))
  r=s.budget_execution('zero');self.assertEqual(r['actual'],'12.34');self.assertIsNone(r['execution_rate']);self.assertEqual(r['batch_ids'],['sim']);self.assertEqual(r['excluded_batch_ids'],['real'])
