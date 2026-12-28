"""Prepare and score a local independent human review of writing-platform question pairs."""
import argparse
from collections import Counter
from difflib import SequenceMatcher
from hashlib import sha256
from itertools import combinations
import json
import math
from pathlib import Path
from random import Random

from ai_data import ROOT, canonical, matches, normalized

BASE=ROOT/"work/ai-data/writing-review"


def digest(value):
    return sha256(canonical(value).encode()).hexdigest()


def prepare(source):
    questions={}
    for name,field in (("cases.v1.json","cases"),("bilibili-passage-judgments.v1.json","queries")):
        items=json.loads((source/name).read_text(encoding="utf-8-sig"))[field]
        for i,row in enumerate(items):
            text=row["input"]["instruction"] if field=="cases" else row["query"]
            questions.setdefault(text,{"text":text,"source":name,"id":row.get("id",str(i+1))})
    all_pairs=list(combinations(questions.values(),2))
    # Mix candidates with similar wording and a reproducible sample of the remainder.
    ranked=sorted(all_pairs,key=lambda ab:-SequenceMatcher(None,ab[0]["text"],ab[1]["text"]).ratio())
    rng=Random(914)
    chosen=ranked[:15]+rng.sample(ranked[15:],min(15,len(ranked[15:])))
    rng.shuffle(chosen)
    pairs=[]
    for a,b in chosen:
        label="same" if matches(normalized(a["text"]),normalized(b["text"])) else "different"
        pairs.append(dict(id=digest([a,b]),a=a,b=b,model=label))
    manifest=dict(provenance="论文平台项目用例与检索提示；没有真实用户会话或人工真值",pairs=pairs)
    batch=digest(manifest)
    directory=BASE/batch[:16]
    directory.mkdir(parents=True,exist_ok=True)
    (directory/"manifest.json").write_text(canonical(manifest),encoding="utf8")
    template=Path(__file__).with_name("ai_pair_assessment.html").read_text(encoding="utf8")
    for role in ("gold","operator"):
        items=[dict(id=r["id"],a=r["a"]["text"],b=r["b"]["text"],
                    **({"model":r["model"]} if role=="operator" else {})) for r in pairs]
        if role=="operator":
            Random(172).shuffle(items)
        payload=canonical(dict(role=role,batch=batch,items=items)).replace("<","\\u003c")
        (directory/(role+".html")).write_text(template.replace("__DATA__",payload),encoding="utf8")
    print(directory)


def score(manifest,gold,op):
    expected=digest(manifest)
    ids={p["id"] for p in manifest["pairs"]}
    if gold["reviewer"].strip().casefold()==op["reviewer"].strip().casefold():
        raise ValueError("two independent reviewers required")
    maps=[]
    for item,role in ((gold,"gold"),(op,"operator")):
        entries=item["entries"]
        rows={r["id"]:r for r in entries}
        if (not item["reviewer"].strip() or item["role"]!=role or item["batch"]!=expected or
                len(rows)!=len(entries) or set(rows)!=ids):
            raise ValueError("incomplete, duplicated or mismatched assessment")
        for r in entries:
            if (r["label"] not in {"same","different","uncertain"} or
                    not isinstance(r["seconds"],(int,float)) or not math.isfinite(r["seconds"]) or r["seconds"]<=0):
                raise ValueError("invalid label or duration")
        maps.append(rows)
    truth,reviewed=maps
    stats={k:Counter(tp=0,fp=0,tn=0,fn=0) for k in ("model","reviewed")}
    excluded=0
    for p in manifest["pairs"]:
        key=p["id"]
        y=truth[key]["label"]
        if "uncertain" in (y,reviewed[key]["label"]):
            excluded+=1
            continue
        for name,pred in (("model",p["model"]),("reviewed",reviewed[key]["label"])):
            stat={("same","same"):"tp",("same","different"):"fn",("different","same"):"fp",("different","different"):"tn"}[y,pred]
            stats[name][stat]+=1
    for counts in stats.values():
        for rate,num,other in (("recall","tp","fn"),("false_positive_rate","fp","tn")):
            n=counts[num]+counts[other]
            counts[rate]=counts[num]/n if n else None
    return dict(batch=expected,total=len(ids),excluded_uncertain=excluded,paired_metrics=stats,
                operator_minutes_per_100_pairs=sum(r["seconds"] for r in reviewed.values())/60*100/len(ids))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    commands=parser.add_subparsers(dest="command",required=True)
    build=commands.add_parser("prepare")
    build.add_argument("--source",type=Path,default=Path("E:/Codex/评测中台/benchmarks/yanxu"))
    assess=commands.add_parser("score")
    assess.add_argument("files",type=Path,nargs=3,metavar="JSON")
    args=parser.parse_args()
    if args.command=="prepare":
        prepare(args.source)
    else:
        print(json.dumps(score(*(json.loads(p.read_text(encoding="utf-8-sig")) for p in args.files)),indent=2))
