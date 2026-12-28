"""Phone Operations synthetic domain. Private ERP host binding, no financial imports."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import importlib.util
from pathlib import Path
import sqlite3
from types import SimpleNamespace

from sqlalchemy import create_engine, select

HERE = Path(__file__).resolve().parent
STORE = HERE.parent / "work/phone_ops/ods.sqlite3"
BATCH = "phone-synthetic-demo-v2-r1"


@contextmanager
def _platform(write=False):
    # Bind only this isolated instance of ERP metadata helpers. Never change the
    # running financial service's current organization or mutate its globals.
    spec = importlib.util.spec_from_file_location("_phone_erp", HERE/"erp_imports.py")
    erp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(erp)
    mode = "rwc" if write else "ro"
    if write:
        STORE.parent.mkdir(parents=True,exist_ok=True)
    engine = create_engine("sqlite://",creator=lambda: sqlite3.connect(
        STORE.as_uri()+"?mode="+mode,uri=True))
    erp.core = SimpleNamespace(current_db=lambda:engine)
    try:
        yield erp
    finally:
        engine.dispose()


def _tenant(db, shop):
    filters = {
        "shops":"shop_id=?", "goods":"shop_id=?", "applications":"shop_id=?",
        "skus":"goods_id IN (SELECT goods_id FROM goods WHERE shop_id=?)",
        "product_snapshots":"snapshot_id IN (SELECT snapshot_id FROM applications WHERE shop_id=?)",
        "tool_faults":"application_id IN (SELECT application_id FROM applications WHERE shop_id=?)",
        "activities":"1","activity_rules":"1","rule_chunks":"1",
    }
    # Build fresh pages. Deleting other tenants from a clone can leave residual bytes.
    with closing(sqlite3.connect(":memory:")) as out:
        for table, condition in filters.items():
            cols = db.execute(f"pragma table_info({table})").fetchall()
            if any(not c[1].isidentifier() or c[2] not in ("INTEGER","TEXT") for c in cols):
                raise ValueError("unexpected schema")
            definition=",".join(f'"{c[1]}" {c[2]}' for c in cols)
            out.execute(f"create table {table} ({definition})")
            data=db.execute(f"select * from {table} where {condition}",
                            () if condition=="1" else (shop,))
            out.executemany(f"insert into {table} values ({','.join('?'*len(cols))})",data)
        out.commit()
        return out.serialize()


def register_demo(source: Path) -> dict:
    """Administrator-only synthetic registration. Immutable batch, atomic or rejected."""
    return _register_synthetic(Path(source).read_bytes(), 30)


def _register_synthetic(raw: bytes, expected_count: int) -> dict:
    with closing(sqlite3.connect(":memory:")) as src, _platform(True) as erp:
        src.deserialize(raw)
        src.execute("pragma query_only=on")
        if (src.execute("pragma application_id").fetchone()[0]!=618030
            or src.execute("pragma foreign_key_check").fetchone()
            or src.execute("pragma integrity_check").fetchone()[0]!="ok"):
            raise ValueError("invalid synthetic demo")
        owner=dict(src.execute("select application_id,shop_id from applications"))
        if len(owner)!=expected_count or len(set(owner.values()))!=10:
            raise ValueError(f"expected {expected_count} applications and 10 shops")
        digest=erp.sha(raw)
        run=dict(id=BATCH,source="synthetic-phone",version="1",digest=digest,
                 owners=owner,views={},created_at=datetime.now(timezone.utc).isoformat(),
                 period=list(src.execute("select min(submitted_at),max(submitted_at) from applications").fetchone()))
        with erp.db().begin() as conn:
            if conn.execute(select(erp.RUNS.c.id).where(erp.RUNS.c.id==BATCH)).scalar():
                if erp.get(BATCH)["digest"]!=digest:
                    raise ValueError("immutable batch conflict")
                return dict(batch_id=BATCH,inserted=0,duplicates=expected_count)
            def save(content,role):
                key=erp.sha(content)
                conn.execute(erp.FILES.insert().values(id=key,digest=key,content=content,
                             metadata=erp.dump(dict(batch=BATCH,role=role,simulated=True))))
                return key
            save(raw,"original")
            for shop in sorted(set(owner.values())):
                run["views"][shop]=save(_tenant(src,shop),"tenant-view")
            conn.execute(erp.RUNS.insert().values(id=BATCH,payload=erp.dump(run)))
            conn.execute(erp.BATCH_LINKS.insert().values(batch_id=BATCH,run_id=BATCH))
        return dict(batch_id=BATCH,inserted=expected_count,duplicates=0)


def view(shop: str, application_id: str | None = None) -> bytes:
    """Local service only. Caller supplies server-authenticated shop scope."""
    with _platform() as erp:
        run=erp.get(BATCH)
        if shop not in run["views"]:
            raise PermissionError()
        if application_id is not None:
            if application_id not in run["owners"]:
                raise LookupError()
            if run["owners"][application_id]!=shop:
                raise PermissionError()
        key=run["views"][shop]
        with erp.db().connect() as conn:
            data=conn.execute(select(erp.FILES.c.content).where(erp.FILES.c.id==key)).scalar_one()
        if erp.sha(data)!=key:
            raise RuntimeError("view integrity failure")
        with closing(sqlite3.connect(":memory:")) as check:
            check.deserialize(data)
            if check.execute("select shop_id from shops").fetchall()!=[(shop,)]:
                raise RuntimeError("tenant integrity failure")
        return data
