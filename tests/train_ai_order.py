"""Train on PAWS-X train only. Select two decision boundaries on PAWS-X development."""
from train_ai_intent import CACHE,ROOT,np,duckdb,normalize,old
from infrastructure.ai_intent import intent_match
from infrastructure.ai_data import compatible_qualifiers
from infrastructure.ai_order import features,predict
from sklearn.ensemble import HistGradientBoostingClassifier
import json


def previous(a,b):
    return old(a,b) or (compatible_qualifiers(a,b) and intent_match(a,b))


def pairs(split):
    with duckdb.connect(":memory:") as db:
        return [(int(y),normalize(a),normalize(b)) for y,a,b in db.execute(
            "select score,sentence1,sentence2 from read_parquet(?)",[str(CACHE/f"paws-{split}.parquet")]).fetchall()]


def main():
    data=[(x,y) for y,a,b in pairs("train") if (x:=features(a,b)) is not None]
    clf=HistGradientBoostingClassifier(max_iter=65,max_leaf_nodes=12,learning_rate=.09,early_stopping=False,random_state=11)
    clf.fit([x for x,_ in data],[y for _,y in data])
    trees=[]
    for (tree,) in clf._predictors:
        trees.append([[float(n["value"])] if n["is_leaf"] else
                      [int(n["feature_idx"]),float(n["num_threshold"]),int(n["left"]),int(n["right"])] for n in tree.nodes])
    spec={"bias":float(clf._baseline_prediction.item()),"trees":trees}
    assert np.allclose([predict(x,spec) for x,_ in data[:100]],clf.decision_function([x for x,_ in data[:100]]))
    dev=pairs("val")
    add_errors=[]; drop_errors=[]; reversible_false_hits=[]
    for y,a,b in dev:
        x=features(a,b)
        if x is None or not compatible_qualifiers(a,b):
            continue
        s=predict(x,spec)
        if not y and x[-1] and not previous(a,b):
            add_errors.append(s)
        if not y and x[14]>0 and previous(a,b):
            reversible_false_hits.append(s)
        if y and x[14]>0 and previous(a,b):
            drop_errors.append(s)
    # Removing a previous hit gets a tighter budget than adding a new one.

    spec["release_below"]=sorted(drop_errors)[int(sum(y for y,_,_ in dev)*.005)]
    recovered=sum(v<spec["release_below"] for v in reversible_false_hits)
    allowance=recovered+int(sum(not y for y,_,_ in dev)*.005)
    spec["block_above"]=sorted(add_errors,reverse=True)[allowance]
    (ROOT/"infrastructure/ai_order_model.json").write_text(json.dumps(spec,separators=(",",":")),encoding="utf8")
    print(len(data),spec["release_below"],spec["block_above"])


if __name__=="__main__":
    main()
