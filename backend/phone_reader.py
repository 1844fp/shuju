"""Local only. shop comes from trusted identity. Never route export_bulk to clients."""
from pathlib import Path
import sys
if not __package__:
    # Support trusted file-based loading by the phone host.
    root = str(Path(__file__).resolve().parents[1])
    if root not in sys.path:
        sys.path.append(root)
from backend import phone_data, phone_bulk, phone_single, phone_d5

__all__ = ["view"]

def view(shop: str, application_id: str | None, batch: str, revision: int) -> bytes:
    """Return a shop-scoped SQLite image with optional application ownership check."""
    if type(shop) is not str or not shop.strip():
        raise PermissionError()
    if application_id is not None and (type(application_id) is not str or not application_id.strip()):
        raise PermissionError()
    if type(batch) is not str or batch not in ("demo", "bulk", "d4", "d5"):
        raise ValueError("unknown batch")
    if type(revision) is not int or revision not in (1, 2) or (revision == 2 and batch != "d4"):
        raise ValueError("unsupported revision")
    if batch == "bulk":
        if application_id is None:
            with phone_data._platform() as e, phone_bulk.db(phone_bulk.stored(e)) as db:
                if not db.execute("select 1 from shops where shop_id=?", (shop,)).fetchone():
                    raise PermissionError()
                return phone_data._tenant(db, shop)
        return phone_bulk.view(shop, application_id)
    service = phone_d5.service if batch == "d5" else phone_data
    if batch == "d4":
        if application_id is not None:
            phone_single.lookup(shop, application_id, revision)
        service = phone_single.bind(revision)
    try:
        return service.view(shop, application_id)
    except LookupError:
        raise PermissionError() from None

def export_bulk() -> bytes:
    """Privileged offline job only. Access boundary is the local process and ODS ACL."""
    with phone_data._platform() as erp:
        return phone_bulk.stored(erp)
