"""Immutable analytical reconciliation snapshots; no ledger mutations."""
import hashlib,json,os,re
from decimal import Decimal
from typing import Literal
from pydantic import BaseModel,ConfigDict,Field
from fastapi import HTTPException
from sqlalchemy import MetaData,Table,Column,String,Text,select
from sqlalchemy.exc import IntegrityError
import app as core
import enterprise_controls as controls
meta=MetaData()
runs=Table('business_reconciliation',meta,Column('id',String,primary_key=True),Column('organization',String),Column('payload',Text),Column('digest',String))
class Snapshot(BaseModel):
 model_config=ConfigDict(extra='forbid')
 external_id:str=Field(min_length=1,max_length=100)
 period:str=Field(pattern=r'^\d{4}-(0[1-9]|1[0-2])$')
 currency:str=Field(pattern=r'^[A-Z]{3}$')
 data_kind:Literal['simulated','uploaded']
 source_reference:str=Field(min_length=1,max_length=500)
 source_sha256:str=Field(pattern=r'^[a-f0-9]{64}$')
 batch_ids:list[str]=Field(min_length=1,max_length=1000)
 opening:str
 debit:str
 credit:str
 closing:str
 source_count:int=Field(ge=0)
 accepted_count:int=Field(ge=0)
 quarantined_count:int=Field(ge=0)
 source_amount:str
 accepted_amount:str
 quarantined_amount:str

def amount(v):
 if not re.fullmatch(r'-?\d{1,18}(\.\d{1,2})?',v):raise HTTPException(422,'金额须为最多两位小数的有限十进制字符串')
 return Decimal(v)

def evaluate(p):
 a={k:amount(p[k]) for k in ('opening','debit','credit','closing','source_amount','accepted_amount','quarantined_amount')}
 if any(a[k]<0 for k in ('debit','credit','source_amount','accepted_amount','quarantined_amount')):raise HTTPException(422,'发生额和源金额不得负数')
 diffs={'balance_rollforward':a['opening']+a['debit']-a['credit']-a['closing'],'trial_balance':a['debit']-a['credit'],'amount_partition':a['source_amount']-a['accepted_amount']-a['quarantined_amount']}
 checks={k:{'difference':format(v,'.2f'),'passed':v==0} for k,v in diffs.items()}
 n=p['source_count']-p['accepted_count']-p['quarantined_count'];checks['count_partition']={'difference':n,'passed':n==0}
 return dict(checks=checks,status='matched' if all(x['passed'] for x in checks.values()) else 'difference',metric_version='reconciliation-1',source_authenticity='not_verified',basis='declared_snapshot',quarantine_in_ledger=False)

def scope():
 db=core.current_db();meta.create_all(db);controls.initialize(db);return db,core.request_organization.get()

def install(app):
 @app.post('/api/v1/business/reconciliation/runs',status_code=201)
 def create(body:Snapshot):
  actor=core.request_actor.get()
  if os.getenv('FINAGENT_AUTH_MODE','demo')=='demo':
   if body.data_kind!='simulated':raise HTTPException(403,'演示模式仅允许模拟数据')
  elif not actor or actor.get('role') not in ('org_admin','platform_admin'):raise HTTPException(403,'需要管理员')
  p=body.model_dump();result=evaluate(p)
  for key in ('opening','debit','credit','closing','source_amount','accepted_amount','quarantined_amount'):p[key]=format(amount(p[key]),'.2f')
  encoded=controls.canonical(p);digest=hashlib.sha256(encoded.encode()).hexdigest();db,org=scope();jid=hashlib.sha256((org+'|'+body.external_id).encode()).hexdigest()
  try:
   with controls.LOCK,db.begin() as c:
    old=c.execute(select(runs).where(runs.c.id==jid,runs.c.organization==org)).mappings().first()
    if old:
     if old['digest']!=digest:raise HTTPException(409,'相同编号快照冲突')
     return json.loads(old['payload'])
    controls.assert_open(c,[body.period]);value=dict(id=jid,snapshot=p,snapshot_hash=digest,**result)
    c.execute(runs.insert().values(id=jid,organization=org,payload=controls.canonical(value),digest=digest));controls.append(c,'business_reconciliation',jid,{'snapshot_hash':digest,'status':result['status']})
  except IntegrityError:raise HTTPException(409,'并发编号冲突，请重试') from None
  return value
 @app.get('/api/v1/business/reconciliation/runs')
 def listing():
  db,org=scope()
  with db.connect() as c:return [json.loads(x) for x in c.execute(select(runs.c.payload).where(runs.c.organization==org)).scalars()]
 @app.get('/api/v1/business/reconciliation/runs/{jid}')
 def detail(jid:str):
  db,org=scope()
  with db.connect() as c:value=c.execute(select(runs.c.payload).where(runs.c.id==jid,runs.c.organization==org)).scalar()
  if value is None:raise HTTPException(404,'核对不存在')
  return json.loads(value)

 @app.post('/api/v1/business/reconciliation/batches/{batch_id}/check')
 def check_batch(batch_id:str,body:BatchExpectation):
  actor=core.request_actor.get()
  if os.getenv('FINAGENT_AUTH_MODE','demo')!='demo' and (not actor or actor.get('role') not in ('org_admin','platform_admin')):raise HTTPException(403,'需要管理员')
  result=batch_evidence(batch_id,body)
  if os.getenv('FINAGENT_AUTH_MODE','demo')=='demo' and result['data_kind']!='simulated':raise HTTPException(403,'演示模式仅允许模拟批次')
  return result


class BatchExpectation(BaseModel):
 model_config=ConfigDict(extra='forbid')
 currency:str=Field(pattern=r'^[A-Z]{3}$')
 source_reference:str=Field(min_length=1,max_length=500)
 source_count:int=Field(ge=0)
 expected_accepted_debit:str
 expected_accepted_credit:str

def batch_evidence(batch_id,body):
 if amount(body.expected_accepted_debit)<0 or amount(body.expected_accepted_credit)<0:raise HTTPException(422,'预期发生额不得负数')
 db=core.current_db()
 with db.connect() as c:
  batch=c.execute(select(core.batches).where(core.batches.c.id==batch_id)).mappings().first()
  if not batch:raise HTTPException(404,'批次不存在')
  facts=list(c.execute(select(core.facts).where(core.facts.c.batch_id==batch_id)).mappings())
  raw=list(c.execute(select(core.raw).where(core.raw.c.batch_id==batch_id)).mappings())
 selected=[r for r in facts if r['currency']==body.currency]
 details=json.loads(batch['details']);debit=sum(r['debit_cents'] for r in selected);credit=sum(r['credit_cents'] for r in selected)
 checks={'source_to_raw':body.source_count==len(raw),'raw_partition':len(raw)==len(facts)+details['rejected_rows'],'accepted_count':len(facts)==details['accepted_rows'],'debit':Decimal(core.money(debit))==amount(body.expected_accepted_debit),'credit':Decimal(core.money(credit))==amount(body.expected_accepted_credit),'balanced':debit==credit}
 return dict(batch_id=batch_id,data_kind=batch['kind'],currency=body.currency,periods=sorted({r['period'] for r in selected}),source_reference=body.source_reference,source_sha256=batch['sha256'],raw_count=len(raw),accepted_count=len(facts),quarantined_count=details['rejected_rows'],currency_accepted_count=len(selected),accepted_debit=core.money(debit),accepted_credit=core.money(credit),checks=checks,status=('not_assessed' if not selected else 'matched' if all(checks.values()) else 'difference'),missing_currency=not bool(selected),metric_version='batch-reconciliation-1',basis='stored_batch_facts',source_authenticity='external_expectation_not_verified',count_scope='whole_batch_all_currencies',amount_scope='selected_currency')

