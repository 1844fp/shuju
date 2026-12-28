"""Synthetic local evidence import. Each size has an isolated SQLite DB."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from infrastructure.ai_data import publish
from infrastructure.ai_delivery import Catalog


def lines(n):
    for k in range(n):
        yield ('{"id":"e%d","kind":"evidence","text":"sample%d","rights":"synthetic",'
               '"source":"generated","locator":"p%d"}' % (k,k,k))


def run(n):
    import psutil
    if psutil.virtual_memory().available < 5_000_000_000 and n >= 1_000_000:
        raise RuntimeError("insufficient spare memory")
    with tempfile.TemporaryDirectory(dir=ROOT/"work") as directory:
        path = Path(directory)/"bench.sqlite"
        with closing(sqlite3.connect(path)) as db:
            start = perf_counter()
            version = publish(db,lines(n))
            elapsed = perf_counter()-start
            peak = psutil.Process().memory_info().peak_wset
            count = db.execute("SELECT count(*) FROM ai_origin").fetchone()[0]
            history = Catalog(path).history()
            if count!=n or history[0]["quality"]["records"]!=n:
                raise ValueError("count mismatch")
            return dict(synthetic=True,kind="evidence", records=n, origins=count, snapshot=version,
                        seconds=round(elapsed,3), rows_per_second=round(n/elapsed),
                        peak_process_MiB=round(peak/1048576,1), database_MiB=round(path.stat().st_size/1048576,1),
                        python=sys.version.split()[0], sqlite=sqlite3.sqlite_version)


if __name__ == "__main__":
    print(json.dumps(run(int(sys.argv[1]))))

