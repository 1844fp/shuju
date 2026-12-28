"""Train bounded intent clusters on labeled train pairs; compare on held-out pairs."""
from collections import Counter
import json
from train_ai_order import pairs
from train_ai_intent import ROOT,CACHE,rows,bq,normalize,duckdb
from infrastructure.ai_data import matches,compatible_qualifiers
from compare_ai_intent import TESTS
import hashlib

EXTRA={"atec":("atec-test.parquet","cbea374a0b4f1ec5ce32824d703a4d2eadf0b30357ccd1f8152385c1d6b74c0a"),
       "afqmc":("afqmc-dev.json","20b35a40e1aec2141e50247f798b2eef0e974accb9ca7196105ecb547c65c7b8")}


def graph(train):
    parent={}; size=Counter()
    def root(x):
        parent.setdefault(x,x)
        while x!=parent[x]:
            parent[x]=parent[parent[x]]
            x=parent[x]
        return x
    for y,a,b in train:
        if y:
            u,v=root(a),root(b)
            if u!=v:
                if size[u]<size[v]:
                    u,v=v,u
                parent[v]=u
                size[u]+=size[v]+1
    groups={a:root(a) for a in parent}
    forbidden=set()
    edges=Counter()
    for y,a,b in set(train):
        if not y:
            u,v=groups.get(a,a),groups.get(b,b)
            if u==v:
                forbidden.add(u)
            else:
                edges[tuple(sorted((u,v)))]+=1
    neighbors={}
    for y,a,b in train:
        if y:
            neighbors.setdefault(a,set()).add(b)
            neighbors.setdefault(b,set()).add(a)
    return groups,size,forbidden,edges,neighbors


def signals(data,g,cap,support,witnesses,trace=None):
    groups,size,forbidden,edges,neighbors=g
    before=Counter(tp=0,fp=0,fn=0,tn=0)
    after=before.copy()
    for y,a,b,base in data:
        hit=base
        u,v=groups.get(a,a),groups.get(b,b)
        if (max(size[u],size[v])<cap and not {u,v}&forbidden and
            compatible_qualifiers(a,b) and a!=b):
            if u==v:
                if len(neighbors.get(a,set()) & neighbors.get(b,set()))>=witnesses:
                    hit=True
            elif edges[tuple(sorted((u,v)))]>=support:
                hit=False
        if trace is not None:
            trace.append((y,a,b,base,hit))
        for result,p in ((before,base),(after,hit)):
            result[{(1,True):"tp",(0,True):"fp",(1,False):"fn",(0,False):"tn"}[y,p]]+=1
    return {"before":before,"after":after}


def baseline(data,exclude):
    return [(y,a,b,matches(b,a)) for y,a,b in data if tuple(sorted((a,b))) not in exclude]


def main():
    train=rows("train")+bq("train")+pairs("train")
    dev=rows("validation")+bq("validation")+pairs("val")
    exclude={tuple(sorted((a,b))) for _,a,b in train}
    g=graph(train)
    val=baseline(dev,exclude)
    options=[]
    for cap in (16,64,256):
        for support in (1,2,3):
            for witnesses in (1,2,3):
                r=signals(val,g,cap,support,witnesses)
                tp=r["after"]["tp"]-r["before"]["tp"]
                fp=r["before"]["fp"]-r["after"]["fp"]
                options.append((min(tp,fp),tp+fp,-cap,support,witnesses,r))
    gain,_,negcap,support,witnesses,vr=max(options,key=lambda x:x[:5])
    exclude.update(tuple(sorted((a,b))) for _,a,b in dev)
    report=dict(witnesses=witnesses,cap=-negcap,support=support,validation=vr,validation_both_improved=gain>0,tests={})
    for name,(filename,digest) in (TESTS|EXTRA).items():
        path=CACHE/filename
        if hashlib.sha256(path.read_bytes()).hexdigest()!=digest:
            raise ValueError("unexpected input: "+filename)
        if name=="afqmc":
            data=[(int(r["label"]),r["sentence1"],r["sentence2"]) for r in map(json.loads,path.read_text(encoding="utf8").splitlines())]
        else:
            with duckdb.connect(":memory:") as db:
                data=db.execute("select score,sentence1,sentence2 from read_parquet(?)",[str(path)]).fetchall()
        report["tests"][name]=signals(baseline([(y,normalize(a),normalize(b)) for y,a,b in data],exclude),g,-negcap,support,witnesses)
    print(json.dumps(report))
    (CACHE/"intent-pareto.json").write_text(json.dumps(report,indent=2),encoding="utf8")


if __name__=="__main__":
    main()
