"""Order-sensitive verification for long, overlapping Chinese questions."""
from collections import Counter
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
import json
import re


def features(a,b):
    a,b=sorted((a,b))
    if min(len(a),len(b))<16 or max(len(a),len(b))>200 or a==b:
        return None
    ca,cb=Counter(a),Counter(b)
    common=sum((ca&cb).values())
    overlap=2*common/(len(a)+len(b))
    if overlap<.62:
        return None
    matcher=SequenceMatcher(None,a,b,autojunk=False)
    blocks=[n for _,_,n in matcher.get_matching_blocks() if n]
    out=[overlap,min(len(a),len(b))/max(len(a),len(b)),matcher.ratio(),
         max(blocks,default=0)/max(len(a),len(b)),len(blocks),common,min(len(a),len(b))]
    for size in (1,2,3):
        def locations(text):
            counts={}
            for i in range(len(text)-size+1):
                gram=text[i:i+size]
                counts[gram]=i if gram not in counts else -1
            return counts
        left,right=locations(a),locations(b)
        shared=left.keys() & right.keys()
        ordered=sorted((left[g],right[g]) for g in shared if min(left[g],right[g])>=0)
        n=len(ordered)
        inversions=sum(j>k for i,(_,j) in enumerate(ordered) for _,k in ordered[i+1:])
        out.extend([len(shared)/max(1,len(left.keys()|right.keys())),n,
                    inversions/max(1,n*(n-1)/2),inversions])
    out.append(int(re.findall(r"\d+",a)==re.findall(r"\d+",b)))
    return out


@lru_cache(maxsize=1)
def model():
    return json.loads(Path(__file__).with_name("ai_order_model.json").read_text(encoding="utf8"))


def predict(values,spec):
    result=spec["bias"]
    for tree in spec["trees"]:
        i=0
        while len(tree[i])>1:
            feature,threshold,left,right=tree[i]
            i=left if values[feature]<=threshold else right
        result+=tree[i][0]
    return result


def decision(a,b,previous):
    values=features(a,b)
    if values is None:
        return previous
    spec=model()
    value=predict(values,spec)
    if previous:
        return values[14] == 0 or value>=spec["release_below"]
    return values[-1]==1 and value>spec["block_above"]
