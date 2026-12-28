"""Synthetic, paired regression benchmark. Labels are not used by the matcher."""
from pathlib import Path
import json
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from infrastructure.ai_data import check_split


def score(pairs):
    counts = dict(tp=0,fn=0,tn=0,fp=0)
    for label,left,right in pairs:
        seen = {}
        check_split(left,"train",seen)
        try:
            check_split(right,"test",seen)
            hit = False
        except ValueError:
            hit = True
        counts[{(True,True):"tp",(True,False):"fn",(False,True):"fp",(False,False):"tn"}[bool(label),hit]] += 1
    return counts


if __name__=="__main__":
    print(score(json.loads(Path(__file__).with_name("ai_split_pairs.json").read_text(encoding="utf8"))))
