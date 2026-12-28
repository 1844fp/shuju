"""Train and calibrate on two official training/development partitions only."""
import sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
CACHE=ROOT/"work/ai-data"
sys.path.insert(0,str(CACHE/"semantic-libs"))
from collections import Counter
import hashlib
import json
from random import Random
import numpy as np
from scipy.sparse import csr_matrix
from sklearn.linear_model import SGDClassifier
from train_ai_paraphrase import rows,normalize,duckdb
from infrastructure.ai_intent import columns,grams,SIZE,intent_score
from infrastructure.ai_data import compatible_qualifiers,baseline_match
from infrastructure.ai_paraphrase import learned_match

BQ={"train":"train-00000-of-00001-eec36d2dc3f2a1c2.parquet","validation":"validation-00000-of-00001-7f96017a1c50f024.parquet"}


def bq(split):
    with duckdb.connect(":memory:") as db:
        return [(int(y),normalize(a),normalize(b)) for y,a,b in db.execute("select score,sentence1,sentence2 from read_parquet(?)",[str(CACHE/BQ[split])]).fetchall()]


def old(a,b):
    return compatible_qualifiers(a,b) and (baseline_match(b,a) or learned_match(b,a))


def main():
    rng=Random(711)
    training=[]
    for part in (rows("train"),bq("train")):
        training.extend(rng.sample(part,min(80000,len(part))))
    rng.shuffle(training)
    freq=Counter()
    for _,a,b in training:
        freq.update(grams(a)|grams(b))
    vocab={s:i for i,(s,_) in enumerate(sorted(freq.items(),key=lambda p:(-p[1],p[0]))[:6000])}
    clf=SGDClassifier(loss="log_loss",alpha=.00005,fit_intercept=False,random_state=711)
    for start in range(0,len(training),1500):
        chunk=training[start:start+1500]
        indices=[]; values=[]; ptr=[0]
        for y,a,b in chunk:
            cols=columns(a,b,vocab)
            indices.extend(cols); values.extend(cols.values()); ptr.append(len(indices))
        x=csr_matrix((values,indices,ptr),shape=(len(chunk),SIZE))
        clf.partial_fit(x,[y for y,_,_ in chunk],classes=[0,1])
    weights=clf.coef_[0].astype("<f4")
    spec={"vocab":vocab}
    thresholds=[]
    for dev in (rows("validation"),bq("validation")):
        bad=sorted((intent_score(a,b,spec,weights) for y,a,b in dev if not y and compatible_qualifiers(a,b) and not old(a,b)),reverse=True)
        n=sum(not y for y,_,_ in dev)
        thresholds.append(float(np.nextafter(bad[int(n*.005)],np.inf)))
    spec["threshold"]=max(thresholds)
    (ROOT/"infrastructure/ai_intent_model.json").write_text(json.dumps(spec,ensure_ascii=False,separators=(",",":")),encoding="utf8")
    (ROOT/"infrastructure/ai_intent_weights.bin").write_bytes(weights.tobytes())
    print("training pairs",len(training),"thresholds",thresholds,flush=True)


if __name__=="__main__":
    main()
