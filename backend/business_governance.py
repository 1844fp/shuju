"""Versioned master data and evidence-based quality workflow; no ledger mutation."""
import hashlib
import json
import os
from datetime import date
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Column, Integer, MetaData, String, Table, Text, select
from sqlalchemy.exc import IntegrityError
import app as core
import enterprise_controls as controls

meta = MetaData()
records = Table('business_governance_record', meta,
    Column('id', String, primary_key=True), Column('organization', String, nullable=False),
    Column('kind', String, nullable=False), Column('business_key', String, unique=True),
    Column('version', Integer, nullable=False), Column('payload', Text, nullable=False))
events = Table('business_governance_event', meta,
    Column('id', String, primary_key=True), Column('organization', String),
    Column('record_id', String), Column('payload', Text))

class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

class Master(Strict):
    entity: Literal['account', 'customer', 'supplier', 'department', 'project']
    code: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=160)
    effective_from: date
    expected_version: int = Field(ge=0)
    source_reference: str = Field(min_length=1, max_length=300)
    data_kind: Literal['simulated', 'uploaded']

class Issue(Strict):
    external_id: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=1, max_length=200)
    rule_code: str = Field(min_length=1, max_length=80)
    period: str = Field(pattern=r'^\d{4}-(0[1-9]|1[0-2])$')
    source_reference: str = Field(min_length=1, max_length=300)
    batch_id: str | None = None
    data_kind: Literal['simulated', 'uploaded']

class Transition(Strict):
    expected_version: int = Field(ge=1)
    action: Literal['assign', 'resolve', 'verify', 'reopen']
    reason: str = Field(min_length=3, max_length=500)
    assignee: str = Field(default='', max_length=100)
    evidence_reference: str = Field(default='', max_length=300)

def scope():
    db = core.current_db()
    meta.create_all(db)
    controls.initialize(db)
    return db, core.request_organization.get()

def authorize(kind):
    actor = core.request_actor.get()
    if actor:
        if actor.get('role') not in ('org_admin', 'platform_admin'):
            raise HTTPException(403, '需要管理员业务写权限')
        return actor['id']
    if os.getenv('FINAGENT_AUTH_MODE', 'demo') != 'demo':
        raise HTTPException(401, '需要用户会话')
    if kind != 'simulated':
        raise HTTPException(403, '演示模式只接收模拟数据')
    return 'demo-local-operator'

def key(*parts):
    return hashlib.sha256(controls.canonical(parts).encode()).hexdigest()

def unpack(row):
    return {**json.loads(row['payload']), 'id': row['id'], 'version': row['version']}

def get(c, org, rid, kind=None):
    row = c.execute(select(records).where(records.c.id == rid, records.c.organization == org)).mappings().first()
    if not row or (kind and row['kind'] != kind):
        raise HTTPException(404, '业务记录不存在')
    return row

def log(c, org, rid, action, payload):
    event = dict(action=action, actor=(core.request_actor.get() or {}).get('id', 'demo-local-operator'),
                 created=core.now(), details=payload)
    c.execute(events.insert().values(id=core.uid(), organization=org, record_id=rid,
                                     payload=controls.canonical(event)))
    controls.append(c, 'business_' + action, rid, payload)

def install(app):
    base = '/api/v1/business/governance'

    @app.post(base + '/masters', status_code=201)
    def create_master(body: Master):
        actor = authorize(body.data_kind)
        db, org = scope()
        payload = body.model_dump(mode='json')
        # Each key holds an immutable version list; CAS prevents stale updates.
        business_key = key(org, 'master', body.entity, body.code)
        try:
            with controls.LOCK, db.begin() as c:
                old = c.execute(select(records).where(records.c.business_key == business_key)).mappings().first()
                version = old['version'] if old else 0
                if body.expected_version != version:
                    raise HTTPException(409, '主数据版本已变化')
                history = json.loads(old['payload'])['history'] if old else []
                if history and body.effective_from.isoformat() <= history[-1]['effective_from']:
                    raise HTTPException(409, '新版本生效日必须晚于已保存版本，禁止追改历史')
                if history and body.data_kind != history[-1]['data_kind']:
                    raise HTTPException(409, '同一主数据不可混用模拟与真实来源')
                payload.pop('expected_version')
                payload.update(version=version + 1, actor=actor, created=core.now())
                history.append(payload)
                rid = old['id'] if old else core.uid()
                value = controls.canonical(dict(entity=body.entity, code=body.code, history=history,
                                               metric_version='business-master-v1'))
                if old:
                    changed = c.execute(records.update().where(records.c.id == rid, records.c.version == version)
                                        .values(version=version + 1, payload=value)).rowcount
                    if changed != 1:
                        raise HTTPException(409, '主数据并发更新，请刷新')
                else:
                    c.execute(records.insert().values(id=rid, organization=org, kind='master',
                              business_key=business_key, version=1, payload=value))
                log(c, org, rid, 'master_version', dict(version=version + 1, source_reference=body.source_reference))
                return unpack(get(c, org, rid))
        except IntegrityError:
            raise HTTPException(409, '主数据并发创建，请刷新') from None

    @app.get(base + '/masters')
    def masters(as_of: date):
        db, org = scope()
        result = []
        with db.connect() as c:
            for row in c.execute(select(records).where(records.c.organization == org, records.c.kind == 'master')).mappings():
                value = unpack(row)
                eligible = [v for v in value['history'] if v['effective_from'] <= as_of.isoformat()]
                if eligible:
                    result.append(dict(id=row['id'], **eligible[-1]))
        return dict(as_of=as_of.isoformat(), rows=result, metric_version='business-master-v1')

    @app.get(base + '/masters/{rid}')
    def history(rid: str):
        db, org = scope()
        with db.connect() as c:
            return unpack(get(c, org, rid, 'master'))

    @app.post(base + '/issues', status_code=201)
    def create_issue(body: Issue):
        authorize(body.data_kind)
        db, org = scope()
        source = body.model_dump(mode='json')
        digest = key(source)
        business_key = key(org, 'issue', body.external_id)
        try:
            with controls.LOCK, db.begin() as c:
                old = c.execute(select(records).where(records.c.business_key == business_key)).mappings().first()
                if old:
                    if json.loads(old['payload'])['input_hash'] != digest:
                        raise HTTPException(409, '同一问题编号内容不同')
                    return unpack(old)
                if body.batch_id:
                    batch = c.execute(select(core.batches).where(core.batches.c.id == body.batch_id)).mappings().first()
                    if not batch:
                        raise HTTPException(404, '当前账套不存在该导入批次')
                    if batch['kind'] != body.data_kind:
                        raise HTTPException(409, '问题与批次来源类型不一致')
                rid = core.uid()
                payload = dict(**source, input_hash=digest, status='open', assignee='', resolver='',
                               metric_version='quality-workflow-v1', batch_linked=bool(body.batch_id),
                               source_authenticity='not_assessed')
                c.execute(records.insert().values(id=rid, organization=org, kind='issue', business_key=business_key,
                                                  version=1, payload=controls.canonical(payload)))
                log(c, org, rid, 'issue_created', dict(source_reference=body.source_reference))
                return unpack(get(c, org, rid))
        except IntegrityError:
            raise HTTPException(409, '问题并发创建，请重试') from None

    @app.get(base + '/issues')
    def issues():
        db, org = scope()
        with db.connect() as c:
            return [unpack(row) for row in c.execute(select(records).where(records.c.organization == org, records.c.kind == 'issue')).mappings()]

    @app.post(base + '/issues/from-batch/{batch_id}')
    def issues_from_batch(batch_id: str):
        db, org = scope()
        with db.connect() as c:
            batch = c.execute(select(core.batches).where(core.batches.c.id == batch_id)).mappings().first()
            if not batch:
                raise HTTPException(404, '当前账套不存在该批次')
            authorize(batch['kind'])
            original = list(c.execute(select(core.raw).where(core.raw.c.batch_id == batch_id)).mappings())
        by_row = {r['row_number']: json.loads(r['payload']) for r in original}
        result = []
        for error in json.loads(batch['details']).get('errors', []):
            source_row = by_row.get(error['row_number'], {})
            period = str(source_row.get('posting_date', ''))[:7]
            # Invalid source dates remain an explicit unassigned period, not today's date.
            try:
                date.fromisoformat(period + '-01')
            except ValueError:
                continue
            result.append(create_issue(Issue(external_id='batch-' + key(batch_id, error['row_number']),
                title=str(error['message'])[:200], rule_code='import-quarantine', period=period,
                source_reference=f"batch:{batch_id}/row:{error['row_number']}/sha256:{batch['sha256']}",
                batch_id=batch_id, data_kind=batch['kind'])))
        return dict(batch_id=batch_id, issues=result, skipped_invalid_period=sum(
            1 for error in json.loads(batch['details']).get('errors', [])
        ) - len(result), source_authenticity='not_assessed')

    @app.post(base + '/issues/{rid}/transition')
    def transition(rid: str, body: Transition):
        db, org = scope()
        with controls.LOCK, db.begin() as c:
            row = get(c, org, rid, 'issue')
            payload = json.loads(row['payload'])
            actor = authorize(payload['data_kind'])
            if row['version'] != body.expected_version:
                raise HTTPException(409, '工单版本已变化')
            status = payload['status']
            if body.action == 'assign' and status in ('open', 'assigned') and body.assignee:
                payload.update(status='assigned', assignee=body.assignee)
            elif body.action == 'resolve' and status == 'assigned' and body.evidence_reference:
                payload.update(status='resolved', resolver=actor, resolution_evidence=body.evidence_reference)
            elif body.action == 'verify' and status == 'resolved' and body.evidence_reference:
                if actor == payload['resolver'] and core.request_actor.get():
                    raise HTTPException(403, '处理人不能复核自己的工单')
                payload.update(status='closed', verifier=actor, verification_evidence=body.evidence_reference,
                               independent_review=bool(core.request_actor.get()))
            elif body.action == 'reopen' and status in ('resolved', 'closed'):
                payload.update(status='open', assignee='', resolver='')
                for field in ('verifier', 'verification_evidence', 'independent_review', 'resolution_evidence'):
                    payload.pop(field, None)
            else:
                raise HTTPException(409, '状态不允许此操作，或缺少负责人/验证证据')
            changed = c.execute(records.update().where(records.c.id == rid, records.c.version == body.expected_version)
                                .values(version=body.expected_version + 1, payload=controls.canonical(payload))).rowcount
            if changed != 1:
                raise HTTPException(409, '工单并发更新，请刷新')
            log(c, org, rid, 'issue_' + body.action, body.model_dump())
            return unpack(get(c, org, rid))

    @app.get(base + '/issues/{rid}/history')
    def issue_history(rid: str):
        db, org = scope()
        with db.connect() as c:
            get(c, org, rid, 'issue')
            return [json.loads(row) for row in c.execute(select(events.c.payload).where(events.c.organization == org,
                       events.c.record_id == rid)).scalars()]
