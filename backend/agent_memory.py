"""Private writing memory. Tenant and principal come exclusively from identity middleware."""

import hashlib
import json
import re
from threading import RLock
from typing import Literal

import app as core
import knowledge_governance as governance
import memory_routing
from fastapi import HTTPException
from knowledge_vectors import (
    docs,
    effective_documents,
    rank_documents,
)
from knowledge_vectors import meta as knowledge_meta
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Column, Index, Integer, MetaData, String, Table, Text, select

meta = MetaData()
schema_lock = RLock()


def owner_columns():
    return [
        Column(key, String, primary_key=True) for key in ("org", "owner", "project")
    ]


turns = Table(
    "agent_memory_turn",
    meta,
    *owner_columns(),
    Column("session", String, primary_key=True),
    Column("request_id", String, primary_key=True),
    Column("sequence", Integer, nullable=False),
    Column("fingerprint", String, nullable=False),
    Column("question", Text, nullable=False),
    Column("tool", String, nullable=False),
    Column("receipt", Text, nullable=False),
    Column("created", String, nullable=False),
)
Index(
    "agent_memory_sequence",
    turns.c.org,
    turns.c.owner,
    turns.c.project,
    turns.c.session,
    turns.c.sequence,
    unique=True,
)
Index(
    "agent_memory_by_tool",
    turns.c.org,
    turns.c.owner,
    turns.c.project,
    turns.c.session,
    turns.c.tool,
    turns.c.sequence,
)
state = Table(
    "agent_memory_item",
    meta,
    *owner_columns(),
    Column("kind", String, primary_key=True),
    Column("name", String, primary_key=True),
    Column("value", Text, nullable=False),
    Column("updated", String, nullable=False),
)

Tool = Literal[
    "auto",
    "search",
    "select",
    "save",
    "recall",
    "original",
    "context",
    "preference",
    "feedback",
    "forget",
    "lessons",
]
TOOLS = {
    "search": "按问题搜索组织授权知识库并冻结候选顺序",
    "select": "按上次结果的序号读取当前有效证据",
    "save": "为选中的证据保存项目内别名",
    "recall": "按项目别名重新核验来源并取回证据",
    "original": "按消息序号回查原文",
    "context": "获取有字节上限的会话索引",
    "preference": "设置项目内返回条数",
    "feedback": "将评价绑定到本会话的既有步骤",
    "lessons": "按步骤回顾会话内最新评价和待复查的工具",
    "forget": "移除项目别名",
}
WRITES = {"save", "preference", "feedback", "forget"}


class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project: str = Field(pattern=r"^[\w.:-]{1,128}$")
    session: str = Field(pattern=r"^[\w-]{1,80}$")
    request_id: str = Field(pattern=r"^[\w-]{1,96}$")
    question: str = Field(min_length=1, max_length=2000)
    tool: Tool = "auto"
    search_sequence: int | None = Field(None, ge=1)
    position: int | None = Field(None, ge=1, le=1000000)
    alias: str | None = Field(None, min_length=1, max_length=120)
    limit: int | None = Field(None, ge=1, le=10)
    budget_bytes: int = Field(2048, ge=256, le=8192)
    feedback: Literal["useful", "incorrect", "stale"] | None = None


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def scope(project):
    actor = core.request_actor.get()
    if not actor:
        raise HTTPException(401, "请登录后使用个人项目记忆")
    if actor["role"] not in {"analyst", "org_admin", "platform_admin"}:
        raise HTTPException(403, "当前角色无权操作记忆")
    return {
        "org": core.request_organization.get(),
        "owner": actor["id"],
        "project": project,
    }


def choose(body):
    if body.tool != "auto":
        return body.tool, body.position
    question = body.question.strip()
    if re.fullmatch(
        r"(?:我)?(?:最初|第一次|第一句|最开始)(?:问了什么|说了什么|的原话是什么|问的是什么)[？?]?",
        question,
    ):
        return "original", 1
    if question in ("回顾会话", "总结对话", "查看上下文"):
        return "context", None
    if question in ("查看评价", "复盘反馈"):
        return "lessons", None
    if re.search(r"保存|收藏|删除|忘记|设置偏好|付款|写入|覆盖|清除|移除", question):
        return "clarify", None
    if len(re.findall(r"第[一二三四五六七八九十0-9]+篇", question)) > 1:
        return "clarify", None
    ordinal = re.search(r"第([一二三四五六七八九十]|[1-9][0-9]?)篇", question)
    if ordinal:
        token = ordinal[1]
        return "select", int(
            token
        ) if token.isdigit() else "一二三四五六七八九十".index(token) + 1
    if re.fullmatch(
        r"(?:打开|展开|查看|继续看)?(?:这篇|那篇)(?:文章|文献)?(?:的)?(?:原文|内容|来源)?[？?。]?",
        question,
    ):
        return "select", None
    if re.search(r"这篇|那篇|刚才|上次|第一句|第.+篇", question):
        return "clarify", None
    return "search", None


def card(doc):
    return {
        k: doc[k]
        for k in (
            "id",
            "title",
            "version",
            "effective_date",
            "locator",
            "content_sha256",
            "source_id",
            "source_sha256",
            "governed",
        )
        if k in doc
    }


def current_docs(conn, project):
    if governance.project(conn, project):
        return governance.visible(conn, project)
    items = [json.loads(x) for x in conn.execute(select(docs.c.payload)).scalars()]
    return [
        d
        for d in effective_documents(items)
        if d.get("title") and d.get("content_sha256") and not d.get("requires_review")
    ]


def resolve(conn, reference, project, active=None):
    memory = reference.get("memory")
    if memory:
        ref = governance.Ref(**memory)
        if (
            ref.project_id != project
            or not governance.owns(conn, project)
            or governance.reason(conn, ref) != "ok"
        ):
            return None, "stale_source"
        reference = {k: v for k, v in reference.items() if k != "memory"}
    if active is None:
        active = current_docs(conn, project)
    same_title = [d for d in active if d["title"] == reference["title"]]
    if len({(d["version"], d.get("source_id")) for d in same_title}) > 1:
        return None, "ambiguous_version"
    for d in same_title:
        if (
            card(d) == reference
            and hashlib.sha256(d["text"].encode()).hexdigest()
            == reference["content_sha256"]
        ):
            return d, "ok"
    return None, "stale_source"


def read_item(conn, owner, kind, name):
    row = conn.execute(
        select(state.c.value).filter_by(**owner, kind=kind, name=name)
    ).scalar()
    return json.loads(row) if row else None


def put_item(conn, owner, kind, name, value):
    key = dict(**owner, kind=kind, name=name)
    payload = {"value": encode(value), "updated": core.now()}
    result = conn.execute(state.update().filter_by(**key).values(**payload))
    if not result.rowcount:
        conn.execute(state.insert().values(**key, **payload))


def compact(conn, session, budget):
    query = select(turns.c.sequence, turns.c.question, turns.c.tool).filter_by(
        **session
    )
    index = []
    latest = 0
    for seq, question, tool in conn.execute(
        query.order_by(turns.c.sequence.desc()).limit(100)
    ):
        latest = latest or seq
        item = {
            "sequence": seq,
            "tool": tool,
            "preview": question[:36],
            "truncated": len(question) > 36,
        }
        if len(encode([item] + index).encode()) > budget:
            break
        index.insert(0, item)
    end = index[0]["sequence"] - 1 if index else latest
    return {
        "older_range": [1, end] if end else None,
        "expand_with": "original",
        "index": index,
        "index_bytes": len(encode(index).encode()),
        "budget_bytes": budget,
        "first_available": index[0]["sequence"] if index else None,
    }


def lessons(conn, session):
    query = select(turns.c.receipt).filter_by(**session, tool="feedback")
    latest = {}
    for raw in conn.execute(
        query.order_by(turns.c.sequence.desc()).limit(100)
    ).scalars():
        vote = json.loads(raw)
        target = vote["target"]
        latest.setdefault(
            target,
            {
                "sequence": target,
                "tool": vote["target_tool"],
                "feedback": vote["feedback"],
            },
        )
    return {
        "reviews": list(latest.values()),
        "recheck": [k for k, v in latest.items() if v["feedback"] != "useful"],
    }


def handle(conn, owner, session, body, tool, position):
    history = select(turns).filter_by(**session)
    alias = (body.alias or "").strip()
    project = body.project
    if tool in {"save", "recall", "forget"} and not alias:
        raise HTTPException(422, "需要指定资料别名")
    if tool == "clarify":
        return {"status": "clarify", "reason": "请明确资料序号或操作类型"}
    if tool == "lessons":
        return lessons(conn, session)
    if tool == "context":
        return compact(conn, session, body.budget_bytes)
    if tool in {"original", "feedback"}:
        if not position or (tool == "feedback" and not body.feedback):
            raise HTTPException(422, "需要消息序号，评价操作还须提供反馈值")
        row = (
            conn.execute(history.where(turns.c.sequence == position)).mappings().first()
        )
        if not row:
            return {"status": "clarify", "reason": "本会话没有该消息"}
        if tool == "original":
            return {
                "original": {
                    "sequence": position,
                    "question": row["question"],
                    "created": row["created"],
                }
            }
        put_item(conn, owner, "feedback", f"{body.session}:{position}", body.feedback)
        return {
            "target": position,
            "target_tool": row["tool"],
            "feedback": body.feedback,
        }
    if tool == "preference":
        if not body.limit:
            raise HTTPException(422, "需要指定条数")
        put_item(conn, owner, "preference", "limit", body.limit)
        return {"limit": body.limit}
    if tool == "search":
        limit = body.limit or read_item(conn, owner, "preference", "limit") or 3
        ranked = rank_documents(body.question, current_docs(conn, project), 100)
        candidates = []
        seen = set()
        for d in ranked:
            key = (d["title"], d["version"], d.get("source_id"))
            if key not in seen:
                candidates.append(card(d))
                seen.add(key)
            if len(candidates) == limit:
                break
        return {
            "candidates": candidates,
            "status": "ok" if candidates else "no_evidence",
        }
    if tool == "forget":
        old = read_item(conn, owner, "document", alias)
        if old and old.get("memory"):
            ref = governance.Ref(**old["memory"])
            governance.require_owner(conn, project)
            if ref.project_id != project:
                raise HTTPException(409, "scope_conflict")
            row = governance.find(conn, ref)
            if row and row["status"] not in ("revoked", "superseded"):
                governance.transition(conn, ref, "revoke")
        removed = conn.execute(
            state.delete().filter_by(**owner, kind="document", name=alias)
        ).rowcount
        return {"removed": removed}
    if tool == "recall":
        ref = read_item(conn, owner, "document", alias)
        if not ref:
            return {"status": "clarify", "reason": "本项目没有该别名"}
    elif tool == "select" and position is None and body.tool == "auto":
        previous = (
            conn.execute(history.order_by(turns.c.sequence.desc()).limit(1))
            .mappings()
            .first()
        )
        prior = json.loads(previous["receipt"]) if previous else {}
        ref = prior.get("reference")
        if not ref and len(prior.get("candidates", [])) == 1:
            ref = prior["candidates"][0]
        if not ref or prior.get("status") != "ok":
            return {"status": "clarify", "reason": "请明确是哪一篇文献"}
    elif tool in {"select", "save"}:
        search_history = history.where(turns.c.tool == "search")
        if body.search_sequence is not None:
            search_history = search_history.where(
                turns.c.sequence == body.search_sequence
            )
        last = (
            conn.execute(search_history.order_by(turns.c.sequence.desc()).limit(1))
            .mappings()
            .first()
        )
        candidates = json.loads(last["receipt"])["candidates"] if last else []
        if not position or position > len(candidates):
            return {"status": "clarify", "reason": "请先在本会话检索并指定有效序号"}
        if read_item(conn, owner, "feedback", f"{body.session}:{last['sequence']}") in {
            "incorrect",
            "stale",
        }:
            return {
                "status": "clarify",
                "reason": "上次检索被标为有误或过期，请重新检索",
            }
        ref = candidates[position - 1]
    else:
        raise HTTPException(422, "未知工具")
    _, status = resolve(conn, ref, project)
    if status != "ok":
        return {"status": status, "reason": "请重新检索并确认文档版本"}
    if tool == "save":
        old = read_item(conn, owner, "document", alias)
        if old and {k: v for k, v in old.items() if k != "memory"} != ref:
            raise HTTPException(409, "别名已占用，请先显式移除")
        if ref.get("governed"):
            if old:
                return {"reference": old, "memory": old["memory"]}
            link = governance.Ref(**ref["governed"])
            memory = governance.Ref(
                project_id=project,
                resource_id="bookmark-" + core.uid(),
                version="1",
                kind="memory",
            )
            parent = governance.Parent(**link.model_dump(exclude={"project_id"}))
            data = {
                "chunks": [
                    {
                        "title": "收藏",
                        "text": alias,
                        "locator": ref["locator"],
                        "document_id": ref["id"],
                    }
                ]
            }
            governance.create(
                conn, memory, "memory", [parent], data, ref["effective_date"]
            )
            saved = {**ref, "memory": memory.model_dump()}
            put_item(conn, owner, "document", alias, saved)
            return {"memory": memory.model_dump(), "status": "candidate"}
        put_item(conn, owner, "document", alias, ref)
    return {"reference": ref}


def respond(conn, receipt, replay, project):
    result = dict(receipt, replay=replay)
    if "reference" in result:
        doc, status = resolve(conn, result["reference"], project)
        if not doc:
            if result["reference"].get("governed"):
                result.pop("reference")
            result["status"] = status
        elif result["tool"] in ("recall", "select"):
            result["excerpt"] = doc["text"][:1000]
            result["truncated"] = len(doc["text"]) > 1000
    if replay and "candidates" in result:
        result["historical_order"] = True
        active = current_docs(conn, project)
        result["availability"] = [
            resolve(conn, r, project, active)[1] for r in result["candidates"]
        ]
        result["candidates"] = [
            r if ok == "ok" or not r.get("governed") else {"status": ok}
            for r, ok in zip(result["candidates"], result["availability"])
        ]
    return result


def run_turn(body):
    if not body.question.strip():
        raise HTTPException(422, "问题不能为空")
    owner = scope(body.project)
    fields = {
        "search_sequence",
        "position",
        "alias",
        "limit",
        "feedback",
        "budget_bytes",
    } & body.model_fields_set
    allowed = {
        "auto": {"limit", "budget_bytes"},
        "search": {"limit"},
        "select": {"position", "search_sequence"},
        "save": {"position", "alias", "search_sequence"},
        "recall": {"alias"},
        "original": {"position"},
        "preference": {"limit"},
        "forget": {"alias"},
        "feedback": {"position", "feedback"},
        "context": {"budget_bytes"},
    }
    if fields - allowed.get(body.tool, set()):
        raise HTTPException(422, "当前工具不接受这些参数")
    session = dict(**owner, session=body.session)
    engine = core.current_db()
    with schema_lock:
        meta.create_all(engine)
        knowledge_meta.create_all(engine)
        governance.init(engine)
    fingerprint = hashlib.sha256(encode(body.model_dump()).encode()).hexdigest()
    with engine.begin() as conn:
        # Identity middleware provides a tenant SQLite database.
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        history = select(turns).filter_by(**session)
        old = (
            conn.execute(history.where(turns.c.request_id == body.request_id))
            .mappings()
            .first()
        )
        if old:
            if old["fingerprint"] != fingerprint:
                raise HTTPException(409, "请求编号已用于其他内容")
            return respond(conn, json.loads(old["receipt"]), True, body.project)
        last = (
            conn.execute(history.order_by(turns.c.sequence.desc()).limit(1))
            .mappings()
            .first()
        )
        sequence = last["sequence"] + 1 if last else 1
        resolved = (
            memory_routing.resolve(conn, history, turns, body.question)
            if body.tool == "auto"
            else None
        )
        tool, position = resolved or choose(body)
        if tool in WRITES and body.tool == "auto":
            raise HTTPException(403, "写入需显式选择工具")
        result = handle(conn, owner, session, body, tool, position)
        receipt = dict(
            sequence=sequence,
            tool=tool,
            request_id=body.request_id,
            created=core.now(),
            **result,
        )
        receipt.setdefault("status", "ok")
        conn.execute(
            turns.insert().values(
                **session,
                request_id=body.request_id,
                question=body.question,
                sequence=sequence,
                fingerprint=fingerprint,
                tool=tool,
                receipt=encode(receipt),
                created=receipt["created"],
            )
        )
        return respond(conn, receipt, False, body.project)


def install(app):
    @app.post("/api/v1/analysis/memory/turn")
    def turn(body: Turn):
        return run_turn(body)

    @app.get("/api/v1/analysis/memory/tools")
    def tools():
        scope("")
        return {
            "routing": "explicit_or_rules",
            "tools": [
                {"name": k, "description": v, "explicit": k in WRITES}
                for k, v in TOOLS.items()
            ],
            "schema": Turn.model_json_schema(),
        }
