"""Compare both production matcher modes on identical rows of the pinned LCQMC test set."""
import argparse
import hashlib
import json
from pathlib import Path
from benchmark_ai_lcqmc import CACHE, FILE, URL, ROOT
from train_ai_paraphrase import rows, normalize
from infrastructure.ai_data import check_split
import duckdb


def predicted(a,b,learned):
    seen = {}
    check_split(a,"train",seen,learned=learned)
    try:
        check_split(b,"test",seen,learned=learned)
    except ValueError as exc:
        if "similar prompt" not in str(exc):
            raise
        return True
    return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", choices=("lcqmc", "bq"), default="lcqmc")
    dataset = parser.parse_args().dataset
    filename, source, expected = FILE, URL, "6c1edcf03915b8a31e0d2bf5269286724ce3ef05d1f9412a15f76837004cd133"
    if dataset == "bq":
        filename = "bq-test.parquet"
        source = "https://huggingface.co/datasets/C-MTEB/BQ/resolve/e3dda5e115e487b39ec7e618c0c6a29137052a55/data/test-00000-of-00001-27441f0c8fdc9664.parquet"
        expected = "adfd2f9f439f9b367c3844e83fbd43057a6af7c7717fabe5cfd8d602466c99a5"
    path = CACHE/filename
    if not path.exists():
        from urllib.request import urlopen
        with urlopen(source,timeout=90) as response:
            payload = response.read()
        if hashlib.sha256(payload).hexdigest() != expected:
            raise ValueError("wrong download")
        path.write_bytes(payload)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != expected:
        raise ValueError("wrong test partition")
    known = {tuple(sorted((a,b))) for split in ("train","validation") for _,a,b in rows(split)}
    results = {part:{mode:dict(tp=0,fp=0,tn=0,fn=0) for mode in ("before","after")} for part in ("all","unseen_pairs")}
    with duckdb.connect(":memory:") as db:
        pairs = db.execute("select score,sentence1,sentence2 from read_parquet(?)",[str(path)]).fetchall()
    for y,a,b in pairs:
        unseen = tuple(sorted((normalize(a),normalize(b)))) not in known
        for mode in ("before","after"):
            hit = predicted(a,b,mode=="after")
            key = {(1,True):"tp",(1,False):"fn",(0,True):"fp",(0,False):"tn"}[y,hit]
            results["all"][mode][key] += 1
            if unseen:
                results["unseen_pairs"][mode][key] += 1
    model = ROOT/"infrastructure/ai_paraphrase_model.json"
    report = dict(results=results,test_sha256=digest,model_sha256=hashlib.sha256(model.read_bytes()).hexdigest(),source=source)
    (CACHE/f"{dataset}-before-after.json").write_text(json.dumps(report,indent=2),encoding="utf8")
    print(json.dumps(results))


if __name__=="__main__":
    main()
