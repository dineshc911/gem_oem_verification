"""Directors and individual-nationality resolution. Nationality is only ever taken from Probe42 fields; never inferred from name,
address, language or PAN. Missing -> UNKNOWN."""
from __future__ import annotations

from ..clients.probe42_client import Probe42Client, Probe42Error
from ..utils.validators import clean_id, is_din, mask_pan
from .evidence_service import EvidenceCollector


def parse_directors(body: dict, ev: EvidenceCollector) -> list[dict]:
    out = []
    sigs = body.get("authorized_signatories") or []
    for i, d in enumerate(sigs if isinstance(sigs, list) else []):
        if not isinstance(d, dict):
            continue
        base = f"authorized_signatories[{i}]"
        nat = d.get("nationality")
        refs = [ev.add("comprehensive-details", f"{base}.din", d.get("din"))]
        if nat:
            refs.append(ev.add("comprehensive-details", f"{base}.nationality", nat))
        out.append({"name": d.get("name"), "din": clean_id(d.get("din")) or None, "pan_masked": mask_pan(d.get("pan")),
                    "din_status": d.get("din_status"), "nationality": nat or "UNKNOWN", "nationality_source": "comprehensive-details" if nat else None,
                    "designation": d.get("designation"), "date_of_appointment": d.get("date_of_appointment"),
                    "date_of_cessation": d.get("date_of_cessation"), "is_current": not d.get("date_of_cessation"),
                    "verification_status": "RETRIEVED" if nat else "UNKNOWN", "evidence_refs": refs})
    return out


class NationalityResolver:
    """DIN -> nationality. Order: directors already in the comprehensive response, then Director Details API (API 2)."""

    def __init__(self, client: Probe42Client, directors: list[dict], ev: EvidenceCollector):
        self.client, self.ev = client, ev
        self.by_din = {d["din"]: d for d in directors if d.get("din")}
        self.cache: dict[str, dict] = {}

    async def resolve(self, name: str | None, din: str | None) -> dict:
        din = clean_id(din)
        if not is_din(din):
            return {"nationality": "UNKNOWN", "status": "UNKNOWN", "source": None, "evidence_refs": [],
                    "note": "no valid DIN/supported identifier; nationality is not inferred from name, address or PAN"}
        if din in self.cache:
            return self.cache[din]
        d = self.by_din.get(din)
        if d and d["nationality"] != "UNKNOWN":
            r = {"nationality": d["nationality"], "status": "RETRIEVED", "source": "comprehensive-details", "evidence_refs": d["evidence_refs"]}
        else:
            try:
                body = (await self.client.director_details(din))
                body = body.get("data", body) if isinstance(body, dict) else {}
                dr = body.get("director", body) if isinstance(body, dict) else {}
                nat = dr.get("nationality")
                matched = clean_id(dr.get("din")) == din
                ref = self.ev.add("directors/{dinorpan}", "director.nationality", nat) if nat and matched else None
                r = ({"nationality": nat, "status": "RETRIEVED", "source": "director-details", "evidence_refs": [ref]} if ref else
                     {"nationality": "UNKNOWN", "status": "UNKNOWN", "source": "director-details", "evidence_refs": [],
                      "note": "Director Details returned no nationality" if matched else "returned DIN does not match requested DIN"})
            except Probe42Error as e:
                r = {"nationality": "UNKNOWN", "status": "ERROR" if e.kind != "NOT_FOUND" else "UNKNOWN", "source": "director-details",
                     "evidence_refs": [], "note": f"{e.kind}: Director Details unavailable"}
        self.cache[din] = r
        return r
