"""Local AI catalog metadata and resumable latest-state reconciliation."""
from collections import Counter
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


class Manifest:
    """Track the logical input stream before normalization, including line numbers."""
    def __init__(self, lines):
        self.lines = lines
        self.name = Path(str(getattr(lines, "name", "stream"))).name
        self.hash = hashlib.sha256()
        self.count = 0
        self.positions = {}

    def __iter__(self):
        for line in self.lines:
            self.hash.update((line.rstrip("\r\n") + "\n").encode())
            self.count += int(bool(line.strip()))
            yield line


def profile(records):
    """One pass over accepted records, bounded by number of categories."""
    groups, rights = Counter(), Counter()
    n = missing = 0
    for row in records:
        n += 1
        groups[row.get("split", row["kind"])] += 1
        rights[row["rights"]] += 1
        missing += int(not row.get("source") or not row.get("id") or
                       not row.get("text" if row["kind"] == "evidence" else "prompt"))
    return dict(records=n, missing_core=missing, distribution=dict(groups), rights=dict(rights))


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS ai_release(
        id INTEGER PRIMARY KEY, version TEXT NOT NULL, parent TEXT, source TEXT,
        manifest_sha TEXT, quality TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP)""")
    db.execute("""CREATE TABLE IF NOT EXISTS ai_origin(
        release INTEGER, kind TEXT, key TEXT, line INTEGER, row_sha TEXT,
        PRIMARY KEY(release,kind,key)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS ai_retired(
        version TEXT PRIMARY KEY, reason TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP)""")


def provenance(db, version, manifest, records):
    setup(db)
    if db.execute("SELECT 1 FROM ai_retired WHERE version=?", (version,)).fetchone():
        raise ValueError("retired version")
    sha = manifest.hash.hexdigest()
    last = db.execute("SELECT version,source,manifest_sha,quality FROM ai_release ORDER BY id DESC LIMIT 1").fetchone()
    if last and tuple(last[:3]) == (version, manifest.name, sha):
        return
    quality = profile(records)
    old = json.loads(last[3])["distribution"] if last else {}
    now = quality["distribution"]
    quality.update(duplicate_rows=manifest.count-len(records),
                   delta={k:now.get(k,0)-old.get(k,0) for k in set(old)|set(now)})
    release = db.execute("""INSERT INTO ai_release(version,parent,source,manifest_sha,quality)
        VALUES(?,?,?,?,?)""", (version,last[0] if last else None,manifest.name,sha,encode(quality))).lastrowid
    db.executemany("INSERT INTO ai_origin VALUES(?,?,?,?,?)",
                   ((release, r["kind"], r["id"], manifest.positions[(r["kind"],r["id"])], digest(r))
                    for r in records))


def retire(db, version, reason):
    """Block further publication; never alter old snapshots or downstream history."""
    with db:
        setup(db)
        if not reason.strip() or not db.execute("SELECT 1 FROM snapshot WHERE version=?", (version,)).fetchone():
            raise ValueError("unknown version or missing reason")
        db.execute("INSERT INTO ai_retired(version,reason) VALUES(?,?)", (version,reason.strip()))


class Catalog:
    """Read-only local metadata SDK. Restore additionally requires an explicit writer."""
    def __init__(self, path):
        self.path = Path(path).resolve()

    def open(self):
        db = sqlite3.connect(self.path.as_uri()+"?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        return db

    def history(self):
        with closing(self.open()) as db:
            return [dict(dict(r),quality=json.loads(r["quality"])) for r in db.execute(
                """SELECT a.*,b.reason AS retired FROM ai_release a
                   LEFT JOIN ai_retired b USING(version) ORDER BY a.id""")]

    def trace(self, version, kind, key, release=None):
        with closing(self.open()) as db:
            row = db.execute("""SELECT a.id AS release,a.version,a.source AS manifest,a.manifest_sha,
                                    b.line,b.row_sha FROM ai_release a JOIN ai_origin b ON b.release=a.id
                                 WHERE a.version=? AND b.kind=? AND b.key=? AND (? IS NULL OR a.id=?)
                                 ORDER BY a.id DESC LIMIT 1""", (version,kind,key,release,release)).fetchone()
            if not row:
                raise ValueError("unknown origin")
            item = next(r for r in self._records(db,version) if r["kind"]==kind and r["id"]==key)
            if digest(item) != row["row_sha"]:
                raise ValueError("origin hash mismatch")
            return dict(dict(row), **{k:item[k] for k in ("kind","id","source","rights","locator") if k in item})

    @staticmethod
    def _records(db,version):
        row = db.execute("SELECT payload FROM snapshot WHERE version=?", (version,)).fetchone()
        if not row or hashlib.sha256(row[0].encode()).hexdigest()!=version:
            raise ValueError("unknown or damaged snapshot")
        return json.loads(row[0])

    def diff(self, before, after):
        with closing(self.open()) as db:
            def index(v):
                return {(r["kind"],r["id"]):digest(r) for r in self._records(db,v)}
            a,b = index(before),index(after)
            return dict(added=list(map(list,sorted(b.keys()-a.keys()))),
                        removed=list(map(list,sorted(a.keys()-b.keys()))),
                        changed=[list(k) for k in sorted(a.keys() & b.keys()) if a[k]!=b[k]])

    def restore(self, db, version):
        if __package__:
            from .ai_data import publish
        else:
            from ai_data import publish
        with closing(self.open()) as source:
            if source.execute("SELECT 1 FROM ai_retired WHERE version=?", (version,)).fetchone():
                raise ValueError("retired version")
            return publish(db, map(encode,self._records(source,version)))

    def impact(self, version):
        """Known destinations for a version. No live consumer calls or raw content."""
        with closing(self.open()) as db:
            if not db.execute("SELECT 1 FROM snapshot WHERE version=?", (version,)).fetchone():
                raise ValueError("unknown version")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='ai_delivery'").fetchone():
                return []
            jobs = db.execute("SELECT * FROM ai_delivery WHERE version=? ORDER BY id",(version,))
            result = []
            for row in jobs:
                job = dict(row)
                raw = job.pop("receipt")
                job["last_ack"] = json.loads(raw) if raw else None
                result.append(job)
            return result

    def delivery(self):
        with closing(self.open()) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='ai_delivery'").fetchone():
                return status(db)
            return {}


def status(db):
    cursor = db.execute("SELECT * FROM ai_delivery WHERE state!='superseded' ORDER BY id")
    fields = [d[0] for d in cursor.description]
    result = {}
    for row in cursor:
        job = dict(zip(fields,row))
        if job["receipt"]:
            job["receipt"] = json.loads(job["receipt"])
            if job["state"] != "ack":
                job["last_ack"] = job["receipt"]
                job["receipt"] = None
        result[job["target"]] = job
    return result


def stage(db, version, targets):
    """Persist both intents before any I/O. CLI serializes writers via subscription.lock."""
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS ai_delivery(
          id INTEGER PRIMARY KEY, target TEXT NOT NULL, version TEXT NOT NULL,
          payload_sha TEXT NOT NULL, state TEXT NOT NULL, attempts INTEGER DEFAULT 0,
          receipt TEXT, error TEXT, updated TEXT DEFAULT CURRENT_TIMESTAMP)""")
        db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS ai_one_active ON ai_delivery(target)
                      WHERE state!='superseded'""")
        active = status(db)
        for name, payload in targets.items():
            sha = digest(payload)
            old = active.get(name)
            if old and old["version"]==version and old["payload_sha"]==sha:
                continue
            if old:
                db.execute("UPDATE ai_delivery SET state='superseded' WHERE id=?", (old["id"],))
            db.execute("""INSERT INTO ai_delivery(target,version,payload_sha,state)
                          VALUES(?,?,?,'pending')""", (name,version,sha))
    return status(db)


def attempt(db, job, action):
    with db:
        if db.execute("""UPDATE ai_delivery SET state='running',attempts=attempts+1,
                        error=NULL,updated=CURRENT_TIMESTAMP
                        WHERE id=? AND state!='superseded'""", (job["id"],)).rowcount != 1:
            raise ValueError("superseded delivery")
    try:
        receipt = encode(action())
    except Exception as exc:
        with db:
            db.execute("""UPDATE ai_delivery SET state='failed',error=?,updated=CURRENT_TIMESTAMP
                         WHERE id=? AND state='running'""", (type(exc).__name__,job["id"]))
        raise
    with db:
        db.execute("""UPDATE ai_delivery SET state='ack',receipt=?,updated=CURRENT_TIMESTAMP
                     WHERE id=? AND state='running'""", (receipt,job["id"]))

