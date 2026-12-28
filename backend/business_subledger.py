"""Append-only analytical subledger; never executes payments."""
import json, os, re, hashlib
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Literal
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import MetaData, Table, Column, String, Text, select, text
import app as core
import enterprise_controls as controls
meta=MetaData()
table=Table('business_subledger_event',meta,Column('id',String,primary_key=True),Column('organization',String),Column('payload',Text))
class Event(BaseModel):
 model_config=ConfigDict(extra='forbid')
 external_id:str=Field(min_length=1,max_length=120)
 document_id:str=Field(min_length=1,max_length=120)
 event_type:Literal['opening','settlement','reversal']
 kind:Literal['receivable','payable']
 posting_date:date
 due_date:date
 amount:str
 currency:str=Field(pattern='^[A-Z]{3}$')
 counterparty:str=Field(min_length=1,max_length=200)
 source_reference:str=Field(min_length=1,max_length=300)
 batch_id:str=Field(min_length=1,max_length=120)
 data_kind:Literal['simulated','uploaded']='simulated'
 reverses:str|None=None

def amount(value, allow_zero=False):
 try:v=Decimal(value)
 except InvalidOperation:raise HTTPException(422,'金额无效')
 if not v.is_finite() or (v<0 if allow_zero else v<=0) or v>=Decimal('1000000000000000000') or v!=v.quantize(Decimal('.01')):raise HTTPException(422,'金额须为正且最多两位小数')
 return v

def scope():
 db=core.current_db();meta.create_all(db);controls.initialize(db)
 return db,core.request_organization.get()

def records(c,org):return [json.loads(x) for x in c.execute(select(table.c.payload).where(table.c.organization==org)).scalars()]

def create(body:Event):
 actor=core.request_actor.get()
 if os.getenv('FINAGENT_AUTH_MODE','demo') not in ('demo','users') or (actor and actor.get('role') not in ('org_admin','platform_admin')):raise HTTPException(403,'身份模式或角色不允许写入')
 if os.getenv('FINAGENT_AUTH_MODE','demo')=='users':
  if not actor or actor.get('role') not in ('org_admin','platform_admin'):raise HTTPException(403,'需要管理员')
 elif body.data_kind!='simulated':raise HTTPException(403,'演示模式仅允许模拟数据')
 p=body.model_dump(mode='json');p['amount']=format(amount(body.amount),'.2f');p['metric_version']='subledger-1';p['period']=p['posting_date'][:7]
 db,org=scope()
 with controls.LOCK,db.begin() as c:
  # Acquire a database transaction lock BEFORE reading balances (cross-process).
  if c.dialect.name=='sqlite':c.exec_driver_sql('BEGIN IMMEDIATE')
  elif c.dialect.name=='postgresql':
   lock_key=int.from_bytes(hashlib.sha256(('subledger|'+org).encode()).digest()[:8],'big',signed=True)
   c.execute(text('SELECT pg_advisory_xact_lock(:key)'),{'key':lock_key})
  else:raise HTTPException(503,'当前存储不支持核销事务锁')
  rows=records(c,org)
  old=next((r for r in rows if r['external_id']==p['external_id']),None)
  if old:
   if old!=p:raise HTTPException(409,'业务编号冲突')
   return old
  controls.assert_open(c,[p['period']])
  related=[r for r in rows if r['document_id']==p['document_id']]
  opening=next((r for r in related if r['event_type']=='opening'),None)
  if p['event_type']=='opening':
   if opening or p['reverses']:raise HTTPException(409,'单据已存在或冲销引用无效')
  else:
   if not opening:raise HTTPException(404,'单据不存在')
   if any(p[k]!=opening[k] for k in ('currency','kind','counterparty','due_date','data_kind')):raise HTTPException(409,'单据口径不一致')
   if p['posting_date']<opening['posting_date']:raise HTTPException(409,'核销早于单据')
   if p['event_type']=='reversal':
    target=next((r for r in related if r['external_id']==p['reverses'] and r['event_type']=='settlement'),None)
    if not target or target['amount']!=p['amount'] or p['posting_date']<target['posting_date'] or any(r['reverses']==p['reverses'] for r in related):raise HTTPException(409,'冲销引用无效或已冲销')
   elif p['reverses']:raise HTTPException(422,'核销不得带冲销引用')
   running=Decimal(0)
   for day in sorted({r['posting_date'] for r in related+[p]}):
    for r in related+[p]:
     if r['posting_date']==day:running+=Decimal(r['amount'])*(1 if r['event_type'] in ('opening','reversal') else -1)
    if running<0 or running>Decimal(opening['amount']):raise HTTPException(409,'历史余额越界')
  c.execute(table.insert().values(id=org+'|'+p['external_id'],organization=org,payload=json.dumps(p)))
  controls.append(c,'subledger_event',p['external_id'],p)
 return p

def aging(as_of:date,currency='CNY'):
 if not re.fullmatch('[A-Z]{3}',currency):raise HTTPException(422,'币种无效')
 db,org=scope()
 with db.connect() as c:rows=[r for r in records(c,org) if r['currency']==currency and r['posting_date']<=as_of.isoformat()]
 output=[]
 for opening in (r for r in rows if r['event_type']=='opening'):
  related=[r for r in rows if r['document_id']==opening['document_id']]
  balance=sum((Decimal(r['amount'])*(1 if r['event_type'] in ('opening','reversal') else -1) for r in related),Decimal(0))
  days=max(0,(as_of-date.fromisoformat(opening['due_date'])).days)
  output.append({**opening,'outstanding':format(balance,'.2f'),'overdue_days':days,'bucket':'current' if days==0 else '1-30' if days<=30 else '31-60' if days<=60 else '61-90' if days<=90 else '90+','event_ids':[r['external_id'] for r in related]})
 return {'as_of':as_of.isoformat(),'currency':currency,'metric_version':'subledger-1','rows':output,'totals':{kind:format(sum((Decimal(r['outstanding']) for r in output if r['kind']==kind),Decimal(0)),'.2f') for kind in ('receivable','payable')}}

def install(app):
 app.post('/api/v1/business/subledger/events',status_code=201)(create)
 app.get('/api/v1/business/subledger/aging')(aging)



budgets=Table('business_budget_version',meta,Column('id',String,primary_key=True),Column('organization',String),Column('payload',Text),Column('status',String))
class Budget(BaseModel):
 model_config=ConfigDict(extra='forbid')
 external_id:str=Field(min_length=1,max_length=120)
 period:str=Field(pattern=r'^\d{4}-(0[1-9]|1[0-2])$')
 department:str=Field(min_length=1,max_length=120)
 currency:str=Field(pattern='^[A-Z]{3}$')
 amount:str
 source_reference:str=Field(min_length=1,max_length=300)
 batch_id:str=Field(min_length=1,max_length=120)
 data_kind:Literal['simulated','uploaded']='simulated'
 parent_id:str|None=None

def budget_auth(kind):
 who=core.request_actor.get()
 if os.getenv('FINAGENT_AUTH_MODE','demo') not in ('demo','users') or (who and who.get('role') not in ('org_admin','platform_admin')):raise HTTPException(403,'身份模式或角色不允许写入')
 if os.getenv('FINAGENT_AUTH_MODE','demo')=='users':
  if not who or who.get('role') not in ('org_admin','platform_admin'):raise HTTPException(403,'需要管理员')
 elif kind!='simulated':raise HTTPException(403,'演示模式仅模拟')

def budget_list():
 db,org=scope()
 with db.connect() as c:return [{**json.loads(r['payload']),'status':r['status']} for r in c.execute(select(budgets).where(budgets.c.organization==org)).mappings()]

def budget_create(body:Budget):
 budget_auth(body.data_kind);p=body.model_dump();p['amount']=format(amount(body.amount, allow_zero=True),'.2f');p['metric_version']='budget-version-1'
 db,org=scope();key=org+'|'+p['external_id']
 with controls.LOCK,db.begin() as c:
  if c.dialect.name=='sqlite':c.exec_driver_sql('BEGIN IMMEDIATE')
  old=c.execute(select(budgets).where(budgets.c.id==key,budgets.c.organization==org)).mappings().first()
  if old:
   if json.loads(old['payload'])!=p:raise HTTPException(409,'预算版本不可覆盖')
   return {**p,'status':old['status']}
  controls.assert_open(c,[p['period']])
  if p['parent_id']:
   parent=c.execute(select(budgets).where(budgets.c.id==org+'|'+p['parent_id'],budgets.c.organization==org)).mappings().first()
   if not parent:raise HTTPException(404,'原预算版本不存在')
   if parent['status']!='approved' or any(json.loads(parent['payload'])[k]!=p[k] for k in ('period','department','currency','data_kind')):raise HTTPException(409,'修订须引用同口径核准版本')
  c.execute(budgets.insert().values(id=key,organization=org,payload=json.dumps(p),status='draft'));controls.append(c,'budget_draft',key,p)
 return {**p,'status':'draft'}

def budget_approve(external_id:str):
 db,org=scope();key=org+'|'+external_id
 with controls.LOCK,db.begin() as c:
  r=c.execute(select(budgets).where(budgets.c.id==key,budgets.c.organization==org)).mappings().first()
  if not r:raise HTTPException(404,'预算不存在')
  p=json.loads(r['payload']);budget_auth(p['data_kind'])
  if r['status']=='approved':return {**p,'status':'approved'}
  controls.assert_open(c,[p['period']])
  changed=c.execute(budgets.update().where(budgets.c.id==key,budgets.c.status=='draft').values(status='approved')).rowcount
  if changed:controls.append(c,'budget_approved',key,p)
 return {**p,'status':'approved'}

def budget_compare(baseline_id:str,revision_id:str):
 versions={r['external_id']:r for r in budget_list()}
 if baseline_id not in versions or revision_id not in versions:raise HTTPException(404,'预算版本不存在')
 a,b=versions[baseline_id],versions[revision_id]
 if any(r['status']!='approved' for r in (a,b)) or any(a[k]!=b[k] for k in ('period','department','currency','data_kind')):raise HTTPException(409,'仅同口径核准预算可比较')
 return {'baseline':a,'revision':b,'difference':format(Decimal(b['amount'])-Decimal(a['amount']),'.2f'),'metric_version':'budget-version-1'}

_install_events=install
def install(app):
 _install_events(app)
 app.get('/api/v1/business/subledger/budgets')(budget_list)
 app.post('/api/v1/business/subledger/budgets',status_code=201)(budget_create)
 app.post('/api/v1/business/subledger/budgets/{external_id}/approve')(budget_approve)
 app.get('/api/v1/business/subledger/budget-compare')(budget_compare)
 app.get('/api/v1/business/subledger/budgets/{external_id}/execution')(budget_execution)



def budget_execution(external_id:str):
 versions={r['external_id']:r for r in budget_list()}
 if external_id not in versions:raise HTTPException(404,'预算版本不存在')
 b=versions[external_id]
 if b['status']!='approved':raise HTTPException(409,'仅核准预算可比较实际')
 db,org=scope();total=0;sources=set();excluded=set()
 with db.connect() as c:
  kinds=dict(c.execute(select(core.batches.c.id,core.batches.c.kind)).all())
  for r in c.execute(select(core.facts).where(core.facts.c.period==b['period'],core.facts.c.currency==b['currency'],core.facts.c.category=='expense')).mappings():
   if (json.loads(r['payload']).get('department_code') or '未分配部门')!=b['department']:continue
   if kinds.get(r['batch_id'])!=b['data_kind']:excluded.add(r['batch_id']);continue
   total+=r['debit_cents']-r['credit_cents'];sources.add(r['batch_id'])
 actual=Decimal(total)/100;planned=Decimal(b['amount'])
 return {'budget':b,'actual':format(actual,'.2f') if sources else None,'variance':format(actual-planned,'.2f') if sources else None,'execution_rate':str(actual/planned) if planned and sources else None,'batch_ids':sorted(sources),'excluded_batch_ids':sorted(excluded),'actual_status':'observed' if sources else 'no_matching_facts','completeness':'unverified','metric_version':'budget-execution-1','scope':'accepted_expense_facts_same_data_kind'}
