"""Offline character-overlap and learned edit-pattern scorer for Chinese prompts."""
from difflib import SequenceMatcher
from functools import lru_cache
from hashlib import sha256
import json
import math
from pathlib import Path
import re


def alignment(left, right):
    a, b = sorted((left, right))
    matcher = SequenceMatcher(None, a, b, autojunk=False)
    edits = []
    for tag, i, j, k, end in matcher.get_opcodes():
        if tag != "equal":
            pair = sorted((a[i:j], b[k:end]))
            edits.append(sha256("\0".join(pair).encode()).hexdigest()[:24])
    return matcher.ratio(), edits


def features(left, right, ratio, edits, patterns):
    def dice(a,b):
        return 2*len(a & b)/max(1,len(a)+len(b))
    chars = dice(set(left),set(right))
    grams = dice(set(zip(left,left[1:])),set(zip(right,right[1:])))
    weights = [patterns.get(key,0) for key in edits] or [0]
    return (1, ratio, chars, grams, min(len(left),len(right))/max(len(left),len(right)),
            sum(weights)/len(weights),min(weights),max(weights),ratio*chars,
            min(len(edits),10)/10)


@lru_cache(maxsize=1)
def load_model():
    return json.loads(Path(__file__).with_name("ai_paraphrase_model.json").read_text(encoding="utf8"))


def score(left,right,model):
    if set(re.findall(r"\d+",left)) != set(re.findall(r"\d+",right)) or not set(left).intersection(right):
        return -math.inf
    ratio, edits = alignment(left,right)
    values = features(left,right,ratio,edits,model["patterns"])
    return sum(w*x for w,x in zip(model["weights"],values))


def learned_match(left,right):
    model = load_model()
    return score(left,right,model) >= model["threshold"]
