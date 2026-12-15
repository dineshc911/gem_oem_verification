"""Run a demo case through the HTTP API (backend must be running). Usage: python scripts/run_demo.py [case_id|all]"""
import json
import sys
import urllib.request

BASE = "http://127.0.0.1:8000/api/v1"


def call(path, data=None):
    req = urllib.request.Request(BASE + path, data=b"" if data else None, method="POST" if data else "GET")
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())


cases = [c["case_id"] for c in call("/demo/cases")["cases"]] if (sys.argv[1:] or ["all"])[0] == "all" else sys.argv[1:]
for cid in cases:
    run = call(f"/demo/cases/{cid}/run?wait=true", data=True)
    sc = call(f"/applications/{run['application_id']}/scorecard")
    rec = sc["recommendation"]
    print(f"{cid}: {rec['recommendation']} | score {rec['metrics']['verified_match_score']} | coverage {rec['metrics']['evidence_coverage']}% | "
          f"mandatory {rec['mandatory_rule_status']} | final decision: {rec['final_decision_status']} | app {run['application_id']}")
