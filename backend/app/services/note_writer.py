"""Per-test notes written by Python from `config/note_templates.json` (no model text). The evidence level picks the template.
The note is a summary: all values, URLs and excerpts stay in the row's `citations` / `values` / `detail`.
`n` (sites that agree with the accepted value) is the single count used by the badge and by the note."""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from ..utils.identifiers import decode_cin


@lru_cache(maxsize=4)
def _load(cfg_dir: str) -> dict:
    return json.loads((Path(cfg_dir) / "note_templates.json").read_text(encoding="utf-8"))


def site_name(tpl: dict, domain: str) -> str:
    d = (domain or "").lower().removeprefix("www.")
    names = tpl["site_names"]
    if d in names:
        return names[d]
    parts = d.split(".")
    for i in range(len(parts) - 1):  # a sub-domain of a known site
        if ".".join(parts[i:]) in names:
            return names[".".join(parts[i:])]
    return (parts[-2] if len(parts) >= 2 else d).capitalize() or "an open source"


def _short(v, limit: int = 60) -> str:
    if v is None or v == "":
        return ""
    t = ", ".join(map(str, v)) if isinstance(v, list) else str(v)
    t = re.sub(r"\s+", " ", t).strip().rstrip(".")
    return t if len(t) <= limit else t[: limit - 1].rsplit(" ", 1)[0] + "…"


def _first_clause(text: str) -> str:
    return re.split(r"\s[-–]\s|\s\(|[.;:]\s|[.;:]$", (text or "").strip())[0].strip()


def _domains(r: dict) -> list[str]:
    """Distinct registrable domains that agree with the accepted value: the first value group when the evaluator kept groups, else every citation."""
    vals = r.get("values") or []
    if vals and isinstance(vals[0], dict) and vals[0].get("domains") is not None and r.get("level") != "TRIGGERED":
        d = [x for x in vals[0]["domains"] if x]
        if d:
            return d
    out: list[str] = []
    for c in r.get("citations") or []:
        if c.get("site") and c["site"] not in out:
            out.append(c["site"])
    return out


def sites_count(r: dict) -> int:
    return len(_domains(r))


def badge(tpl: dict, r: dict) -> str:
    t = tpl["badge"].get(r["level"])
    n = sites_count(r)
    return t.format(n=f"{n} site{'s' if n != 1 else ''}") if t else r["level_label"]


def _is_conflict(r: dict) -> bool:
    vals = r.get("values") or []
    return r["level"] in ("PUBLIC_SINGLE", "DECLARATION") and len([v for v in vals if isinstance(v, dict) and v.get("value") not in (None, "")]) > 1


def _cap(text: str, limit: int) -> str:
    text = text.replace("….", "…")
    w = text.split()
    return text if len(w) <= limit else " ".join(w[:limit]).rstrip(",;:") + "…"


def checked_sites(cfg_dir: str, evidence: list) -> list[str]:
    """Short names of the distinct sites the run's findings were read from (the pages checked), in the order first seen."""
    from . import field_verification as fv
    tpl = _load(str(cfg_dir))
    out: list[str] = []
    for e in evidence:
        d = fv.domain(e.source_url) if getattr(e, "source_url", None) else ""
        if d and site_name(tpl, d) not in out and not d.endswith("rdap.verisign.com"):
            out.append(site_name(tpl, d))
    return out


def render(cfg_dir: str, r: dict, *, kind: str, cin: str = "", gstin: str = "", tool_need: str = "", checked: list[str] | None = None) -> str:
    """The note for one result row r (oem_scoring.result shape). Only the facts in r are used."""
    tpl = _load(str(cfg_dir))
    t, lvl, cap = tpl["templates"], r["level"], tpl["max_words"]
    detail = r.get("notes") or ""
    value = _short(r.get("value")) or _short(_first_clause(detail))
    doms = _domains(r)
    names = [site_name(tpl, d) for d in doms]
    site = names[0] if names else "an open source"
    if r.get("hard_flag") or lvl == "TRIGGERED":
        reason = _first_clause(r.get("hard_flag_reason") or detail) or "Hard flag"
        finding = value or reason
        text = t["TRIGGERED"].format(finding=_short(finding, 45), source=", ".join(names[:2]) or "open sources", flag_reason=_short(reason, 60))
        return _cap(text, cap)
    if lvl == "UNRESOLVED":
        if kind == "declaration":  # Annexure III: the officer uploads it; the AI note (when on) replaces this wording
            return t["UNRESOLVED_ANNEXURE"]
        if tool_need:  # only the tests whose tool is a paid slot worth naming (7: Annexure III, 12: BEN-2)
            return t["UNRESOLVED_TOOL"].format(tools=tool_need)
        act = tpl["next_action_by_kind"].get(kind, tpl["next_action_by_kind"]["default"]).format(gstin=gstin or "the GSTIN")
        sites = ", ".join((checked or [])[:6])
        return _cap(t["UNRESOLVED"].format(checked=f": {sites}" if sites else "", next_action=f" {act}" if act else ""), cap)
    if lvl == "NOT_APPLICABLE":
        return _cap(t["NOT_APPLICABLE"].format(reason=_short(_first_clause(detail) or "no such party", 120)), cap)
    if lvl == "DECODED":
        d = decode_cin(cin)
        if d.get("valid") and d["kind"] == "CIN":
            return _cap(t["DECODED"].format(cin_type="CIN", listed=d["listed_name"].capitalize(), company_type=d["type"], state=d.get("state_name") or "India", year=d["year"]), cap)
        return "Valid LLPIN format." if d.get("valid") else _short(detail, 120)
    if _is_conflict(r):
        a, b = r["values"][0], r["values"][1]
        sa = site_name(tpl, (a.get("domains") or [""])[0])
        sb = site_name(tpl, (b.get("domains") or [""])[0])
        return _cap(t["CONFLICT"].format(site_a=sa, value_a=_short(a["value"], 28), site_b=sb, value_b=_short(b["value"], 28)), cap)
    if lvl == "GOVERNMENT":
        gov = [site_name(tpl, c["site"]) for c in r.get("citations") or [] if c.get("class") == "GOVERNMENT"] or names
        return _cap(t["GOVERNMENT"].format(gov_source=(gov or ["a government record"])[0], value_short=value or "found"), cap)
    if lvl == "PUBLIC_AGREE" and len(doms) == 1:  # first-party evidence (own website, contact page, store page): one source, named once
        return _cap(t["SOCIAL"].format(value_short=value or "Found", site=site), cap)
    if lvl == "PUBLIC_AGREE":
        return _cap(t["PUBLIC_AGREE"].format(value_short=value or "Found", n=len(doms), site_names=", ".join(names[:4])), cap)
    if lvl == "SOCIAL":
        return _cap(t["SOCIAL"].format(value_short=value or "Found", site=site), cap)
    suffix = f": {value}" if value else ""
    return _cap(t[lvl].format(site=site, value_suffix=suffix), cap)


def searched_by_agent(cfg_dir: str, events: list[dict]) -> dict[str, list[str]]:
    """{agent: short site names} the agent's own web_search / web_fetch calls reached, from the run's tool.completed events (metadata.queries / metadata.fetched):
    the hosts of the fetched URLs, `site:` operators in the queries, and any known site named in a query (IndiaMART, Amazon...). Order of first use."""
    from . import field_verification as fv
    tpl = _load(str(cfg_dir))
    known = {v.lower(): v for v in tpl["site_names"].values()}
    out: dict[str, list[str]] = {}
    for ev in events:
        md = ev.get("metadata") or {}
        agent = ev.get("agent_name")
        if ev.get("tool_name") != "claude_web" or not agent or not (md.get("queries") or md.get("fetched")):
            continue
        names = out.setdefault(agent, [])
        found: list[str] = []
        for q in md.get("queries") or []:
            q = str(q)
            found += [site_name(tpl, d) for d in re.findall(r"site:([\w.-]+)", q, re.I)]
            found += [v for k, v in known.items() if len(k) > 3 and k in q.lower()]
        for u in md.get("fetched") or []:
            d = fv.domain(str(u))
            if d:
                found.append(site_name(tpl, d))
        for n in found:
            if n not in names:
                names.append(n)
    return out


def events_for_run(application_id: str, run_id: str) -> list[dict]:
    """The run's persisted events (events.jsonl); empty when there are none (replay, fixtures)."""
    try:
        from ..config import get_settings
        from .storage_service import Storage
        path = Storage(get_settings().data_dir).run_dir(application_id, run_id) / "events.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip().startswith("{")]
    except Exception:  # noqa: BLE001 - notes never fail a run
        return []
