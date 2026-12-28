"""Subscribe local writing and evaluation sites to the maintained AI manifest."""
import argparse
from contextlib import closing
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

if __package__:
    from . import ai_delivery as delivery
    from .ai_data import ROOT, canonical, publish
    from .ai_exchange import reviewed
    from .ai_publisher import check_publisher
else:
    import ai_delivery as delivery
    from ai_data import ROOT, canonical, publish
    from ai_exchange import reviewed
    from ai_publisher import check_publisher

BASE = ROOT / "work/ai-data"
TITLE = "AI 数据中台 · 订阅资料库"
WRITING = "http://127.0.0.1:8799/api/v2/projects"
EVAL = "http://127.0.0.1:8767/api/v1"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def call(url, body=None, headers=None):
    data = None if body is None else canonical(body).encode()
    req = Request(url, data=data, headers={"Content-Type":"application/json", **(headers or {})})
    opener = build_opener(ProxyHandler({}), NoRedirect()) if url.startswith("http://127.0.0.1:") else build_opener()
    with opener.open(req, timeout=20) as res:
        return json.load(res)


def notice_count(doi):
    if not re.fullmatch(r"10\.\d{4,9}/\S+", doi):
        raise ValueError("invalid DOI")
    root = "https://api.crossref.org/works"
    work = call(root+"/"+quote(doi,safe="/"))["message"]
    if work["DOI"].casefold() != doi.casefold():
        raise ValueError("DOI mismatch")
    notices = call(root+"?"+urlencode({"filter":"updates:"+doi,"rows":0}))["message"]
    return int(notices["total-results"]) + len(work.get("updated-by", []))


def save(name, obj):
    target = BASE/name
    tmp = target.with_suffix(".tmp")
    tmp.write_text(canonical(obj), encoding="utf8")
    os.replace(tmp, target)


def writing_fields(key,item):
    """Map excerpts to the strongest safe level accepted by writing-site/core.mjs."""
    fields = {k:item[k] for k in ("title","text","locator","level","kind")}
    fields.update(source="AI-DATA/"+key)
    if fields["level"] == "excerpt":
        fields["level"] = "abstract"
        fields["locator"] = "【中台摘录，非全文】" + fields["locator"]
    if fields["level"] not in {"abstract","metadata"}:
        raise ValueError("unsafe writing evidence level")
    for name,limit in (("title",300),("locator",200),("source",120),("text",400000)):
        if len(fields[name].encode("utf-16-le")) > 2*limit:
            raise ValueError("writing field would be truncated: "+name)
    return fields


def sync_writing(wanted, state):
    if state is None:
        statepath = BASE/"subscription-state.json"
        state = json.loads(statepath.read_text(encoding="utf8")) if statepath.exists() else {}
        if not isinstance(state,dict) or (statepath.exists() and "project" not in state):
            raise ValueError("unbound project in subscription-state.json")
    if "project" not in state:
        p = call(WRITING, {"profile":{"title":TITLE}})["project"]
        state["project"] = p["id"]
        save("subscription-state.json",state)
    if not re.fullmatch(r"[A-Za-z0-9_-]+",state["project"]):
        raise ValueError("invalid project id")
    url = WRITING+"/"+state["project"]
    prefix = "AI-DATA/"

    def read():
        p = call(url)["project"]
        if p["profile"]["title"] != TITLE:
            raise ValueError("dedicated project renamed; check subscription target")
        managed = [e for e in p["evidence"] if e.get("source","").startswith(prefix)]
        result = {e["source"][len(prefix):]:e for e in managed}
        if len(managed)!=len(result):
            raise ValueError("duplicate managed writing source")
        return result

    actual = read()
    changes = {"added":0, "removed":0, "edited":0}
    for key, old in actual.items():
        if key not in wanted:
            call(url+"/evidence-remove", {"id":old["id"]})
            changes["removed"] += 1
    desired = {key:writing_fields(key,item) for key,item in wanted.items()}
    for key,fields in desired.items():
        old = actual.get(key)
        if not old:
            call(url+"/evidence", {"items":[fields]})
            changes["added"] += 1
        elif any(old.get(k)!=v for k,v in fields.items()):
            call(url+"/evidence-edit", {"id":old["id"],"item":fields})
            changes["edited"] += 1
    found = read()
    if set(found)!=set(wanted) or any(found[k].get(f)!=v for k,item in desired.items() for f,v in item.items()):
        raise ValueError("writing site readback mismatch")
    return dict(project=state["project"], changes=changes, records={k:e["id"] for k,e in found.items()})


def eval_cases(rows):
    return [dict(id=r["id"],input={"instruction":r["prompt"],"synthetic":r["rights"]=="synthetic"},
                 expected={"answer":r["answer"]}, checks=[{"field":"answer","equals":r["answer"]}],
                 tags=[r["split"],r["rubric"],r["source"]],evaluation="yanxu-writing-v1")
            for r in rows if r["kind"]=="evaluation" and r["split"]=="test"]


def sync_eval(rows, version):
    if call(EVAL+"/health").get("service_profile") != "writing":
        raise ValueError("wrong evaluation profile")
    headers = {"X-Project":"ai-data-exchange"}
    cases = eval_cases(rows)
    if not cases:
        return dict(dataset=None, count=0, operation="no-test-cases")
    if len(cases)>500:
        raise ValueError("evaluation dataset exceeds 500 cases")

    def read():
        resources = call(EVAL+"/resources/dataset",headers=headers)
        # Regression and live subsets deliberately inherit the parent's snapshot.
        return [d for d in resources if d["body"]["snapshot"]==version
                and "source_run_id" not in d["body"] and "live_source_dataset" not in d["body"]]

    found = read()
    if not found:
        call(EVAL+"/datasets",dict(name="AI writing QA",snapshot=version,cases=cases),headers)
        found = read()
    defaults = dict(forbidden_actions=[], process_contract=None, data_contract=None)
    if (len(found)!=1 or [defaults | c for c in found[0]["body"]["cases"]] != [defaults | c for c in cases]):
        raise ValueError("evaluation readback mismatch")
    return dict(dataset=found[0]["id"],count=len(cases))


def deliver(db, version, rows, reviews, state):
    wanted, notices, errors = {}, {}, {}
    for row in rows:
        if row["kind"] != "evidence":
            continue
        key = row["id"]
        try:
            items = reviewed([row],reviews,date.today())
            if items:
                check_publisher(reviews[key])
                count = notice_count(reviews[key]["doi"])
                notices[key] = count
                if count == 0:
                    item = items[0]
                    item["locator"] += " | "+reviews[key]["license_url"]
                    wanted[key] = item
        except Exception as exc:
            errors[key] = str(exc)
    tasks = delivery.stage(db, version, {"writing":wanted, "evaluation":eval_cases(rows)})
    for name, action in (("writing",lambda:sync_writing(wanted,state)),("evaluation",lambda:sync_eval(rows,version))):
        try:
            delivery.attempt(db,tasks[name],action)
        except Exception as exc:
            errors[name] = str(exc)
    quality = None
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='ai_release'").fetchone():
        quality = db.execute("SELECT quality FROM ai_release WHERE version=? ORDER BY id DESC LIMIT 1",
                             (version,)).fetchone()
    return dict(checked=datetime.now(timezone.utc).isoformat(),version=version,eligible=list(wanted),
                notices=notices,errors=errors,delivery=delivery.status(db),
                quality=json.loads(quality[0]) if quality else None)


def cycle():
    reviews = json.loads((ROOT/"docs/ai_evidence_reviews.json").read_text(encoding="utf-8-sig"))
    with closing(sqlite3.connect(BASE/"catalog.sqlite")) as db, (ROOT/"docs/ai_exchange.jsonl").open(encoding="utf-8-sig") as f:
        version = publish(db,f)
        rows = json.loads(db.execute("select payload from snapshot where version=?",(version,)).fetchone()[0])
        report = deliver(db,version,rows,reviews,None)
    save("subscription-status.json", report)
    print(canonical(report), flush=True)
    return not report["errors"]


if __name__=="__main__":
    import msvcrt
    cli = argparse.ArgumentParser()
    cli.add_argument("--watch",action="store_true")
    args = cli.parse_args()
    BASE.mkdir(exist_ok=True,parents=True)
    with (BASE/"subscription.lock").open("a+b") as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        while True:
            try:
                success = cycle()
            except Exception as exc:
                save("subscription-status.json",dict(errors={"cycle":str(exc)}))
                success = False
            if not args.watch:
                sys.exit(0 if success else 1)
            time.sleep(3600 if success else 300)
