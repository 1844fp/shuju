"""Partial procurement analytical evidence, never posting or payment."""
import hashlib,json,os,re
from decimal import Decimal
from datetime import date
from typing import Literal
from fastapi import HTTPException
from pydantic import BaseModel,ConfigDict,Field
from sqlalchemy import MetaData,Table,Column,String,Text,select,text
import app as core
import enterprise_controls as controls
meta=MetaData();table=Table('business_procurement_event',meta,Column('id',String,primary_key=True),Column('organization',String),Column('payload',Text))
class Event(BaseModel):
 model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
 external_id:str=Field(min_length=1,max_length=100)
 order_line_id:str=Field(min_length=1,max_length=100)
 event_type:Literal['order','receipt','return','invoice','credit_note']
 posting_date:date
 currency:str=Field(pattern=r'^[A-Z]{3}$')
 quantity:str
 amount:str
 source_reference:str=Field(min_length=1,max_length=300)
 batch_id:str=Field(min_length=1,max_length=100)
 data_kind:Literal['simulated','uploaded']
def number(v,places):
 if not re.fullmatch(r'\d{1,18}(\.\d{1,'+str(places)+r'})?',v):raise HTTPException(422,'数量金额格式无效')
 return Decimal(v)
def scope():
 db=core.current_db();meta.create_all(db);controls.initialize(db);return db,core.request_organization.get()
def records(c,org):return [json.loads(x) for x in c.execute(select(table.c.payload).where(table.c.organization==org)).scalars()]
def create(body:Event):
 actor=core.request_actor.get();mode=os.getenv('FINAGENT_AUTH_MODE','demo')
 if mode not in ('demo','users') or actor and actor.get('role') not in ('org_admin','platform_admin'):raise HTTPException(403,'无写入权限')
 if mode=='users' and not actor:raise HTTPException(401,'需要身份')
 if mode=='demo' and body.data_kind!='simulated':raise HTTPException(403,'演示仅模拟')
 q,a=number(body.quantity,6),number(body.amount,2);kind=body.event_type
 if (kind=='order' and (q<=0 or a<=0)) or (kind in ('receipt','return') and (q<=0 or a!=0)) or (kind in ('invoice','credit_note') and (a<=0 or q!=0)):raise HTTPException(422,'事件数量金额口径无效')
 p=body.model_dump(mode='json');p.update(quantity=format(q,'.6f'),amount=format(a,'.2f'),period=body.posting_date.isoformat()[:7],metric_version='partial-procurement-1')
 db,org=scope()
 with controls.LOCK,db.begin() as c:
  if c.dialect.name=='sqlite':c.exec_driver_sql('BEGIN IMMEDIATE')
  elif c.dialect.name=='postgresql':c.execute(text('SELECT pg_advisory_xact_lock(:k)'),{'k':int.from_bytes(hashlib.sha256(('procurement|'+org).encode()).digest()[:8],'big',signed=True)})
  else:raise HTTPException(503,'不支持事务锁')
  rows=records(c,org);old=next((x for x in rows if x['external_id']==p['external_id']),None)
  if old:
   if old!=p:raise HTTPException(409,'编号内容冲突')
   return old
  controls.assert_open(c,[p['period']]);related=[x for x in rows if x['order_line_id']==p['order_line_id']];order=next((x for x in related if x['event_type']=='order'),None)
  if kind=='order':
   if order:raise HTTPException(409,'订单行已存在')
  else:
   if not order:raise HTTPException(404,'订单行不存在')
   if p['currency']!=order['currency'] or p['data_kind']!=order['data_kind'] or p['posting_date']<order['posting_date']:raise HTTPException(409,'订单口径或日期冲突')
   received=invoiced=Decimal(0)
   # Day-end balances: same-day records are netted, not assigned an invented intraday order.
   for day in sorted({x['posting_date'] for x in related+[p]}):
    for x in related+[p]:
     if x['posting_date']!=day:continue
     if x['event_type'] in ('receipt','return'):received+=Decimal(x['quantity'])*(1 if x['event_type']=='receipt' else -1)
     if x['event_type'] in ('invoice','credit_note'):invoiced+=Decimal(x['amount'])*(1 if x['event_type']=='invoice' else -1)
    if received<0 or invoiced<0:raise HTTPException(409,'历史退货或红字超过已收已开')
  c.execute(table.insert().values(id=hashlib.sha256((org+'|'+p['external_id']).encode()).hexdigest(),organization=org,payload=controls.canonical(p)));controls.append(c,'partial_procurement',p['external_id'],p)
 return p

def positions(as_of:date):
 db,org=scope()
 with db.connect() as c:rows=[x for x in records(c,org) if x['posting_date']<=as_of.isoformat()]
 result=[]
 for order in [x for x in rows if x['event_type']=='order']:
  related=[x for x in rows if x['order_line_id']==order['order_line_id']];received=sum((Decimal(x['quantity'])*(1 if x['event_type']=='receipt' else -1) for x in related if x['event_type'] in ('receipt','return')),Decimal(0));invoiced=sum((Decimal(x['amount'])*(1 if x['event_type']=='invoice' else -1) for x in related if x['event_type'] in ('invoice','credit_note')),Decimal(0));q,a=Decimal(order['quantity']),Decimal(order['amount'])
  status='difference' if received>q or invoiced>a else 'matched' if received==q and invoiced==a else 'pending'
  result.append(dict(order_line_id=order['order_line_id'],ordered_quantity=order['quantity'],received_quantity=format(received,'.6f'),ordered_amount=order['amount'],invoiced_amount=format(invoiced,'.2f'),status=status,currency=order['currency'],data_kind=order['data_kind'],source_references=[x['source_reference'] for x in related],batch_ids=sorted({x['batch_id'] for x in related}),period=as_of.isoformat()[:7],source_authenticity='not_assessed'))
 return dict(as_of=as_of.isoformat(),rows=result,metric_version='partial-procurement-1',payment_executed=False,tolerance='0.00')
def install(app):
 app.post('/api/v1/business/procurement/events',status_code=201)(create)
 app.get('/api/v1/business/procurement/positions')(positions)

