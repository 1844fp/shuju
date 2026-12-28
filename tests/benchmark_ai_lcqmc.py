"""Evaluate frozen split checks on the public LCQMC test partition."""
from pathlib import Path

import hashlib
import json
import sys
from urllib.request import urlopen

from benchmark_ai_splits import score

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "work/ai-data"
REVISION = "17f9b096f80380fce5ed12a9be8be7784b337daf"
FILE = "test-00000-of-00001-cb3f2553acbb3663.parquet"
URL = f"https://huggingface.co/datasets/C-MTEB/LCQMC/resolve/{REVISION}/data/{FILE}"


def main():
    sys.path.insert(0,str(CACHE/"benchmark-libs"))
    import duckdb
    path = CACHE/FILE
    if not path.exists():
        with urlopen(URL,timeout=90) as source:
            data = source.read()
        tmp = path.with_suffix(".partial")
        tmp.write_bytes(data)
        tmp.replace(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != "6c1edcf03915b8a31e0d2bf5269286724ce3ef05d1f9412a15f76837004cd133":
        raise ValueError("LCQMC test file checksum mismatch")
    with duckdb.connect(":memory:") as db:
        pairs = db.execute("select score, sentence1, sentence2 from read_parquet(?)",[str(path)]).fetchall()
    assert all(label in (0,1) and a.strip() and b.strip() for label,a,b in pairs)
    counts = score(pairs)
    report = dict(source=URL, sha256=digest,rows=len(pairs),**counts)
    print(json.dumps(report))
    (CACHE/"lcqmc-results.json").write_text(json.dumps(report,indent=2),encoding="utf8")


if __name__=="__main__":
    main()
