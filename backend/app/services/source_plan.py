"""A2/A3/A4: the source plan, the shared evidence pool keyed by FACT, and the missing-facts list handed to agents.

Facts (not tests) are what the pool is keyed by: `parent` (parent.*), `shareholding` (holder.pct:* / holder.country:*), `control` (control.*, director.nationality:*),
`nature` (business.nature), `upstream` (layer.* with direction upstream). One fact found once serves every test that needs it."""
from __future__ import annotations

import json
from pathlib import Path

from ..schemas.evidence import Evidence
from . import oem_scoring as oem

FACT_OF_PREFIX = (("holder.pct:", "shareholding"), ("holder.country:", "shareholding"), ("parent.", "parent"), ("gleif.parent.", "parent"), ("gleif.ultimate_parent.", "parent"),
                  ("control.", "control"), ("director.nationality:", "control"), ("business.nature", "nature"), ("layer.", "upstream"), ("pn3.", "upstream"))
USABLE = ("ACCESSIBLE", "SEARCH_SNIPPET_ONLY")


def load(cfg_dir: Path) -> dict:
    return json.loads((Path(cfg_dir) / "public_sources.json").read_text(encoding="utf-8"))


def plan_for(cfg_dir: Path, company_type: str) -> dict[str, list[str]]:
    p = load(cfg_dir)
    block = p.get(company_type) or p["unlisted_indian"]
    if block.get("same_as"):
        block = p[block["same_as"]]
    return {fact: srcs for fact, srcs in block.items() if not fact.startswith("_") and fact != "same_as"}


def fact_of(field_name: str) -> str | None:
    return next((f for pre, f in FACT_OF_PREFIX if field_name.startswith(pre)), None)


def pool(evidence: list[Evidence]) -> dict[str, list[Evidence]]:
    """A4: every usable finding keyed by fact."""
    out: dict[str, list[Evidence]] = {}
    for e in evidence:
        f = fact_of(e.field_name)
        if f and e.access_status.value in USABLE and e.observed_value not in (None, "", []):
            out.setdefault(f, []).append(e)
    return out


FACT_TEST = {"parent": 2, "shareholding": 8, "upstream": 3, "control": 9, "nature": 4}  # the test whose result says the fact is decided
FULL_LEVELS = ("GOVERNMENT", "PUBLIC_AGREE", "SOCIAL", "NOT_APPLICABLE")  # one GOVERNMENT source, or two PUBLIC sources that agree (the scoring's own rule)


def decided(cfg_dir: Path, evidence: list[Evidence], fact: str, cin: str = "", name: str = "") -> bool:
    """A fact is decided when the test that reads it already reaches a full level from the evidence so far: one GOVERNMENT source, or two PUBLIC sources that agree.
    The same code scores the run later, so 'decided' here and 'full marks' there cannot disagree."""
    no = FACT_TEST.get(fact)
    if no is None:
        return False
    rules = oem.load_rules(cfg_dir)
    res = oem.evaluate_tests(rules, evidence, cin, name)
    return res[no]["level"] in FULL_LEVELS


def missing_facts(cfg_dir: Path, evidence: list[Evidence], company_type: str, wanted: list[str], cin: str = "", name: str = "") -> list[str]:
    plan = plan_for(cfg_dir, company_type)
    rules = oem.load_rules(cfg_dir)
    res = oem.evaluate_tests(rules, evidence, cin, name)
    return [f for f in wanted if f in plan and res[FACT_TEST[f]]["level"] not in FULL_LEVELS]
