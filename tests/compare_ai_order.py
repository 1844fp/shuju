"""Frozen paired evaluation. Exclude pairs present in either training/development source."""
import hashlib
import json
from train_ai_intent import CACHE,ROOT,bq,rows,normalize,old,duckdb
from benchmark_ai_lcqmc import FILE
from infrastructure.ai_data import check_split
from train_ai_order import previous,pairs

TESTS={
    "lcqmc":(FILE,"6c1edcf03915b8a31e0d2bf5269286724ce3ef05d1f9412a15f76837004cd133"),
    "bq":("bq-test.parquet","adfd2f9f439f9b367c3844e83fbd43057a6af7c7717fabe5cfd8d602466c99a5"),
    "pawsx":("pawsx-test.parquet","3fd97995f75f24087bd86deedb039ec75ef4286add819aa42c20b3ee1a069515")
}


def main():
    known={tuple(sorted((a,b))) for loader in (rows,bq) for split in ("train","validation") for _,a,b in loader(split)}
    known.update(tuple(sorted((a,b))) for split in ("train","val") for _,a,b in pairs(split))
    report={}
    for name,(filename,digest) in (TESTS | {"atec":("atec-test.parquet","cbea374a0b4f1ec5ce32824d703a4d2eadf0b30357ccd1f8152385c1d6b74c0a"),"afqmc":("afqmc-dev.json","20b35a40e1aec2141e50247f798b2eef0e974accb9ca7196105ecb547c65c7b8")}).items():
        path=CACHE/filename
        if hashlib.sha256(path.read_bytes()).hexdigest()!=digest:
            raise ValueError("wrong test file: "+filename)
        counts={part:{mode:dict(tp=0,fp=0,tn=0,fn=0) for mode in ("before","after")} for part in ("all","unseen")}
        if name=="afqmc":
            records=map(json.loads,path.read_text(encoding="utf8").splitlines())
            data=[(int(r["label"]),r["sentence1"],r["sentence2"]) for r in records]
        else:
            with duckdb.connect(":memory:") as db:
                data=db.execute("select score,sentence1,sentence2 from read_parquet(?)",[str(path)]).fetchall()
        for y,a,b in data:
            a,b=normalize(a),normalize(b)
            before=previous(a,b)
            seen={}
            check_split(a,"train",seen)
            try:
                check_split(b,"test",seen)
                after=False
            except ValueError as exc:
                if "similar prompt" not in str(exc):
                    raise
                after=True
            parts=["all"] if tuple(sorted((a,b))) in known else ["all","unseen"]
            for part in parts:
                for mode,hit in (("before",before),("after",after)):
                    key={(1,True):"tp",(1,False):"fn",(0,True):"fp",(0,False):"tn"}[y,hit]
                    counts[part][mode][key]+=1
        report[name]=counts
    report["model_sha256"]={name:hashlib.sha256((ROOT/"infrastructure"/name).read_bytes()).hexdigest()
        for name in ("ai_intent_model.json","ai_intent_weights.bin","ai_paraphrase_model.json","ai_order_model.json")}
    (CACHE/"order-cross-domain.json").write_text(json.dumps(report,indent=2),encoding="utf8")
    print(json.dumps(report))


if __name__=="__main__":
    main()
