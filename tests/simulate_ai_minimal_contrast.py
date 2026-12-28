"""Paired replay of production, the frozen graph candidate and minimal-contrast correction."""
from simulate_ai_intent_pareto import (CACHE,ROOT,TESTS,EXTRA,baseline,graph,signals,rows,bq,pairs,duckdb,normalize)
from ai_minimal_contrast import change
from infrastructure.ai_data import matches
import hashlib
import json


def evaluate(trace,neg,pos,threshold):
    counts={k:dict(tp=0,fp=0,tn=0,fn=0) for k in ("production","graph","candidate")}
    gained=[]
    for y,a,b,base,graph_hit in trace:
        new=change(a,b,graph_hit)
        if base and new and a!=b:
            contrary = (neg.get(a,set()) & pos.get(b,set())) | (neg.get(b,set()) & pos.get(a,set()))
            agreeing = pos.get(a,set()) & pos.get(b,set())
            if len(contrary)>=threshold and not agreeing:
                new=False
        if y and not base and graph_hit:
            key=hashlib.sha256(json.dumps(sorted((a,b)),ensure_ascii=False).encode()).hexdigest()
            gained.append(dict(pair=key,retained=new))
        for label,hit in (("production",base),("graph",graph_hit),("candidate",new)):
            counts[label][{(1,True):"tp",(0,True):"fp",(1,False):"fn",(0,False):"tn"}[y,hit]]+=1
    return counts,gained


def main():
    train=rows("train")+bq("train")+pairs("train")
    dev=rows("validation")+bq("validation")+pairs("val")
    g=graph(train)
    exclude={tuple(sorted((a,b))) for _,a,b in train+dev}
    neg={};pos={}
    for y,a,b in train:
        links=pos if y else neg
        links.setdefault(a,set()).add(b)
        links.setdefault(b,set()).add(a)
    calibration=[]
    train_keys={tuple(sorted((a,b))) for _,a,b in train}
    signals(baseline(dev,train_keys),g,64,2,3,calibration)
    choices=[]
    for t in (1,2,3,4,5):
        counts,_=evaluate(calibration,neg,pos,t)
        c=counts["candidate"];base=counts["production"]
        choices.append((min(c["tp"]-base["tp"],base["fp"]-c["fp"]),c["tp"]-c["fp"],t))
    threshold=max(choices)[2]
    report={}; recovered={}
    def run(name,data):
        trace=[]
        signals(data,g,64,2,3,trace)
        report[name],recovered[name]=evaluate(trace,neg,pos,threshold)
    for name,(file,digest) in (TESTS|EXTRA).items():
        p=CACHE/file
        assert hashlib.sha256(p.read_bytes()).hexdigest()==digest
        if name=="afqmc":
            data=[(int(r["label"]),r["sentence1"],r["sentence2"]) for r in map(json.loads,p.read_text(encoding="utf8").splitlines())]
        else:
            with duckdb.connect(":memory:") as db:
                data=db.execute("select score,sentence1,sentence2 from read_parquet(?)",[str(p)]).fetchall()
        run(name,baseline([(y,normalize(a),normalize(b)) for y,a,b in data],exclude))
    fresh=CACHE/"stsb-test.parquet"
    assert hashlib.sha256(fresh.read_bytes()).hexdigest()=="85375d298ca144300c0472ebb410eda411b9248662d1d93512b7cea00c0026c5"
    with duckdb.connect(":memory:") as db:
        extreme=db.execute("select score,sentence1,sentence2 from read_parquet(?) where score in (0,5)",[str(fresh)]).fetchall()
    run("fresh_stsb_extreme",baseline([(int(y==5),normalize(a),normalize(b)) for y,a,b in extreme],exclude))
    for split in ("dev","holdout"):
        p=ROOT/"tests"/f"ai_contrast_{split}.json"
        if split=="holdout":
            assert hashlib.sha256(p.read_bytes()).hexdigest()=="82efdb8cdc38120b3a1c86ddf5f6f2fa886ef2df6cbc8b3683570e8509fd9f35"
        run("synthetic_"+split,baseline([(y,normalize(a),normalize(b)) for y,a,b in json.loads(p.read_text(encoding="utf8"))],set()))
    (CACHE/"minimal-contrast-report.json").write_text(json.dumps(dict(results=report,recovered=recovered,threshold=threshold,validation_options=choices),indent=2),encoding="utf8")
    print(threshold,json.dumps(report))
    print("saved positives",sum(len(v) for v in recovered.values()),"lost",sum(not i["retained"] for v in recovered.values() for i in v))


if __name__=="__main__":
    main()
