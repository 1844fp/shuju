"""Build the runtime model using only train/validation, never test."""
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import sys
import unicodedata

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT/"work/ai-data"
sys.path[:0] = [str(ROOT),str(CACHE/"benchmark-libs")]
import duckdb
import numpy as np
from infrastructure.ai_paraphrase import alignment, features, score
from infrastructure.ai_data import baseline_match, compatible_qualifiers

FILES = {"train":"train-00000-of-00001-83493a6b9e29a4d0.parquet",
         "validation":"validation-00000-of-00001-ae04bea7d65ea894.parquet"}


def normalize(s):
    return "".join(c for c in unicodedata.normalize("NFKC",s).casefold() if c.isalnum())


def rows(split):
    path = CACHE/FILES[split]
    with duckdb.connect(":memory:") as db:
        raw = db.execute("select score,sentence1,sentence2 from read_parquet(?)",[str(path)]).fetchall()
    return [(int(y),normalize(a),normalize(b)) for y,a,b in raw if normalize(a) and normalize(b)]


def main():
    counts = defaultdict(lambda:[0,0])
    fit = []
    for y,a,b in rows("train"):
        group = hashlib.sha256("\0".join(sorted((a,b))).encode()).digest()[0]
        if group < 64:
            fit.append((y,a,b))
            continue
        for key in set(alignment(a,b)[1]):
            counts[key][y] += 1
    patterns = {k:round(float(np.log((p+2)/(n+2))),4) for k,(n,p) in counts.items() if n+p>=4}
    x = np.array([features(a,b,*alignment(a,b),patterns) for _,a,b in fit])
    y = np.array([y for y,_,_ in fit])
    w = np.zeros(x.shape[1])
    for _ in range(20):
        prob = 1/(1+np.exp(-x@w))
        grad = x.T@(prob-y)+w
        step = np.linalg.solve((x.T*(prob*(1-prob)))@x+np.eye(len(w)),grad)
        w -= step
        if np.max(np.abs(step))<1e-7:
            break
    model = {"weights":w.tolist(),"patterns":patterns}
    candidates = []
    negatives = 0
    for y,a,b in rows("validation"):
        negatives += y==0
        if compatible_qualifiers(a,b) and not baseline_match(b,a):
            s = score(a,b,model)
            if np.isfinite(s):
                candidates.append((s,y))
    # Never exceed one percentage point of additional validation false alarms.
    bad = sorted((s for s,y in candidates if not y),reverse=True)
    # One-sided 99% Wilson score boundary at the target negative rate.
    # Reserve calibration headroom before evaluating any test examples.
    budget = .005
    allowed = max(0, int(negatives*budget - 2.32635*np.sqrt(negatives*budget*(1-budget))))
    threshold = float(np.nextafter(bad[allowed],np.inf)) if len(bad)>allowed else float(min(s for s,_ in candidates))
    model["calibration"] = {"negatives":negatives,"allowed":allowed,"budget":budget,"z":2.32635}
    model["threshold"] = threshold
    model["training_files"] = {k:hashlib.sha256((CACHE/v).read_bytes()).hexdigest() for k,v in FILES.items()}
    (ROOT/"infrastructure/ai_paraphrase_model.json").write_text(json.dumps(model,sort_keys=True,separators=(",",":")),encoding="utf8")
    print("patterns",len(patterns),"threshold",threshold,"validation added TP/FP",sum(y for s,y in candidates if s>=threshold),sum(1-y for s,y in candidates if s>=threshold))


if __name__=="__main__":
    main()
