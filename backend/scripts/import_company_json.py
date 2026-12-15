"""Add Probe42 comprehensive-details JSON files to backend/company_database/ (copied unchanged, named <CIN>.json).

Usage: python backend/scripts/import_company_json.py path\\to\\U12345MH2000PTC123456.json [more files...]
Refuses a file whose company.cin does not match its content or that is not a Probe42 comprehensive response."""
import json
import re
import shutil
import sys
from pathlib import Path

DB = Path(__file__).resolve().parents[1] / "company_database"
for arg in sys.argv[1:]:
    p = Path(arg)
    d = json.loads(p.read_text(encoding="utf-8"))
    body = d.get("data") if isinstance(d.get("data"), dict) else d
    cin = ((body.get("company") or {}).get("cin") or "").upper()
    if not re.fullmatch(r"[A-Z0-9]{8,25}", cin) or "authorized_signatories" not in body:
        print(f"SKIPPED {p.name}: not a Probe42 comprehensive-details response with a company.cin")
        continue
    shutil.copyfile(p, DB / f"{cin}.json")
    print(f"stored {cin} ({(body['company'] or {}).get('legal_name')}), data last updated {(d.get('metadata') or {}).get('last_updated')}")
