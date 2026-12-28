"""Monthly trial balance and immutable analytical snapshots."""
import hashlib,json,re,calendar,os
from datetime import date
from fastapi import HTTPException
from pydantic import BaseModel,Field,ConfigDict
from typing import Literal
from sqlalchemy import MetaData,Table,Column,String,Text,select
import app as core
import enterprise_controls as controls
import financial_statements as statements
meta=MetaData()
snapshots=Table('business_close_snapshot',meta,Column('id',String,primary_key=True),Column('organization',String),Column('payload',Text))

def calculate(period:str,currency:str='CNY',data_kind:Literal['simulated','uploaded']='simulated',opening_set_id:str|None=None):
 if not re.fullmatch(r'\d{4}-(0[1-9]|1[0-2])',period) or not re.fullmatch('[A-Z]{3}',currency) or data_kind not in ('simulated','uploaded'):raise HTTPException(422,'期间币种或来源类型无效')
 start=date.fromisoformat(period+'-01');end=date(start.year,start.month,calendar.monthrange(start.year,start.month)[1]).isoformat()
 opening=[r for r in statements.records('opening') if r['currency']==currency and r['data_kind']==data_kind and r['as_of']<=start.isoformat()]
 if opening_set_id:
  db=core.current_db();meta.create_all(db);org=core.request_organization.get()
  with db.connect() as c:stored=c.execute(select(opening_sets.c.payload).where(opening_sets.c.id==org+'|'+opening_set_id,opening_sets.c.organization==org)).scalar()
  if not stored:raise HTTPException(404,'期初包不存在')
  package=json.loads(stored)
  if package['currency']!=currency or package['data_kind']!=data_kind or package['as_of']>start.isoformat():raise HTTPException(409,'期初包口径或日期不符')
  opening=[{**r,'as_of':package['as_of'],'currency':currency,'data_kind':data_kind,'source_reference':package['source_reference'],'opening_set_id':opening_set_id,'package_hash':package['source_hash']} for r in package['lines']]
 dates={r['as_of'] for r in opening}
 if len(dates)>1:raise HTTPException(409,'期初日期不一致')
 anchor=next(iter(dates),None);db=core.current_db()
 with db.connect() as c:
  kinds=dict(c.execute(select(core.batches.c.id,core.batches.c.kind)).all());entries=[]
  for r in c.execute(select(core.facts).where(core.facts.c.currency==currency,core.facts.c.period<=period)).mappings():
   p=json.loads(r['payload']);posting=p['posting_date']
   if kinds.get(r['batch_id'])==data_kind and posting<=end and (not anchor or posting>=anchor):entries.append(dict(r))
 codes={json.loads(r['payload'])['account_code'] for r in entries}|{r['account_code'] for r in opening};out=[]
 for code in sorted(codes):
  initial=[r for r in opening if r['account_code']==code];known=bool(initial)
  beginning=sum(core.cents(r['debit'])-core.cents(r['credit']) for r in initial)
  debit=credit=0
  for r in entries:
   p=json.loads(r['payload'])
   if p['account_code']!=code:continue
   if p['posting_date']<start.isoformat():beginning+=r['debit_cents']-r['credit_cents']
   else:debit+=r['debit_cents'];credit+=r['credit_cents']
  out.append({'account_code':code,'opening':core.money(beginning) if known else None,'debit':core.money(debit),'credit':core.money(credit),'closing':core.money(beginning+debit-credit) if known else None,'assessment':'assessed' if known else 'not_assessed'})
 from decimal import Decimal
 total=lambda key:format(sum((Decimal(r[key]) for r in out if r[key] is not None),Decimal(0)),'.2f')
 complete=bool(out) and all(r['assessment']=='assessed' for r in out)
 payload={'period':period,'currency':currency,'data_kind':data_kind,'opening':sorted(opening,key=lambda r:r['account_code']),'entries':sorted(entries,key=lambda r:r['id'])}
 digest=hashlib.sha256(controls.canonical(payload).encode()).hexdigest()
 totals={'debit':total('debit'),'credit':total('credit'),'opening':total('opening') if complete else None,'closing':total('closing') if complete else None}
 return {'period':period,'currency':currency,'data_kind':data_kind,'rows':out,'totals':totals,'movement_difference':format(Decimal(totals['debit'])-Decimal(totals['credit']),'.2f'),'movement_balanced':totals['debit']==totals['credit'],'assessment':'assessed' if complete else 'not_assessed','closing_balanced':Decimal(totals['closing'])==0 if complete else None,'source_hash':digest,'batch_ids':sorted({r['batch_id'] for r in entries}),'opening_sources':[r['source_reference'] for r in opening],'metric_version':'business-close-1','completeness':'unverified','basis':'期初日开始前余额加截至当月分录；未登记科目期初不假定零'}

class Snapshot(BaseModel):
 model_config=ConfigDict(extra='forbid')
 external_id:str=Field(min_length=1,max_length=120)
 period:str
 currency:str='CNY'
 data_kind:Literal['simulated','uploaded']='simulated'
 opening_set_id:str|None=None
 expected_hash:str=Field(pattern='^[a-f0-9]{64}$')

def listing():
 db=core.current_db();meta.create_all(db);org=core.request_organization.get()
 with db.connect() as c:return [json.loads(x) for x in c.execute(select(snapshots.c.payload).where(snapshots.c.organization==org)).scalars()]

def save(body:Snapshot):
 who=core.request_actor.get();mode=os.getenv('FINAGENT_AUTH_MODE','demo')
 if mode not in ('demo','users') or (who and who.get('role') not in ('org_admin','platform_admin')) or (mode=='users' and not who) or (mode=='demo' and body.data_kind!='simulated'):raise HTTPException(403,'需要管理员，演示仅模拟')
 db=core.current_db();meta.create_all(db);statements.meta.create_all(db);controls.initialize(db);org=core.request_organization.get();key=org+'|'+body.external_id
 with controls.LOCK,db.begin() as c:
  if c.dialect.name=='sqlite':c.exec_driver_sql('BEGIN IMMEDIATE')
  else:raise HTTPException(503,'快照当前仅支持已验证SQLite事务隔离')
  old=c.execute(select(snapshots.c.payload).where(snapshots.c.id==key,snapshots.c.organization==org)).scalar()
  if old:
   p=json.loads(old)
   if p['request']!=body.model_dump():raise HTTPException(409,'快照编号冲突')
   return p
  result=calculate(body.period,body.currency,body.data_kind,body.opening_set_id)
  if result['source_hash']!=body.expected_hash:raise HTTPException(409,'来源变化，请重新核对')
  p={'external_id':body.external_id,'request':body.model_dump(),'result':result}
  c.execute(snapshots.insert().values(id=key,organization=org,payload=json.dumps(p)));controls.append(c,'business_close_snapshot',key,{'source_hash':result['source_hash']})
 return p

def install(app):
 app.post('/api/v1/business/close/snapshots/{snapshot_id}/signoff')(signoff)
 app.get('/api/v1/business/close/signoffs')(signoff_list)
 app.post('/api/v1/business/close/opening-sets',status_code=201)(opening_create)
 app.get('/api/v1/business/close')(calculate)
 app.get('/api/v1/business/close/snapshots')(listing)
 app.post('/api/v1/business/close/snapshots',status_code=201)(save)


opening_sets=Table('business_close_opening_set',meta,Column('id',String,primary_key=True),Column('organization',String),Column('payload',Text))
class OpeningLine(BaseModel):
 model_config=ConfigDict(extra='forbid')
 account_code:str
 debit:str='0'
 credit:str='0'
class OpeningSet(BaseModel):
 model_config=ConfigDict(extra='forbid')
 external_id:str=Field(min_length=1,max_length=120)
 as_of:date
 currency:str=Field(pattern='^[A-Z]{3}$')
 data_kind:Literal['simulated','uploaded']='simulated'
 source_reference:str=Field(min_length=1,max_length=300)
 lines:list[OpeningLine]=Field(min_length=1,max_length=10000)

def opening_create(body:OpeningSet):
 who=core.request_actor.get();mode=os.getenv('FINAGENT_AUTH_MODE','demo')
 if mode not in ('demo','users') or (who and who.get('role') not in ('org_admin','platform_admin')) or (mode=='users' and not who) or (mode=='demo' and body.data_kind!='simulated'):raise HTTPException(403,'需要管理员，演示仅模拟')
 p=body.model_dump(mode='json');mapping=statements.account_mapping();seen=set();balance=0
 for line in p['lines']:
  if line['account_code'] in seen or line['account_code'] not in mapping:raise HTTPException(422,'科目重复或未映射')
  seen.add(line['account_code'])
  try:d,c=core.cents(line['debit']),core.cents(line['credit'])
  except (ValueError,ArithmeticError):raise HTTPException(422,'金额无效') from None
  if d and c:raise HTTPException(422,'期初借贷不得同时非零')
  line['debit']=core.money(d);line['credit']=core.money(c);balance+=d-c
 if balance:raise HTTPException(422,'期初包借贷不平')
 p['lines'].sort(key=lambda r:r['account_code']);p['source_hash']=hashlib.sha256(controls.canonical(p).encode()).hexdigest()
 db=core.current_db();meta.create_all(db);controls.initialize(db);org=core.request_organization.get();key=org+'|'+body.external_id
 with controls.LOCK,db.begin() as c:
  if c.dialect.name=='sqlite':c.exec_driver_sql('BEGIN IMMEDIATE')
  else:raise HTTPException(503,'期初包当前仅支持已验证SQLite')
  old=c.execute(select(opening_sets.c.payload).where(opening_sets.c.id==key,opening_sets.c.organization==org)).scalar()
  if old:
   if json.loads(old)!=p:raise HTTPException(409,'期初包不可覆盖')
   return p
  controls.assert_open(c,[p['as_of'][:7]])
  c.execute(opening_sets.insert().values(id=key,organization=org,payload=json.dumps(p)));controls.append(c,'business_opening_set',key,{'source_hash':p['source_hash']})
 return p


signoffs=Table('business_close_signoff',meta,Column('id',String,primary_key=True),Column('organization',String),Column('payload',Text))
class Signoff(BaseModel):
 model_config=ConfigDict(extra='forbid')
 expected_hash:str=Field(pattern='^[a-f0-9]{64}$')
 reason:str=Field(min_length=3,max_length=500)

def signoff(snapshot_id:str,body:Signoff):
 who=core.request_actor.get();mode=os.getenv('FINAGENT_AUTH_MODE','demo')
 if mode not in ('demo','users') or (who and who.get('role') not in ('org_admin','platform_admin')) or (mode=='users' and not who):raise HTTPException(403,'需要管理员签收')
 db=core.current_db();meta.create_all(db);controls.initialize(db);org=core.request_organization.get();key=org+'|'+snapshot_id
 with controls.LOCK,db.begin() as c:
  if c.dialect.name=='sqlite':c.exec_driver_sql('BEGIN IMMEDIATE')
  else:raise HTTPException(503,'签收当前仅支持已验证SQLite事务隔离')
  raw=c.execute(select(snapshots.c.payload).where(snapshots.c.id==key,snapshots.c.organization==org)).scalar()
  if not raw:raise HTTPException(404,'快照不存在')
  frozen=json.loads(raw);r=frozen['result']
  if mode=='demo' and r['data_kind']!='simulated':raise HTTPException(403,'演示仅模拟')
  if r['source_hash']!=body.expected_hash:raise HTTPException(409,'快照哈希不一致')
  if r.get('assessment')!='assessed' or r.get('movement_balanced') is not True or r.get('closing_balanced') is not True or not r.get('rows'):raise HTTPException(409,'未评估或失衡快照不能签收')
  from decimal import Decimal
  if Decimal(r['movement_difference'])!=0 or Decimal(r['totals']['closing'])!=0:raise HTTPException(409,'快照差额不为零')
  actor=who['id'] if who else 'demo-local-operator'
  old=c.execute(select(signoffs.c.payload).where(signoffs.c.id==key,signoffs.c.organization==org)).scalar()
  if old:
   p=json.loads(old)
   if p['reason']!=body.reason or p['actor']!=actor or p['source_hash']!=body.expected_hash:raise HTTPException(409,'签收不可覆盖')
   return p
  p={'snapshot_id':snapshot_id,'source_hash':body.expected_hash,'frozen_snapshot_hash':hashlib.sha256(controls.canonical(frozen).encode()).hexdigest(),'actor':actor,'reason':body.reason,'created_at':core.now(),'period':r['period'],'currency':r['currency'],'data_kind':r['data_kind'],'metric_version':'close-signoff-1','status':'analytical_snapshot_accepted','completeness':'unverified','scope':'仅冻结余额快照，不代表完整三表、独立复核或ERP关账','snapshot':frozen}
  c.execute(signoffs.insert().values(id=key,organization=org,payload=json.dumps(p)));controls.append(c,'business_close_signoff',key,{'source_hash':body.expected_hash,'reason':body.reason})
 return p

def signoff_list():
 db=core.current_db();meta.create_all(db);org=core.request_organization.get()
 with db.connect() as c:return [json.loads(x) for x in c.execute(select(signoffs.c.payload).where(signoffs.c.organization==org)).scalars()]

