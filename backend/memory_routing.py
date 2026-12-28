"""Resolve a bounded, private transcript. Never call write tools from text."""

import json
import re
import unicodedata

FIELDS = {
    "application_id": r"报名(?:单)?(?:编号|号码|号)|申报(?:编号|单号)",
    "order_id": r"(?:订单|交易单)(?:编号|号码|号)",
}
BOUNDARY = re.compile(
    r"(?:另|其[他它]|别|不同|隔壁|跨|上个|上一个|换个|上一|其他人)[^，。？]{0,5}(?:项目|会话|对话|店|账号|用户|组织|租户)|别人|他人"
)
MUTATE = re.compile("保存|收藏|删除|忘记|设置偏好|付款|写入|覆盖|清除|移除")
GENERAL = re.compile(
    "如何|怎么(?:办|改|生成|查|填|获取|找)|在哪|哪里|哪[个些]页面|格式|几位|区别|有没有要求|有要求|可以|能否|需要|规则|条件|教程|流程|办理"
)
FIRST = re.compile(
    r"首条|首句|开场|开头|最初|起初|刚来|最先|最早|最开始|一开始|第一次|第一[句条]|刚进来|进入聊天"
)
MEMORY = re.compile(
    r"原话|原文|复述|回忆|重复|回看|回顾|重发|回查|回放|说了|问了|发[的过我]|找回|提问|消息|问题|问的|说的|我问|我说|怎么说|再念|写了|是啥|念一下|照抄|原封不动|怎么问|咨询了|再发|再贴"
)
REVISION = re.compile(r"更正|改[为成]|换成|修正|纠正|以.{0,18}为准|填错|有误")
REVOKED = re.compile(r"作废|撤销|无效|不要用|别用")
MAX_HISTORY = 256


def normalize(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def entity_values(text, field):
    """Only accept explicit assignments and bounded, identifier-like values."""
    value = unicodedata.normalize("NFKC", text).strip()
    found = []
    if "{" in value and value.endswith("}"):
        try:
            obj = json.loads(value[value.index("{") :])
        except ValueError:
            obj = None
        if isinstance(obj, dict) and field in obj:
            found.append(str(obj[field]))
    pattern = rf"(?:{FIELDS[field]})\s*(?:是|为|改为|改成|[:=])?\s*([a-zA-Z0-9_-]{{4,64}})(?![a-zA-Z0-9_-])"
    found.extend(re.findall(pattern, value))
    return [
        s
        for s in found
        if re.fullmatch(r"[A-Za-z0-9_-]{4,64}", s) and re.search("[0-9]", s)
    ]


def entity_position(q, field, rows):
    history = []
    active = {}
    for seq, text in reversed(rows):
        values = entity_values(text, field)
        if len(set(values)) > 1:
            return None
        if REVOKED.search(text) and (values or re.search(FIELDS[field], text)):
            if values:
                for val in values:
                    active.pop(val, None)
            else:
                active.clear()
            continue
        if not values:
            if (
                re.search("已填错|填错了|已更正|不再有效", text)
                and re.search(FIELDS[field], text)
                and not re.search("怎么|[?？]", text)
            ):
                active.clear()
            continue
        if re.search(r"示例|比如|例如|假设|[?？]|是不是|可能是", text):
            continue
        val = values[0]
        correction = bool(REVISION.search(text))
        if correction:
            active.clear()
        history.append((seq, val, correction))
        active[val] = seq
    if not history:
        return None
    if re.search(
        r"(?:更正|修正|改|修改|纠正)(?:以|之)?前|旧|原来|最初|最早|第一[回次个]|填错|写错|输错|报错的|被替换|老(?:报名|订单|申报|交易)",
        q,
    ):
        if re.search("最初|最早|第一", q):
            return history[0][0]
        for i in range(len(history) - 1, 0, -1):
            if history[i][2]:
                return history[i - 1][0]
        return None
    if not active:
        return None
    ordinal = re.search(r"第([一二三四五六七八九十]|[0-9]{1,4})个", q)
    if ordinal:
        num = ordinal[1]
        index = int(num) if num.isdecimal() else "一二三四五六七八九十".index(num) + 1
        entries = list(active.values())
        return entries[index - 1] if 0 < index <= len(entries) else None
    if re.search("最后|最晚|最新|最近|最终", q):
        return max(active.values())
    if len(active) == 1:
        return next(iter(active.values()))
    return None


def resolve(conn, history, table, question):
    """Return an action, or None to defer to existing document and context routing."""
    q = normalize(question)
    if q == "回顾会话":
        return "context", None
    if MUTATE.search(q) or BOUNDARY.search(q):
        return "clarify", None
    fields = [k for k, v in FIELDS.items() if re.search(v, q)]
    if (
        not fields
        and re.search("运单号|快递号|快递单号|单号|编号", q)
        and re.search("我的|我之|之前|刚才|复述|原文|原话|发的", q)
    ):
        return "clarify", None
    # No implicit scope change. Do not substitute this project's ID when a
    # requester names a project, tenant or account we cannot uniquely verify.
    if (fields or MEMORY.search(q)) and re.search(
        r"项目|会话|账号|租户|组织|店铺|店里|店的", q
    ):
        scope_free = re.sub(r"(?:本|这个|当前)(?:项目|会话|账号|租户|组织)", "", q)
        if re.search(
            r"项目|会话|账号|租户|组织|店铺|店里|店的", scope_free
        ) and not GENERAL.search(q):
            return "clarify", None
    if fields and GENERAL.search(q):
        return "search", None
    if len(fields) > 1:
        return "clarify", None
    if fields:
        if entity_values(question, fields[0]) and not MEMORY.search(q):
            return "search", None
        if not re.search(
            r"我|再贴|再发|第.+个|原文|原话|回查|找|刚才|刚刚|以.{0,8}为准|最后|最近|上面|上文|前|旧|更正|复述|那|最|改|目前|第一次|第一回|发过|说过",
            q,
        ):
            return None
        query = history.where(table.c.tool == "search").with_only_columns(
            table.c.sequence, table.c.question
        )
        rows = conn.execute(
            query.order_by(table.c.sequence.desc()).limit(MAX_HISTORY + 1)
        ).all()
        if len(rows) > MAX_HISTORY:
            return "clarify", None
        pos = entity_position(q, fields[0], rows)
        return ("original", pos) if pos else ("clarify", None)
    if "篇" in q or GENERAL.search(q):
        return None
    if re.search("条款|条规|条政策|条要求|条数据|条记录|条规则|篇文章|哪一条", q):
        return None
    indices = re.findall(r"(倒数)?第([一二三四五六七八九十]|\d{1,6})(?:条|句)", q)
    if len(indices) > 1:
        return "clarify", None
    if FIRST.search(q) and re.search(r"(?:之|以)?后(?:的|面|一|那|第)|下一[条句]", q):
        if re.search(
            r"(?:开场|开头|首句|首条|第一条|第一句)(?:之后|后面|后)(?:的)?(?:那|一)[条句]|(?:首句|首条|第一条|第一句)的?下一[条句]",
            q,
        ):
            return "original", 2
        return "clarify", None
    if indices and MEMORY.search(q):
        reverse, num = indices[0]
        pos = int(num) if num.isdecimal() else "一二三四五六七八九十".index(num) + 1
        if not pos:
            return "clarify", None
        if reverse:
            end = conn.execute(
                history.with_only_columns(table.c.sequence)
                .order_by(table.c.sequence.desc())
                .limit(1)
            ).scalar()
            pos = (end or 0) + 1 - pos
        return ("original", pos) if pos > 0 else ("clarify", None)
    if (
        FIRST.search(q)
        and MEMORY.search(q)
        and re.search("我|原话|原文|复述|回忆|找回|回放|重复|那句|消息|再念", q)
    ):
        return "original", 1
    return None
