"""Project-private evidence and memory, isolated from the legacy organization index."""

import base64
import hashlib
import json
from contextlib import contextmanager
from datetime import date
from threading import RLock
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import (
    Column,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    select,
)

meta = MetaData()
lock = RLock()
projects = Table(
    "governance_project",
    meta,
    Column("project_id", String, primary_key=True),
    Column("org", String, nullable=False),
    Column("owner", String, nullable=False),
    Column("reviewer", String, nullable=False),
)
resources = Table(
    "governance_resource",
    meta,
    Column("seq", Integer, primary_key=True),
    *(
        Column(k, String, nullable=False)
        for k in (
            "project_id",
            "kind",
            "resource_id",
            "version",
            "category",
            "status",
            "digest",
            "effective",
        )
    ),
    Column("parents", Text, nullable=False),
    Column("payload", Text, nullable=False),
    UniqueConstraint("project_id", "kind", "resource_id", "version"),
)
events = Table(
    "governance_event",
    meta,
    Column("id", Integer, primary_key=True),
    Column("resource", Integer),
    Column("actor", String),
    Column("action", String),
    Column("created", String),
)
Id = Annotated[str, Field(strict=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Project(Strict):
    project_id: Id
    reviewer_id: Id


class Parent(Strict):
    resource_id: Id
    version: Id
    kind: Literal["rag", "memory"]


class Ref(Parent):
    project_id: Id


class Candidate(Ref):
    category: Literal["source", "knowledge", "summary", "memory"]
    parents: list[Parent] = Field(default_factory=list, max_length=12)
    title: str = Field(min_length=1, max_length=120)
    text: str = Field(min_length=1, max_length=20000)
    locator: str = Field(min_length=1, max_length=120)
    effective_date: date = Field(default_factory=date.today)


class Change(Ref):
    action: Literal["approve", "quarantine", "revoke"]


def actor():
    import app as core

    user = core.request_actor.get()
    if not user:
        raise HTTPException(401, "login_required")
    if user["role"] not in ("analyst", "org_admin", "platform_admin"):
        raise HTTPException(403, "forbidden")
    return user


def init(db):
    with lock:
        meta.create_all(db)


@contextmanager
def transaction(write=False):
    import app as core

    actor()
    db = core.current_db()
    init(db)
    with db.begin() as c:
        c.exec_driver_sql("BEGIN IMMEDIATE" if write else "BEGIN")
        yield c


def project(c, pid):
    import app as core

    return (
        c.execute(
            select(projects).filter_by(
                project_id=pid, org=core.request_organization.get()
            )
        )
        .mappings()
        .first()
    )


def owns(c, pid):
    p = project(c, pid)
    return bool(p and p["owner"] == actor()["id"])


def require_owner(c, pid):
    if not owns(c, pid):
        raise HTTPException(404, "not_visible")


def reviewer(p):
    a = actor()
    return (
        p and p["reviewer"] == a["id"] and a["role"] in ("org_admin", "platform_admin")
    )


def encode(x):
    return json.dumps(x, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha(x):
    return hashlib.sha256(x.encode()).hexdigest()


def key(ref):
    return {k: getattr(ref, k) for k in Ref.model_fields}


def find(c, ref):
    return c.execute(select(resources).filter_by(**key(ref))).mappings().first()


def fingerprint(ref, cat, effective, parents, payload):
    return sha(encode([key(ref), cat, effective, parents, payload]))


def reason(c, ref, cache=None, trail=()):
    cache = {} if cache is None else cache
    k = (ref.project_id, ref.kind, ref.resource_id, ref.version)
    if k in trail or len(trail) >= 32:
        return "invalid_chain"
    if k in cache:
        return cache[k]
    row = find(c, ref)
    if not row:
        return "not_visible"
    if row["status"] != "approved":
        return (
            row["status"]
            if row["status"] in ("candidate", "quarantined", "superseded", "revoked")
            else "invalid_state"
        )
    code = validate(c, ref, row, cache, trail + (k,))
    cache[k] = code
    return code


def validate(c, ref, row, cache, trail):
    if (
        fingerprint(
            ref, row["category"], row["effective"], row["parents"], row["payload"]
        )
        != row["digest"]
    ):
        return "integrity"
    if row["effective"] > date.today().isoformat():
        return "not_effective"
    for link in json.loads(row["parents"]):
        if reason(c, Ref(project_id=ref.project_id, **link), cache, trail) != "ok":
            return "dependency_invalid"
    return "ok"


def log(c, seq, action):
    import app as core

    c.execute(
        events.insert().values(
            resource=seq, action=action, actor=actor()["id"], created=core.now()
        )
    )


def create(c, ref, cat, parents, data, effective):
    require_owner(c, ref.project_id)
    if (cat == "source") != (not parents) or (cat == "memory") != (
        ref.kind == "memory"
    ):
        raise HTTPException(422, "invalid_lineage")
    if len({(p.kind, p.resource_id, p.version) for p in parents}) != len(parents):
        raise HTTPException(422, "duplicate_parent")
    if find(c, ref):
        raise HTTPException(409, "immutable_version")
    for parent in parents:
        if ref.kind == "rag" and parent.kind != "rag":
            raise HTTPException(422, "private_memory")
        if parent.kind == ref.kind and parent.resource_id == ref.resource_id:
            raise HTTPException(409, "self_dependency")
        if reason(c, Ref(project_id=ref.project_id, **parent.model_dump())) != "ok":
            raise HTTPException(409, "dependency_invalid")
    links = encode([p.model_dump() for p in parents])
    raw = encode(data)
    state = (
        "quarantined"
        if any(x.get("requires_review") for x in data["chunks"])
        else "candidate"
    )
    seq = c.execute(
        resources.insert().values(
            **key(ref),
            category=cat,
            parents=links,
            payload=raw,
            effective=effective,
            digest=fingerprint(ref, cat, effective, links, raw),
            status=state,
        )
    ).inserted_primary_key[0]
    log(c, seq, state)
    return {**key(ref), "status": state}


def submit(body):
    if not body.text.strip() or not body.title.strip() or not body.locator.strip():
        raise HTTPException(422, "empty")
    chunk = {
        "title": body.title,
        "text": body.text,
        "locator": body.locator,
        "content_sha256": sha(body.text),
    }
    with transaction(True) as c:
        return create(
            c,
            body,
            body.category,
            body.parents,
            {"chunks": [chunk]},
            body.effective_date.isoformat(),
        )


def upload(ref, chunks, raw, effective):
    sid = "g-" + sha(encode(key(ref)))
    data = {"chunks": chunks, "source_id": sid, "file": base64.b64encode(raw).decode()}
    with transaction(True) as c:
        result = create(c, ref, "source", [], data, effective)
    return {
        **result,
        "source_id": sid,
        "chunks": len(chunks),
        "source_sha256": hashlib.sha256(raw).hexdigest(),
    }


def original(pid, sid):
    with transaction() as c:
        require_owner(c, pid)
        for rid, version in c.execute(
            select(resources.c.resource_id, resources.c.version).filter_by(
                project_id=pid, category="source", status="approved"
            )
        ):
            ref = Ref(project_id=pid, resource_id=rid, version=version, kind="rag")
            if "g-" + sha(encode(key(ref))) == sid and reason(c, ref) == "ok":
                data = json.loads(find(c, ref)["payload"])
                if data.get("source_id") == sid:
                    return base64.b64decode(data["file"])
    raise HTTPException(404, "not_visible")


def transition(c, ref, action):
    p = project(c, ref.project_id)
    if not reviewer(p) and not (action == "revoke" and owns(c, ref.project_id)):
        raise HTTPException(403, "forbidden")
    row = find(c, ref)
    if not row:
        raise HTTPException(404, "not_visible")
    status = row["status"]
    target = {"approve": "approved", "quarantine": "quarantined", "revoke": "revoked"}[
        action
    ]
    if status == target:
        return {**key(ref), "status": target}
    if status in ("revoked", "superseded") or (
        status == "quarantined" and action != "revoke"
    ):
        raise HTTPException(409, "terminal")
    if action == "approve":
        k = (ref.project_id, ref.kind, ref.resource_id, ref.version)
        if status != "candidate" or validate(c, ref, row, {}, (k,)) != "ok":
            raise HTTPException(409, "not_eligible")
        previous = c.execute(
            select(resources.c.seq, resources.c.status, resources.c.category).filter_by(
                project_id=ref.project_id, kind=ref.kind, resource_id=ref.resource_id
            )
        ).all()
        if any(n > row["seq"] or cat != row["category"] for n, _, cat in previous):
            raise HTTPException(409, "version_conflict")
        for seq, old, _ in previous:
            if old == "approved":
                c.execute(
                    resources.update()
                    .where(resources.c.seq == seq)
                    .values(status="superseded")
                )
                log(c, seq, "superseded")
    c.execute(
        resources.update().where(resources.c.seq == row["seq"]).values(status=target)
    )
    log(c, row["seq"], target)
    return {**key(ref), "status": target}


def visible(c, pid):
    from knowledge_vectors import vector

    if not owns(c, pid):
        return []
    docs = []
    cache = {}
    query = select(resources.c.resource_id, resources.c.version).filter_by(
        project_id=pid, kind="rag", status="approved"
    )
    for rid, version in c.execute(query):
        ref = Ref(project_id=pid, resource_id=rid, version=version, kind="rag")
        if reason(c, ref, cache) != "ok":
            continue
        row = find(c, ref)
        data = json.loads(row["payload"])
        for index, item in enumerate(data["chunks"]):
            chunk = {
                **item,
                "version": version,
                "effective_date": row["effective"],
                "governed": key(ref),
                "id": sha(encode([key(ref), index])),
                "vector": vector(item["text"]),
            }
            if data.get("source_id"):
                chunk["source_id"] = data["source_id"]
            docs.append(chunk)
            if len(docs) > 100:
                raise HTTPException(409, "project_index_limit")
    return docs


def search_docs(pid):
    with transaction() as c:
        return visible(c, pid)


def recheck(pid, items, matches):
    """Do not hold a database transaction during potentially slow ranking."""
    if pid is None or not matches:
        return matches
    refs = {d["id"]: d["governed"] for d in items}
    with transaction() as c:
        if not owns(c, pid):
            return []
        cache = {}
        return [
            m
            for m in matches
            if m.get("id") in refs and reason(c, Ref(**refs[m["id"]]), cache) == "ok"
        ]


def install(app):
    import app as core

    @app.post("/api/v1/governance/projects", status_code=201)
    def register(body: Project):
        import identity

        a = actor()
        org = core.request_organization.get()
        with identity.ctl().connect() as ctrl:
            valid = ctrl.execute(
                select(identity.users.c.id)
                .filter_by(id=body.reviewer_id, organization_id=org, enabled=True)
                .where(identity.users.c.role.in_(["org_admin", "platform_admin"]))
            ).scalar()
        if not valid or valid == a["id"]:
            raise HTTPException(422, "independent_reviewer_required")
        with transaction(True) as c:
            if project(c, body.project_id):
                raise HTTPException(409, "project_exists")
            c.execute(
                projects.insert().values(
                    project_id=body.project_id, owner=a["id"], org=org, reviewer=valid
                )
            )
        return {"project_id": body.project_id}

    @app.post("/api/v1/governance/resources", status_code=201)
    def candidate(body: Candidate):
        return submit(body)

    @app.post("/api/v1/governance/transition")
    def update(body: Change):
        with transaction(True) as c:
            return transition(c, body, body.action)

    @app.post("/api/v1/governance/check")
    def check(body: Ref):
        with transaction() as c:
            code = reason(c, body) if owns(c, body.project_id) else "not_visible"
            return {**key(body), "allowed": code == "ok", "reason": code}

    @app.post("/api/v1/governance/review")
    def review(body: Ref):
        with transaction() as c:
            if not reviewer(project(c, body.project_id)):
                raise HTTPException(403, "forbidden")
            row = find(c, body)
            if (
                not row
                or row["status"] != "candidate"
                or validate(c, body, row, {}, ()) != "ok"
            ):
                raise HTTPException(404, "not_visible")
            return {
                **key(body),
                "parents": json.loads(row["parents"]),
                "category": row["category"],
                "chunks": json.loads(row["payload"])["chunks"],
            }

    @app.post("/api/v1/governance/read")
    def get(body: Ref):
        with transaction() as c:
            require_owner(c, body.project_id)
            if reason(c, body) != "ok":
                raise HTTPException(404, "not_visible")
            return {
                **key(body),
                "chunks": json.loads(find(c, body)["payload"])["chunks"],
            }
