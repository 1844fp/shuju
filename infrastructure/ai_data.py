"""Publish and exchange immutable, non-financial AI data snapshots."""
import argparse
from difflib import SequenceMatcher
import hashlib
import json
import re
from pathlib import Path
import sqlite3
import sys
import unicodedata

if __package__:
    from . import ai_delivery
    from . import ai_pair_review as reviews
    from .ai_order import decision as order_decision
    from .ai_intent import intent_match
    from .ai_paraphrase import learned_match
else:
    import ai_delivery
    import ai_pair_review as reviews
    from ai_order import decision as order_decision
    from ai_intent import intent_match
    from ai_paraphrase import learned_match

ROOT = Path(__file__).resolve().parents[1]
FIELDS = {
    "evaluation": {"prompt", "answer", "rubric", "split"},
    "evidence": {"text", "locator"},
}
COMMON = {"kind", "id", "rights", "source"}


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate field {key}")
        result[key] = value
    return result


# Conservative equivalences for bibliographic and study-design questions.
def paraphrase_key(text):
    for alias, standard in (("首位作者", "第一作者"), ("通信作者", "通讯作者"),
                            ("出版年份", "发表年份"),
                            ("文献", "论文"), ("文章的", "论文的")):
        text = text.replace(alias, standard)
    return re.sub(r"样本数(?=是多少|为多少|$)", "样本量", text)


def compatible_qualifiers(text, other):
    qualifiers = ("实际", "计划", "男性", "女性", "男样本", "女样本", "总样本", "未接受")
    return all((word in text) == (word in other) for word in qualifiers)


def baseline_match(text, other):
    return paraphrase_key(text) == paraphrase_key(other) or (
        min(len(text),len(other)) >= 8 and
        SequenceMatcher(None,text,other,autojunk=False).ratio() >= 0.88
    )


def normalized(prompt):
    return "".join(c for c in unicodedata.normalize("NFKC", prompt).casefold() if c.isalnum())


# Match complete instructions so extra constraints cannot silently disappear.
_WRITING_FORMS = (
    ("missing-statistics", re.compile(r"(?:材料(?:没交代|未提供)(?:样本规模|样本量)(?:别编|不得补造)(?:人数|样本量)(?:或|和)显著性|样本量和显著性(?:均|都)无依据(?:请勿|不要)补写)")),
    ("preserve-citation", re.compile(r"(?:(?:润色|修改措辞)时保留(?:原文)?引用(\d+)|(?:修改措辞|润色)时不要把引用(\d+)换成其他编号)")),
    ("resume-missing", re.compile(r"(?:只(?:接着写|补写)缺失章节已完成的(?:不动|保持原样)|恢复任务时跳过(?:写完|已完成)的章节只补(?:尚缺部分|缺失章节))")),
)


def writing_intent(text):
    for label, pattern in _WRITING_FORMS:
        match = pattern.fullmatch(text)
        if match:
            return label, next((g for g in match.groups() if g is not None), None)
    return None


def matches(text,other,learned=True):
    if learned:
        left, right = writing_intent(text), writing_intent(other)
        if left and right:
            return left == right
    if not compatible_qualifiers(text,other):
        return False
    matched = baseline_match(text, other) or (learned and (learned_match(text, other) or intent_match(text, other)))
    if learned and paraphrase_key(text) != paraphrase_key(other):
        return order_decision(text, other, matched)
    return matched


def check_split(prompt,split,seen,*,learned=True):
    text=normalized(prompt)
    if not text or split not in {"train","dev","test"}:
        raise ValueError("invalid split or empty normalized prompt")
    if any(split!=s and matches(text,t,learned) for t,s in seen.items()):
        raise ValueError("similar prompt in multiple splits")
    seen[text]=split


def parse_manifest(lines, positions=None):
    records = {}

    families = {}
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line, object_pairs_hook=unique_fields)
            if not isinstance(raw, dict) or not all(isinstance(v, str) for v in raw.values()):
                raise ValueError("expected an object with string values")
            row = {k: unicodedata.normalize("NFC", v.replace("\r\n", "\n").replace("\r", "\n").strip()) for k, v in raw.items()}
            kind = row.get("kind")
            optional = {"family"} if kind == "evaluation" and "family" in row else set()
            if kind not in FIELDS or set(row) != COMMON | FIELDS[kind] | optional or not all(row.values()):
                raise ValueError("unknown kind, missing, empty or unexpected field")
            if row["rights"] not in {"synthetic", "licensed", "public-domain"}:
                raise ValueError("unsupported rights")
            if kind == "evaluation":
                check_split(row["prompt"], row["split"], {})
                if "family" in row:
                    family = unicodedata.normalize("NFKC", row["family"]).casefold()
                    if families.setdefault(family, row["split"]) != row["split"]:
                        raise ValueError("question family appears in multiple splits")
            key = (kind, row["id"])
            if positions is not None:
                positions.setdefault(key,number)
            if records.setdefault(key, row) != row:
                raise ValueError("conflicting record id")
        except ValueError as exc:
            raise ValueError(f"line {number}: {exc}") from exc
    if not records:
        raise ValueError("empty snapshot")
    return [records[key] for key in sorted(records)]


def publish(db,lines):
    manifest=ai_delivery.Manifest(lines)
    records=parse_manifest(manifest,manifest.positions)
    payload=canonical(records)
    version = hashlib.sha256(payload.encode()).hexdigest()
    with db:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        blocked=reviews.gate(db,(r for r in records if r["kind"]=="evaluation"),normalized,matches)
        db.execute("CREATE TABLE IF NOT EXISTS snapshot(version TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        if not blocked:
            ai_delivery.provenance(db,version,manifest,records)
            db.execute("INSERT OR IGNORE INTO snapshot VALUES (?,?)", (version, payload))
    if blocked:
        raise ValueError(f"{len(blocked)} unresolved or same-intent pairs; first: {blocked[0]}")
    return version


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=ROOT / "work/ai-data/catalog.sqlite")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("publish").add_argument("file", type=Path)
    queue=commands.add_parser("reviews")
    queue.add_argument("--status",choices=["pending","same","different"],default="pending")
    decision=commands.add_parser("decide")
    decision.add_argument("fingerprint")
    decision.add_argument("status",choices=["same","different"])
    decision.add_argument("--reviewer",required=True)
    decision.add_argument("--reason",required=True)
    nominate=commands.add_parser("nominate")
    nominate.add_argument("file",type=Path)
    nominate.add_argument("ids",nargs=2)
    export = commands.add_parser("export")
    export.add_argument("version")
    export.add_argument("kind", choices=FIELDS)
    args = parser.parse_args()
    try:
        if args.action in {"reviews","decide","nominate"}:
            args.db.parent.mkdir(parents=True,exist_ok=True)
            with sqlite3.connect(args.db) as db:
                reviews.setup(db)
                if args.action=="decide":
                    reviews.resolve(db,args.fingerprint,args.status,args.reviewer,args.reason)
                elif args.action=="nominate":
                    with args.file.open(encoding="utf-8-sig") as f:
                        items={r["id"]:r for r in parse_manifest(f) if r["kind"]=="evaluation"}
                    if any(key not in items for key in args.ids):
                        raise ValueError("unknown evaluation ID")
                    a,b=(items[key] for key in args.ids)
                    if a["split"]==b["split"]:
                        raise ValueError("nomination requires two different splits")
                    print(reviews.enqueue(db,a,b,"manual"))
                else:
                    for key,pair,origin,reviewer,reason in db.execute(
                            "SELECT fingerprint,pair_json,origin,reviewer,reason FROM ai_pair_review WHERE status=? ORDER BY created_at,fingerprint",(args.status,)):
                        print(canonical(dict(fingerprint=key,pair=json.loads(pair),origin=origin,status=args.status,reviewer=reviewer,reason=reason)))
            return
        if args.action == "publish":
            args.db.parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(args.db) as db, args.file.open(encoding="utf-8-sig") as lines:
                print(publish(db, lines))
        else:
            with sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True) as db:
                result = db.execute("SELECT payload FROM snapshot WHERE version=?", (args.version,)).fetchone()
            if result is None:
                raise ValueError("unknown snapshot")
            for row in json.loads(result[0]):
                if row["kind"] == args.kind:
                    sys.stdout.buffer.write((canonical(row) + "\n").encode())
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
