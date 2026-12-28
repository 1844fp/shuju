"""Compact local classifier for Chinese question-pair intent."""
import json
import math
import re
import struct
from functools import lru_cache
from pathlib import Path
from zlib import crc32

SIZE = 262144
ROOT = Path(__file__).resolve().parent


@lru_cache(maxsize=4096)
def grams(text):
    text = text[:160]
    return frozenset(text) | frozenset(a+b for a,b in zip(text,text[1:]))


def columns(left,right,vocab):
    a = {vocab[g] for g in grams(left) if g in vocab}
    b = {vocab[g] for g in grams(right) if g in vocab}
    if not a or not b:
        return {}
    shared = a & b
    # Rarer grams carry more information; cap pairwise work on long prompts.
    la = sorted(a-b,reverse=True)[:16]
    rb = sorted(b-a,reverse=True)[:16]
    values = {1:len(shared)/len(a|b),2:len(shared)/min(len(a),len(b)),
              3:min(len(a),len(b))/max(len(a),len(b)),4:1.}
    for i in shared:
        values[8+i] = 1
    for i in a^b:
        values[8+len(vocab)+i] = 1
    offset = 8+2*len(vocab)
    for i in la:
        for j in rb:
            k = crc32(struct.pack("<II",min(i,j),max(i,j)))
            values[offset+k%(SIZE-offset)] = 1
    return values


@lru_cache(maxsize=1)
def model():
    spec = json.loads((ROOT/"ai_intent_model.json").read_text(encoding="utf8"))
    weights = struct.unpack("<"+"f"*SIZE,(ROOT/"ai_intent_weights.bin").read_bytes())
    return spec,weights


def intent_score(left,right,spec,weights):
    if set(re.findall(r"\d+",left)) != set(re.findall(r"\d+",right)):
        return -math.inf
    cols = columns(left,right,spec["vocab"])
    return sum(weights[i]*v for i,v in cols.items()) if cols else -math.inf


def intent_match(left,right):
    spec, weights = model()
    return intent_score(left,right,spec,weights) >= spec["threshold"]
