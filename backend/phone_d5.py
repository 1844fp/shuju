"""D5 T4 fixture in an isolated ERP ODS, revision 1."""
import importlib.util
from . import phone_data

spec = importlib.util.spec_from_file_location("_phone_d5_erp_host", phone_data.__file__)
service = importlib.util.module_from_spec(spec)
spec.loader.exec_module(service)
service.BATCH = "phone-synthetic-d5-t4-r1"
service.STORE = phone_data.HERE.parent / "work/phone_d5/ods.sqlite3"
