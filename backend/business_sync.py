"""Transactional replay of simulated ERP changes into an isolated projection."""
import json
from datetime import date
from decimal import Decimal, localcontext
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import Column, Integer, MetaData, String, Table, Text, select
from sqlalchemy.exc import IntegrityError

import app as core
import business_governance as governance
import enterprise_controls as controls

meta = MetaData()
streams = Table('business_sync_stream', meta, Column('id', String, primary_key=True),
                Column('watermark', Integer, nullable=False))
events = Table('business_sync_event', meta, Column('stream_id', String, primary_key=True),
               Column('offset', Integer, primary_key=True), Column('payload', Text, nullable=False))
revisions = Table('business_sync_revision', meta, Column('stream_id', String, primary_key=True),
                  Column('business_key', String, primary_key=True), Column('revision', Integer, primary_key=True),
                  Column('payload', Text, nullable=False))
Code = r'^[A-Za-z0-9._-]{1,80}$'

class Event(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    offset: int = Field(ge=1, le=2147483647, strict=True)
    business_key: str = Field(pattern=Code)
    revision: int = Field(ge=1, le=2147483647, strict=True)
    operation: Literal['upsert', 'delete']
    effective_date: date
    currency: str = Field(pattern=r'^[A-Z]{3}$')
    amount: str | None = Field(default=None, pattern=r'^\d{1,18}(\.\d{1,2})?$')
    source_reference: str = Field(min_length=1, max_length=300)

    @model_validator(mode='after')
    def check_amount(self):
        if (self.amount is None) != (self.operation == 'delete'):
            raise ValueError('新增或更正必须提供金额，删除不携带金额')
        return self

class Page(BaseModel):
    model_config = ConfigDict(extra='forbid')
    source: str = Field(pattern=Code)
    ledger: str = Field(pattern=Code)
    data_kind: Literal['simulated']
    events: list[Event] = Field(min_length=1, max_length=500)

class SourceControl(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    source: str = Field(pattern=Code)
    ledger: str = Field(pattern=Code)
    expected_watermark: int | None = Field(default=None, ge=0, le=2147483647, strict=True)
    active_count: int | None = Field(default=None, ge=0, le=2147483647, strict=True)
    totals: dict[Annotated[str, Field(pattern=r'^[A-Z]{3}$')],
                 Annotated[str, Field(pattern=r'^\d{1,28}(\.\d{1,2})?$')]] | None = Field(default=None, max_length=200)
    source_reference: str | None = Field(default=None, min_length=1, max_length=300)

def scope(source, ledger):
    db = core.current_db()
    meta.create_all(db)
    return db, governance.key(core.request_organization.get(), source, ledger)

def ingest(body: Page):
    governance.authorize(body.data_kind)
    db, sid = scope(body.source, body.ledger)
    offsets = [event.offset for event in body.events]
    if any(right != left + 1 for left, right in zip(offsets, offsets[1:])):
        raise HTTPException(422, '页内偏移必须连续递增')
    try:
        with controls.LOCK, db.begin() as conn:
            watermark = conn.execute(select(streams.c.watermark).where(streams.c.id == sid).with_for_update()).scalar()
            if watermark is None:
                watermark = 0
                conn.execute(streams.insert().values(id=sid, watermark=0))
            initial = watermark
            for event in body.events:
                payload = event.model_dump(mode='json', exclude={'offset'})
                if event.amount is not None:
                    payload['amount'] = format(Decimal(event.amount), '.2f')
                encoded = controls.canonical(payload)
                if event.offset <= watermark:
                    stored = conn.execute(select(events.c.payload).where(events.c.stream_id == sid,
                                          events.c.offset == event.offset)).scalar()
                    if stored != encoded:
                        raise HTTPException(409, '历史偏移内容冲突')
                    continue
                if event.offset != watermark + 1:
                    raise HTTPException(409, '偏移有缺口，请从当前水位续传')
                identity = (revisions.c.stream_id == sid, revisions.c.business_key == event.business_key,
                            revisions.c.revision == event.revision)
                old = conn.execute(select(revisions.c.payload).where(*identity)).scalar()
                if old is not None and old != encoded:
                    raise HTTPException(409, '同一业务修订号内容冲突')
                if old is None:
                    conn.execute(revisions.insert().values(stream_id=sid, business_key=event.business_key,
                                 revision=event.revision, payload=encoded))
                conn.execute(events.insert().values(stream_id=sid, offset=event.offset, payload=encoded))
                watermark = event.offset
            if watermark != initial:
                affected = conn.execute(streams.update().where(streams.c.id == sid,
                                        streams.c.watermark == initial).values(watermark=watermark)).rowcount
                if affected != 1:
                    raise HTTPException(409, '水位已变化，请重试')
    except IntegrityError:
        raise HTTPException(409, '并发写入冲突，请重试') from None
    return {'watermark': watermark, 'accepted': watermark - initial, 'data_kind': 'simulated',
            'source': body.source, 'ledger': body.ledger, 'metric_version': 'erp-sync-1'}

def snapshot(source: str, ledger: str):
    db, sid = scope(source, ledger)
    # Bound the read to the published watermark so concurrent appends cannot appear early.
    with db.connect() as conn:
        watermark = conn.execute(select(streams.c.watermark).where(streams.c.id == sid)).scalar() or 0
        latest = {}
        for offset, encoded in conn.execute(select(events.c.offset, events.c.payload).where(
                events.c.stream_id == sid, events.c.offset <= watermark).order_by(events.c.offset)):
            item = json.loads(encoded)
            key = item['business_key']
            if key not in latest or latest[key]['revision'] < item['revision']:
                latest[key] = dict(item, offset=offset, source_hash=governance.key(item))
    return {'source': source, 'ledger': ledger, 'watermark': watermark, 'data_kind': 'simulated',
            'metric_version': 'erp-sync-1', 'rows': [latest[key] for key in sorted(latest)]}

def reconcile(control: SourceControl):
    governance.authorize('simulated')
    current = snapshot(control.source, control.ledger)
    rows = [row for row in current['rows'] if row['operation'] == 'upsert']
    with localcontext() as context:
        context.prec = 40
        totals = {}
        for row in rows:
            currency = row['currency']
            totals[currency] = totals.get(currency, Decimal(0)) + Decimal(row['amount'])
        actual = {
            'watermark': current['watermark'],
            'active_count': len(rows),
            'totals': {currency: format(amount, '.2f') for currency, amount in sorted(totals.items())},
        }
        result = {'source': control.source, 'ledger': control.ledger, 'actual': actual,
                  'periods': sorted({row['effective_date'][:7] for row in rows}),
                  'source_reference': control.source_reference, 'data_kind': 'simulated',
                  'metric_version': 'erp-sync-reconcile-1', 'release_allowed': False}
        fields = ('expected_watermark', 'active_count', 'totals', 'source_reference')
        missing = [name for name in fields if getattr(control, name) is None]
        if missing or not current['watermark']:
            return dict(result, status='not_assessed', missing_fields=missing,
                        reason='missing_source_control' if missing else 'no_committed_events')
        expected = {'watermark': control.expected_watermark, 'active_count': control.active_count,
                    'totals': {currency: format(Decimal(value), '.2f') for currency, value in control.totals.items()}}
        mismatches = [name for name in ('watermark', 'active_count', 'totals') if expected[name] != actual[name]]
        return dict(result, status='difference' if mismatches else 'matched', release_allowed=not mismatches,
                    expected=expected, mismatches=mismatches,
                    source_control_hash=governance.key(control.source_reference, expected))

def install(app):
    from fastapi import Query
    app.post('/api/v1/business/sync/pages')(ingest)
    app.post('/api/v1/business/sync/reconcile')(reconcile)

    @app.get('/api/v1/business/sync/snapshot')
    def get_snapshot(source: str = Query(pattern=Code), ledger: str = Query(pattern=Code)):
        return snapshot(source, ledger)
