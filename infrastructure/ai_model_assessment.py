"""Score two real model judgments without imputing human labels or review time."""
import argparse
from collections import Counter
import json
from pathlib import Path

import hashlib
from json import dumps

def canonical(value):
    return dumps(value,sort_keys=True,ensure_ascii=False,separators=(",",":"))

def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def compare(manifest, first, second):
    keys={r["id"] for r in manifest["pairs"]}
    batch=digest(manifest)
    if not keys or len(keys)!=len(manifest["pairs"]):
        raise ValueError("empty batch or duplicate ID")
    if not first["model"] or not second["model"] or first["model"]==second["model"]:
        raise ValueError("two different model identifiers required")
    for result in (first,second):
        if result["batch"]!=batch or set(result["labels"])!=keys:
            raise ValueError("review batch or coverage mismatch")
        if set(result["labels"].values())-{"same","different","uncertain"}:
            raise ValueError("invalid verdict")
    agreement=0
    disagreements=[]
    counts={name:Counter(tp=0,tn=0,fp=0,fn=0) for name in ("matcher","second_model")}
    for r in manifest["pairs"]:
        key=r["id"]
        gold=first["labels"][key]
        second_label=second["labels"][key]
        if gold==second_label:
            agreement+=1
        else:
            disagreements.append(key)
        for name,label in (("matcher",r["model"]),("second_model",second_label)):
            if "uncertain" not in (label,gold):
                stat={("same","same"):"tp",("different","different"):"tn",("same","different"):"fn",("different","same"):"fp"}[gold,label]
                counts[name][stat]+=1
    for item in counts.values():
        for name,num,other in (("recall","tp","fn"),("false_positive_rate","fp","tn")):
            den=item[num]+item[other]
            item[name]=item[num]/den if den else None
    return dict(batch=batch,reference_model=first["model"],second_model=second["model"],total=len(keys),
                agreement_count=agreement,disagreement_ids=disagreements,relative_to_reference_model=counts)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("files",nargs=3,type=Path)
    args=parser.parse_args()
    print(canonical(compare(*(json.loads(p.read_text(encoding="utf8")) for p in args.files))))
