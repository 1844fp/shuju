"""Approved immutable whitelist rules over stored journal facts."""
import json,os
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal
from pydantic import BaseModel,ConfigDict,Field
from fastapi import HTTPException
from sqlalchemy import MetaData,Table,Column,String,Text,select
from sqlalchemy.exc import IntegrityError
import app as core
import business_governance as gov
import enterprise_controls as controls
meta=MetaData();rules=Table('business_quality_rule',meta,Column('id',String,primary_key=True),Column('organization',String),Column('payload',Text))
runs = Table(
 'business_quality_run', meta,
 Column('id', String, primary_key=True),
 Column('organization', String, nullable=False),
 Column('rule_id', String, nullable=False),
 Column('payload', Text, nullable=False),
)
class Rule(BaseModel):
 model_config=ConfigDict(extra='forbid')
 code:str=Field(min_length=1,max_length=80)
 version:int=Field(ge=1)
 kind:Literal['missing_department','voucher_amount']
 threshold:str='0.00'
 currency:str=Field(pattern='^[A-Z]{3}$')
 data_kind:Literal['simulated','uploaded']
 source_reference:str=Field(min_length=1,max_length=300)
 approved:Literal[True]
class Run(BaseModel):
 model_config=ConfigDict(extra='forbid')
 batch_id:str=Field(min_length=1,max_length=120)
 recheck_of:str|None=Field(default=None,pattern=r'^[a-f0-9]{64}$')
def authorize(kind):
 if os.getenv('FINAGENT_AUTH_MODE','demo')=='demo' and kind!='simulated':raise HTTPException(403,'演示仅模拟')
 return gov.authorize(kind)
def scope():
 db=core.current_db();meta.create_all(db);controls.initialize(db);return db,core.request_organization.get()
def install(app):
 base='/api/v1/business/quality-rules'
 @app.post(base,status_code=201)
 def create(body:Rule):
  actor=authorize(body.data_kind)
  from business_reconciliation import amount
  threshold=amount(body.threshold)
  if threshold<0 or (body.kind=='missing_department' and threshold!=0):raise HTTPException(422,'阈值无效')
  p=body.model_dump();p['threshold']=format(threshold,'.2f');db,org=scope();rid=gov.key(org,p['code'],p['version'])
  with controls.LOCK,db.begin() as c:
   old=c.execute(select(rules.c.payload).where(rules.c.id==rid)).scalar()
   if old:
    if json.loads(old)!=p:raise HTTPException(409,'核准版本不可覆盖')
    return dict(id=rid,**p)
   c.execute(rules.insert().values(id=rid,organization=org,payload=controls.canonical(p)));controls.append(c,'quality_rule_approved',rid,dict(actor=actor,rule=p))
  return dict(id=rid,**p)
 @app.get(base)
 def listing():
  db,org=scope()
  with db.connect() as c:return [dict(id=r['id'],**json.loads(r['payload'])) for r in c.execute(select(rules).where(rules.c.organization==org)).mappings()]
 @app.get(base+'/{rid}/runs')
 def history(rid:str):
  db,org=scope()
  with db.connect() as c:
   if c.execute(select(rules.c.id).where(rules.c.id==rid,rules.c.organization==org)).scalar() is None:
    raise HTTPException(404,'规则不存在')
   records=[json.loads(value) for value in c.execute(
    select(runs.c.payload).where(runs.c.organization==org,runs.c.rule_id==rid)
   ).scalars()]
   return sorted(records,key=lambda value:(value.get('completed_at',''),value['run_id']),reverse=True)
 @app.post(base+'/{rid}/run')
 def run(rid:str,body:Run):
  db,org=scope()
  with db.connect() as c:
   raw=c.execute(select(rules.c.payload).where(rules.c.id==rid,rules.c.organization==org)).scalar()
   if not raw:raise HTTPException(404,'规则不存在')
   rule=json.loads(raw);authorize(rule['data_kind'])
   batch=c.execute(select(core.batches).where(core.batches.c.id==body.batch_id)).mappings().first()
   if not batch:raise HTTPException(404,'批次不存在')
   if batch['kind']!=rule['data_kind']:raise HTTPException(409,'来源类型不一致')
   if body.recheck_of:
    original=c.execute(select(runs.c.payload).where(
     runs.c.id==body.recheck_of,runs.c.organization==org,runs.c.rule_id==rid
    )).scalar()
    if original is None:raise HTTPException(404,'原扫描记录不存在')
    if json.loads(original)['batch_id']==body.batch_id:raise HTTPException(409,'复验必须使用不同批次')
   run_id=gov.key(org,rid,body.batch_id,batch['sha256'],body.recheck_of)
   previous=c.execute(select(runs.c.payload).where(runs.c.id==run_id)).scalar()
   if previous is not None:return json.loads(previous)
   rows=list(c.execute(select(core.facts).where(core.facts.c.batch_id==body.batch_id,core.facts.c.currency==rule['currency'])).mappings())
  hits=[];groups={}
  for r in rows:
   p=json.loads(r['payload']);key=(r['period'],p.get('posting_date'),p.get('voucher_no'))
   groups.setdefault(key,[]).append(r)
   if rule['kind']=='missing_department' and not str(p.get('department_code') or '').strip():hits.append((r['id'],r['period'],'缺少部门'))
  if rule['kind']=='voucher_amount':
   for key,items in groups.items():
    value=Decimal(sum(x['debit_cents'] for x in items))/100
    if value>Decimal(rule['threshold']):hits.append((gov.key(key),key[0],'凭证借方金额 '+format(value,'.2f')+' 超过阈值'))
  create_issue=next(r.endpoint for r in app.routes if getattr(r,'path','')=='/api/v1/business/governance/issues' and 'POST' in getattr(r,'methods',set()))
  issues=[]
  issue_rule_code=rule['code']+':'+str(rule['version'])
  if len(issue_rule_code)>80:
   issue_rule_code=rule['code'][:55]+':'+rid[:24]
  for key,period,title in hits:
   issue=create_issue(gov.Issue(external_id='qr-'+gov.key(rid,body.batch_id,key),title=title,rule_code=issue_rule_code,period=period,source_reference='batch:'+body.batch_id+'/sha256:'+batch['sha256']+'/rule:'+rid,batch_id=body.batch_id,data_kind=rule['data_kind']))
   issues.append(issue)
  result=dict(run_id=run_id,recheck_of=body.recheck_of,completed_at=datetime.now(timezone.utc).isoformat(),
              issue_ids=[issue['id'] for issue in issues],
              rule_id=rid,rule_version=rule['version'],batch_id=body.batch_id,source_sha256=batch['sha256'],
              data_kind=batch['kind'],currency=rule['currency'],periods=sorted({r['period'] for r in rows}),
              evaluated_rows=len(rows),status='evaluated' if rows else 'not_assessed',issues=issues,
              metric_version='quality-rules-1')
  try:
   with controls.LOCK,db.begin() as c:
    previous=c.execute(select(runs.c.payload).where(runs.c.id==run_id)).scalar()
    if previous is not None:return json.loads(previous)
    c.execute(runs.insert().values(id=run_id,organization=org,rule_id=rid,payload=controls.canonical(result)))
  except IntegrityError:
   with db.connect() as c:
    previous=c.execute(select(runs.c.payload).where(runs.c.id==run_id)).scalar()
   if previous is None:raise
   return json.loads(previous)
  return result
