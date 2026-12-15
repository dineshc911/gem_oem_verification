"""Deterministic scoring of the 28 OEM verification tests (config/test_list.json). No model, no network, no company data.

The research agents (and the free tools) only report what each site says, one finding per site. This module decides everything else:
  * which source class each finding comes from (config/source_classes.json) and how many INDEPENDENT sources back a value,
  * the evidence level and its multiplier (config/business_rules.json -> oem_scoring.evidence_multipliers),
  * the hard flags (explicit Python rules, one per test whose sheet says so),
  * score per test = marks x multiplier (0 when a hard flag is raised; 0 when unresolved),
  * the verdict (Rejected / Hold / Selected), a recommendation only: the application stays PENDING_HUMAN_REVIEW.

An unresolved test scores 0 and does nothing else (critical or not). Taiwan is not a land-border country; Hong Kong counts as China.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from functools import lru_cache
from pathlib import Path

from ..schemas.evidence import Evidence
from ..utils import id_checks
from ..utils.identifiers import decode_cin, entity_type_conflict
from . import field_verification as fv

GOV, PUBLIC, OFFLINE, DECL = "GOVERNMENT", "PUBLIC", "OFFLINE", "DECLARATION"
# evidence levels (keys of oem_scoring.evidence_multipliers)
L_GOV, L_AGREE, L_SOCIAL, L_SINGLE, L_DECL, L_NA, L_UNRES, L_TRIG, L_DECODED = (
    "GOVERNMENT", "PUBLIC_AGREE", "SOCIAL", "PUBLIC_SINGLE", "DECLARATION", "NOT_APPLICABLE", "UNRESOLVED", "TRIGGERED", "DECODED")
USABLE = ("ACCESSIBLE", "SEARCH_SNIPPET_ONLY", "MANUAL_EVIDENCE")
GSTIN_RE = fv.GSTIN_RE
PAN_RE = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")


# ------------------------------------------------------------------ configuration
@dataclass
class Rules:
    tests: list[dict]
    items: dict[int, dict]
    sections: list[dict]
    mult: dict[str, float]
    labels: dict[str, str]
    verdict: dict
    min_agree: int
    border: set[str]
    aliases: dict[str, str]
    iso2: dict[str, str]
    generic: set[str]
    status_bad: list[str]
    gst_bad: list[str]
    adverse_kw: list[str]
    none_tokens: list[str]
    b2b: list[str]
    manufacturing_div: set[int]
    trading_div: set[int]
    threshold: float
    new_days: int
    gov_domains: list[str]
    public_domains: list[str]
    default_class: str
    provider_classes: dict[str, str]
    declaration_types: set[str]
    categories: dict = field(default_factory=dict)  # shareholding categories (test 8)
    tolerance: float = 0.5  # two sources give the same figure when within this many points
    aggregators: list = field(default_factory=list)  # registry aggregator domains (not the company's own page)
    inference_words: list = field(default_factory=list)
    tools: dict[str, list[str]] = field(default_factory=dict)


@lru_cache(maxsize=8)
def _load(cfg_dir: str) -> Rules:
    d = Path(cfg_dir)
    tests = json.loads((d / "test_list.json").read_text(encoding="utf-8"))
    prof = json.loads((d / "profile_scorecard.json").read_text(encoding="utf-8"))
    biz = json.loads((d / "business_rules.json").read_text(encoding="utf-8"))["oem_scoring"]
    sc = json.loads((d / "source_classes.json").read_text(encoding="utf-8"))
    by_no = {t["no"]: t for t in tests}
    items = {it["no"]: {**it, **{k: by_no[it["no"]][k] for k in ("marks", "critical", "social", "section", "test")}} for s in prof["sections"] for it in s["items"]}
    lb = biz["land_border"]
    return Rules(tests=tests, items=items, sections=prof["sections"], mult=biz["evidence_multipliers"], labels=biz["evidence_labels"], verdict=biz["verdict"],
                 min_agree=biz["min_agreeing_public_domains"], border=set(lb["countries"]), aliases=lb["aliases"], iso2=lb["iso2"],
                 generic=set(biz["generic_name_words"]), status_bad=biz["status_bad_words"], gst_bad=biz["gst_bad_words"],
                 adverse_kw=biz["adverse_news_keywords"], none_tokens=biz["none_tokens"], b2b=biz["b2b_keywords"],
                 manufacturing_div=set(biz["manufacturing_nic_divisions"]), trading_div=set(biz["trading_nic_divisions"]),
                 threshold=float(biz["ownership_threshold_pct"]), new_days=int(biz["new_company_days"]), gov_domains=sc["government_domains"],
                 public_domains=sc["public_domains"], default_class=sc["default_class"], provider_classes=sc["provider_classes"],
                 declaration_types=set(sc["seller_declaration_source_types"]), tools=prof.get("tools_for_test", {}), categories=biz["shareholding_categories"],
                 tolerance=float(biz["figure_tolerance_pts"]), aggregators=sc["registry_aggregators"], inference_words=biz["inference_words"])


def load_rules(cfg_dir) -> Rules:
    return _load(str(cfg_dir))


# ------------------------------------------------------------------ source classes
def _host(url: str | None) -> str:
    from urllib.parse import urlparse
    return (urlparse(url or "").hostname or "").lower().removeprefix("www.")


def source_class(rules: Rules, url: str | None = None, provider: str | None = None, source_type: str | None = None) -> str:
    """GOVERNMENT / PUBLIC / OFFLINE / DECLARATION. Provider (a tool we called) first, then the declaration type, then the domain."""
    if provider and provider in rules.provider_classes:
        return rules.provider_classes[provider]
    if (source_type or "") in rules.declaration_types:
        return DECL
    host = _host(url)
    if host and any(host == d or host.endswith("." + d) for d in rules.gov_domains):
        return GOV
    return rules.default_class


@dataclass
class Src:
    domain: str
    cls: str
    url: str | None
    source: str | None
    value: str
    access: str
    field: str = ""

    def cite(self) -> dict:
        return {"source": self.source or self.domain, "site": self.domain, "url": self.url, "value": self.value[:300], "access": self.access, "class": self.cls}


def make_src(rules: Rules, e: Evidence) -> Src:
    v = e.observed_value
    val = ", ".join(map(str, v)) if isinstance(v, list) else str(v)
    dom = fv.domain(e.source_url) if e.source_url else (e.provider_name or e.source_name or "")
    return Src(dom, source_class(rules, e.source_url, e.provider_name, e.source_type), e.source_url, e.source_name, val, e.access_status.value, e.field_name)


def raw_usable(e: Evidence) -> bool:
    return e.access_status.value in USABLE and e.observed_value not in (None, "", [])


def usable(e: Evidence) -> bool:
    return raw_usable(e) and not fv.NEGATIVE.match(str(e.observed_value))


# ------------------------------------------------------------------ evidence level
def group_level(srcs: list[Src], rules: Rules, social: bool = False) -> str:
    """One value, its sources -> level. >=1 GOVERNMENT = full; >= min_agree distinct PUBLIC domains = full; one PUBLIC domain (or the same
    domain twice) = half; social tests need one source; a seller declaration alone = half; nothing = unresolved."""
    if any(s.cls in (GOV, OFFLINE) for s in srcs):
        return L_GOV
    pub = {s.domain for s in srcs if s.cls == PUBLIC and s.domain}
    if social and pub:
        return L_SOCIAL
    if len(pub) >= rules.min_agree:
        return L_AGREE
    if pub:
        return L_SINGLE
    return L_DECL if any(s.cls == DECL for s in srcs) else L_UNRES


def lower(a: str, b: str, rules: Rules) -> str:
    return a if rules.mult[a] <= rules.mult[b] else b


def combine_levels(groups: list[list[Src]], rules: Rules, social: bool = False) -> tuple[str, bool]:
    """Several distinct values for the same fact: record all and use the LOWER level (never above one public source). -> (level, conflict)."""
    groups = [g for g in groups if g]
    if not groups:
        return L_UNRES, False
    lv = [group_level(g, rules, social) for g in groups]
    if len(groups) == 1 or social:
        return (lv[0] if len(groups) == 1 else max(lv, key=lambda x: rules.mult[x])), False
    out = lv[0]
    for x in lv[1:]:
        out = lower(out, x, rules)
    return lower(out, L_SINGLE, rules), True


def cluster(field_name: str, evs: list[Evidence], rules: Rules, norm_fn=None) -> list[dict]:
    """Group usable findings whose normalised values agree: [{norm, value, srcs}], best supported first."""
    out: list[dict] = []
    for e in evs:
        if not usable(e):
            continue
        n = norm_fn(e.observed_value) if norm_fn else fv.normalize(field_name if e.field_name == field_name else e.field_name, e.observed_value)
        if n is None:
            continue
        s = make_src(rules, e)
        if not s.domain:
            continue
        g = next((g for g in out if g["norm"] == n or fv.same(field_name, g["norm"], n)), None)
        if g is None:
            g = {"norm": n, "value": s.value, "srcs": []}
            out.append(g)
        if not any(x.domain == s.domain and x.url == s.url for x in g["srcs"]):
            g["srcs"].append(s)
    return sorted(out, key=lambda g: -len({s.domain for s in g["srcs"]}))


def level_for_findings(field_name: str, findings: list[Evidence], rules: Rules, social: bool = False) -> tuple[str, list[dict], bool]:
    gs = cluster(field_name, [e for e in findings if e.field_name == field_name], rules)
    lvl, conflict = combine_levels([g["srcs"] for g in gs], rules, social)
    return lvl, gs, conflict


# ------------------------------------------------------------------ countries
def _words(s: str) -> str:
    return " ".join(re.sub(r"[^a-z ]", " ", str(s or "").lower()).split())


class Border:
    def __init__(self, rules: Rules):
        self.r = rules
        self.names = sorted([*rules.border, *(a for a, t in rules.aliases.items() if t in rules.border)], key=len, reverse=True)

    def canon(self, v) -> str:
        raw = str(v or "").strip()
        if re.fullmatch(r"[A-Za-z]{2}", raw) and raw.upper() in self.r.iso2:
            return self.r.iso2[raw.upper()]
        t = _words(raw)
        if t in self.r.aliases:
            return self.r.aliases[t]
        if "taiwan" in t and "peoples republic" not in t:
            return "taiwan"  # Taiwan is not a land-border country
        for n in self.names:
            if re.search(rf"\b{re.escape(n)}\b", t):
                return self.r.aliases.get(n, n)
        if re.search(r"\bindia\b", t):
            return "india"
        return t

    def is_border(self, v) -> bool:
        return self.canon(v) in self.r.border


def is_none_statement(rules: Rules, v) -> bool:
    t = _words(v)
    return any(t == _words(x) or t.startswith(_words(x) + " ") for x in rules.none_tokens)


# ------------------------------------------------------------------ test context and results
@dataclass
class Ctx:
    rules: Rules
    cin: str
    name: str
    decoded: dict
    findings: list[Evidence]
    border: Border
    checked: bool
    results: dict[int, dict] = field(default_factory=dict)
    aux: dict = field(default_factory=dict)  # facts one test leaves for a later one (test 8 -> test 3)

    def pick(self, item: dict) -> list[Evidence]:
        f, p = set(item.get("fields") or []), tuple(item.get("prefix") or [])
        return [e for e in self.findings if e.field_name in f or (p and e.field_name.startswith(p))]


def result(rules: Rules, item: dict, level: str, *, value=None, srcs: list[Src] | None = None, note: str = "", hard: str | None = None,
           review: str | None = None, values: list | None = None, adverse: bool = False) -> dict:
    if hard:
        level = L_TRIG
    mult = rules.mult[level]
    marks = item["marks"]
    cites, seen = [], set()
    for s in sorted(srcs or [], key=lambda s: (s.cls != GOV, s.cls != PUBLIC)):
        k = (s.domain, s.url)
        if s.domain and k not in seen and len(cites) < 5:
            seen.add(k)
            cites.append(s.cite())
    return {"no": item["no"], "id": item["id"], "label": item["test"], "critical": item["critical"], "marks": marks, "level": level,
            "level_label": rules.labels[level], "multiplier": mult, "score": 0.0 if hard else round(marks * mult, 2), "hard_flag": bool(hard),
            "hard_flag_reason": hard, "review_note": review, "value": value, "values": values or [], "citations": cites, "notes": note, "adverse_news": adverse}


def unresolved(rules: Rules, item: dict, why: str) -> dict:
    return result(rules, item, L_UNRES, note=why)


def not_applicable(rules: Rules, item: dict, why: str) -> dict:
    return result(rules, item, L_NA, note=why)


# ------------------------------------------------------------------ land-border tests
def _country_rows(ctx: Ctx, evs: list[Evidence], *, quote_for_none: bool = False):
    """(country, finding) rows. With quote_for_none, a 'no holding company' statement counts only when the finding quotes the page line (evidence_excerpt)."""
    rows = []
    for e in evs:
        if not raw_usable(e):
            continue
        if is_none_statement(ctx.rules, e.observed_value):
            if quote_for_none and not (e.evidence_excerpt or "").strip():
                continue
            rows.append(("none", e))
        else:
            rows.append((ctx.border.canon(e.observed_value), e))
    return rows


def _no_parent_from_promoters(ctx: Ctx, item: dict) -> dict | None:
    """Test 2 for a listed company: no holding company when the promoters are Indian (foreign promoter holding 0%, or every named promoter holder is an
    Indian individual / trust / company), GLEIF shows a reporting exception or nothing, and no source names a holding company."""
    r = ctx.rules
    if not ctx.cin.startswith("L"):
        return None
    named_parent = [e for e in ctx.findings if raw_usable(e) and (
        (e.field_name == "parent.name" and not is_none_statement(r, e.observed_value)) or
        (e.field_name in ("parent.country", "gleif.parent.country") and not is_none_statement(r, e.observed_value)))]
    if named_parent:
        return None
    pv = promoters_view(ctx)
    if pv["country"] != "india" or pv["foreign_pct"] > 0 or not pv["srcs"]:
        return None
    return result(r, item, pv["level"], value="none", srcs=pv["srcs"],
                  note="No holding company: promoters are Indian (foreign promoter holding 0%).")


def ev_country(ctx: Ctx, item: dict, *, hard_ok: bool = True) -> dict:
    """Countries named for the entity / parent / layer. Any land-border country = triggered. India (test 1) or 'no holding company' (test 2)
    or a non-land-border country = pass at the level of the sources that say so."""
    r = ctx.rules
    rows = _country_rows(ctx, ctx.pick(item), quote_for_none=item["no"] == 2)
    if not rows and item["no"] == 2 and (derived := _no_parent_from_promoters(ctx, item)):
        return derived
    if not rows:
        gleif = " GLEIF reports a parent reporting exception, which is supporting evidence only: a page stating there is no holding company is still needed." if (
            item["no"] == 2 and any(e.field_name.startswith("gleif.parent.exception") for e in ctx.findings)) else ""
        return unresolved(r, item, "No source gave this: " + item.get("unresolved_when", "not found") + "." + gleif)
    hit = [(c, e) for c, e in rows if c in r.border]
    if hit:
        srcs = [make_src(r, e) for _c, e in hit]
        names = ", ".join(sorted({c for c, _ in hit}))
        msg = f"{item['test']}: a holder/parent/controller/entity is in a land-border country ({names}): " + "; ".join(s.value[:80] for s in srcs[:2])
        return result(r, item, L_TRIG, value=names, srcs=srcs, hard=msg if hard_ok else None, review=None if hard_ok else msg, note=msg)
    groups: dict[str, list[Src]] = {}
    for c, e in rows:
        groups.setdefault(c, []).append(make_src(r, e))
    if item["no"] == 1 and "india" not in groups:
        return unresolved(r, item, f"The registered country is {', '.join(sorted(groups))}, not India: an Indian CIN/LLPIN was not confirmed.")
    lvl, conflict = combine_levels(list(groups.values()), r)
    shown = ", ".join(sorted(groups))
    return result(r, item, lvl, value=shown, srcs=[s for g in groups.values() for s in g], values=[{"value": k, "domains": sorted({s.domain for s in v})} for k, v in groups.items()],
                  note=("Sources disagree; lower level used. " if conflict else "") + f"No land-border country found ({shown}).")


def _pct(v) -> float | None:
    m = re.search(r"(\d+(?:\.\d+)?)", str("" if v is None else v).replace(",", ""))
    return float(m.group(1)) if m else None


def _category_of(rules: Rules, holder: str) -> str | None:
    t = re.sub(r"[^a-z]+", " ", str(holder).lower()).strip()
    for key, c in rules.categories.items():
        if t == key.replace("_", " ") or t in c["aliases"]:
            return key
    return None


def _figure_level(rules: Rules, figs: list[tuple[float, Src]], *, same_side_of: float | None = None) -> tuple[float, str, list[Src]]:
    """One holder's figure from several sources -> (accepted figure, level, sources). An exchange filing (GOVERNMENT) is enough; otherwise two
    independent domains whose figures are within the tolerance (0.5 points) are full; one domain, or figures that disagree, are one public source.
    same_side_of: for a figure that only matters through a limit (the FII/FPI share in the worst case), two independent domains whose figures all
    stay at or below that limit also agree (the sources show different quarters; the conclusion is the same)."""
    best: tuple[int, float, list[Src]] = (-1, 0.0, [])
    for p, _s in figs:
        near = [s for q, s in figs if abs(q - p) <= rules.tolerance]
        score = (2 if any(s.cls in (GOV, OFFLINE) for s in near) else 0) + len({s.domain for s in near})
        if score > best[0]:
            best = (score, p, near)
    p, near = best[1], best[2]
    lvl = group_level(near, rules)
    if same_side_of is not None and rules.mult[lvl] < rules.mult[L_AGREE]:
        every = [s for _q, s in figs]
        if len({s.domain for s in every if s.cls == PUBLIC}) >= rules.min_agree and all(q <= same_side_of for q, _s in figs):
            lvl = L_AGREE
    return p, lvl, [s for _q, s in figs]


def _holdings(ctx: Ctx, item: dict) -> dict:
    """The holder.pct / holder.country findings of test 8, grouped: figures per holder (categories and named holders), countries, sources."""
    r = ctx.rules
    figs: dict[str, list[tuple[float, Src]]] = {}
    label: dict[str, str] = {}
    cats: set[str] = set()
    country: dict[str, str] = {}
    csrc: dict[str, list[Src]] = {}
    for e in ctx.pick(item):
        if not raw_usable(e) or ":" not in e.field_name:
            continue
        kind, rest = e.field_name.split(":", 1)
        name = rest.split("@", 1)[0].strip()
        cat = _category_of(r, name)
        key = cat or fv.norm_company_name(name)
        if kind == "holder.pct":
            p = _pct(e.observed_value)
            if p is not None:
                src = make_src(r, e)
                if key == "retail_and_others":  # a page that splits Retail and Others (e.g. 11.785 + 12.048): both are "public"; add them per page
                    same = next((i for i, (_q, s2) in enumerate(figs.get(key, [])) if s2.url == src.url and name.lower() != label.get(key, "").lower()), None)
                    if same is not None:
                        q0, s0 = figs[key][same]
                        figs[key][same] = (q0 + p, s0)
                        continue
                figs.setdefault(key, []).append((p, src))
                label.setdefault(key, name)
                if cat:
                    cats.add(cat)
        elif kind == "holder.country":
            country[key] = ctx.border.canon(e.observed_value)
            csrc.setdefault(key, []).append(make_src(r, e))
    return {"figs": figs, "label": label, "cats": cats, "country": country, "csrc": csrc}


def promoters_view(ctx: Ctx, h: dict | None = None) -> dict:
    """Where the promoters are from. India when promoters_foreign is 0, or every named promoter holder is Indian; the foreign promoter % (if any) is
    returned separately. -> {country: india|<land-border>|unknown, level, srcs, foreign_pct, basis}."""
    r = ctx.rules
    h = h or _holdings(ctx, r.items[8])
    figs, country, csrc = h["figs"], h["country"], h["csrc"]
    named = [k for k in figs if k not in h["cats"] and k not in ("promoters_foreign", "promoters_indian")]
    if country.get("promoters"):
        return {"country": country["promoters"], "level": group_level(csrc["promoters"], r), "srcs": csrc["promoters"], "foreign_pct": 0.0, "basis": "stated"}
    if "promoters_foreign" in figs:
        pf, lvl, srcs = _figure_level(r, figs["promoters_foreign"])
        if r.mult[lvl] < r.mult[L_AGREE] and len(figs.get("promoters", [])) >= 2:
            # the foreign share is on one public page; the promoter TOTAL of two independent sites agrees (28.50 = 28.50): two agreeing sources
            _tp, tl, tsrc = _figure_level(r, figs["promoters"])
            if tl == L_AGREE and pf == 0:
                lvl, srcs = L_AGREE, srcs + tsrc
        return {"country": "india", "level": lvl, "srcs": srcs, "foreign_pct": pf, "basis": "promoters_foreign"}
    known = [k for k in named if k in country]
    if known and len(known) == len(named) and all(country[k] == "india" for k in known):
        srcs = [s for k in known for s in csrc[k]]
        return {"country": "india", "level": group_level(srcs, r), "srcs": srcs, "foreign_pct": 0.0, "basis": "named"}
    bor = next((country[k] for k in known if country[k] in r.border), None)
    return {"country": bor or "unknown", "level": L_UNRES, "srcs": [], "foreign_pct": 0.0, "basis": "none"}


def ev_ownership(ctx: Ctx, item: dict) -> dict:
    """Test 8. Shareholding-pattern categories (promoters, fii_fpi, mutual_funds, other_dii, government, retail_and_others) and named holders of 5% or more.
    Countries are set here: MF / DII / government / resident retail = India; promoters = India per promoters_view; FII/FPI = foreign_unknown.
    Worst case: land-border % + foreign_unknown % (+ any foreign promoter %) at or below the limit is a pass, even if all of it were land-border."""
    r = ctx.rules
    h = _holdings(ctx, item)
    figs, label, cats, country, csrc = h["figs"], h["label"], h["cats"], h["country"], h["csrc"]
    if not figs:
        return unresolved(r, item, "No shareholding found: " + item.get("unresolved_when", "") + ".")
    cats.discard("promoters_foreign")  # shares OF the promoters, not separate holders
    cats.discard("promoters_indian")
    pct, level, fsrc = {}, {}, {}
    for k, f in figs.items():
        pct[k], level[k], fsrc[k] = _figure_level(r, f, same_side_of=r.threshold if k == "fii_fpi" else None)
    named = [k for k in pct if k not in cats and k not in ("promoters_foreign", "promoters_indian")]
    border_named = sum(pct[k] for k in named if country.get(k) in r.border)
    if cats:  # category mode: countries are set in code
        pv = promoters_view(ctx, h)
        ctry: dict[str, str] = {}
        for k in cats:
            c = r.categories[k]["country"]
            ctry[k] = pv["country"] if c == "promoters" else c
        border_total = border_named + sum(pct[k] for k in cats if ctry[k] in r.border)
        foreign = sum(pct[k] for k in cats if ctry[k] in ("foreign_unknown", "unknown")) + (pv["foreign_pct"] if "promoters" in cats else 0.0)
        dii_note = ""
        if "dii_total" in cats and ("mutual_funds" in cats or "other_dii" in cats):
            parts = pct.get("mutual_funds", 0.0) + pct.get("other_dii", 0.0)
            if abs(pct["dii_total"] - parts) > r.tolerance:
                dii_note = f" DIIs total {pct['dii_total']:g}% differs from mutual funds + other DIIs ({parts:g}%)."
        # DIIs are reported either as one row (dii_total) or split (mutual_funds + other_dii): count them once
        covered = sum(pct[k] for k in cats if not (k == "dii_total" and ("mutual_funds" in cats or "other_dii" in cats)))
        remainder = max(0.0, 100.0 - covered) if covered < 95.0 else 0.0  # categories that were not reported could hold anything
        worst = border_total + foreign + remainder
        rows = [{"holder": label[k], "pct": pct[k], "country": ctry.get(k) or country.get(k, "unknown"), "category": k in cats} for k in sorted((k for k in pct if k not in ("promoters_foreign", "promoters_indian")), key=lambda x: -pct[x])]
        allsrc = [s for v in fsrc.values() for s in v] + [s for v in csrc.values() for s in v]
        ctx.aux[8] = {"rows": rows, "srcs": allsrc, "promoters": pv["country"] if "promoters" in cats else None}
        if border_total > r.threshold:
            msg = f"Land-border holders together hold {border_total:g}% (more than {r.threshold:g}%)."
            return result(r, item, L_TRIG, value=f"{border_total:g}%", srcs=allsrc, hard=msg, note=msg, values=rows)
        if worst > r.threshold:
            why = "the promoters' nationality is not shown" if "promoters" in cats and pv["country"] == "unknown" else "FII/FPI and unreported categories"
            return unresolved(r, item, f"Land-border holdings are {border_total:g}%, but {foreign + remainder:g}% is held by holders whose country is not known ({why}): "
                                       f"even if all of it were land-border the total ({worst:g}%) could exceed {r.threshold:g}%.")
        # the level follows the facts the pass rests on: the foreign-unknown share and where the promoters are from
        decisive = [level[k] for k in cats if ctry[k] in ("foreign_unknown", "unknown")]
        if "promoters" in cats:
            decisive.append(pv["level"])
        lvl = min(decisive, key=lambda L: r.mult[L], default=L_UNRES)
        note = f"Foreign holders total {worst:g}%; even if all were land-border, that is below {r.threshold:g}%." if worst < r.threshold else \
            f"Foreign holders total {worst:g}%; even if all were land-border, that is not above {r.threshold:g}%."
        return result(r, item, lvl, value=f"{border_total:g}% land-border", srcs=allsrc, note=note + dii_note, values=rows)
    border_total = border_named
    unknown_total = sum(p for h2, p in pct.items() if h2 not in country)
    allsrc = [s for v in fsrc.values() for s in v] + [s for v in csrc.values() for s in v]
    rows = [{"holder": label[k], "pct": p, "country": country.get(k, "unknown")} for k, p in sorted(pct.items(), key=lambda x: -x[1])]
    ctx.aux[8] = {"rows": rows, "srcs": allsrc, "promoters": None}
    if border_total > r.threshold:
        msg = f"Land-border holders together hold {border_total:g}% (more than {r.threshold:g}%)."
        return result(r, item, L_TRIG, value=f"{border_total:g}%", srcs=[s for k in pct if country.get(k) in r.border for s in fsrc[k]], hard=msg, note=msg, values=rows)
    known = [s for k in pct if k in country for s in fsrc[k]]
    if not known:
        return unresolved(r, item, "Shareholdings were found but no holder's country was: cannot rule out a land-border holding.")
    lvl = group_level(known, r)
    note = f"Land-border holdings add up to {border_total:g}% (limit {r.threshold:g}%)."
    if unknown_total > r.threshold:
        lvl = lower(lvl, L_SINGLE, r)
        note += f" {unknown_total:g}% is held by holders whose country is unknown, so the level is capped."
    return result(r, item, lvl, value=f"{border_total:g}% land-border", srcs=allsrc, note=note, values=rows)


def ev_layers(ctx: Ctx, item: dict) -> dict:
    """Test 3. Only UPSTREAM rows (the entity owns or controls the bidder: ultimate parent, GLEIF ultimate parent, layer.* / pn3.* with direction=upstream) score
    and can raise the hard flag. DOWNSTREAM rows (the bidder's own subsidiaries / JVs) and rows with no direction give a review note only, never a zero.
    With no upstream land-border layer and Indian top holders (test 8), the test passes."""
    r = ctx.rules
    up: list[tuple[str, Evidence]] = []
    down: list[tuple[str, Evidence]] = []
    for e in ctx.pick(item):
        if not raw_usable(e):
            continue
        country = "none" if is_none_statement(r, e.observed_value) else ctx.border.canon(e.observed_value)
        f = e.field_name
        d = (e.direction or "").strip().lower()
        if f in ("ultimate_parent.country", "gleif.ultimate_parent.country") or (f.startswith(("layer.country:", "pn3.country")) and d == "upstream"):
            up.append((country, e))
        else:
            down.append((country if d == "downstream" else f"{country}|nodir", e))
    up_hit = [(c, e) for c, e in up if c in r.border]
    # B1: the ownership graph's rule for test 3 - land-border entities up the chain trigger when they control, when a share is unknown, or when the % known adds to more than the limit
    from .ownership_calculator import evidence_graph
    g = evidence_graph(ctx.findings, ctx.border.canon, lambda v: is_none_statement(r, v), set(r.border), r.threshold)
    ctx.aux["graph"] = g
    graph_note = ""
    if up_hit and g["upstream_border"]["entities"] and not g["upstream_border"]["triggered"]:
        graph_note = (f" Land-border holder(s) up the chain ({', '.join(g['upstream_border']['entities'])}) hold {g['upstream_border']['combined_pct']:g}% combined, "
                  f"not more than {r.threshold:g}%, and no control was reported: not triggered.")
        up_hit = []
    side = [(c.split("|")[0], e, c.endswith("|nodir")) for c, e in down if c.split("|")[0] in r.border]
    review = graph_note.strip() or None
    if side:
        names = ", ".join(sorted({c.title() for c, _e, _n in side}))
        review = ((review + " " if review else "") + f"Bidder holds majority stakes in JVs with {names} partners; not control over the bidder. If the GeM seller is one of these JVs, rerun the checks on it.")
        if any(n for _c, _e, n in side):
            review += " Some findings did not say whether the entity is upstream or downstream, so they were not scored."
    if up_hit:
        srcs = [make_src(r, e) for _c, e in up_hit]
        names = ", ".join(sorted({c for c, _ in up_hit}))
        msg = f"{item['test']}: an entity that owns or controls the bidder is in a land-border country ({names}): " + "; ".join(s.value[:80] for s in srcs[:2])
        return result(r, item, L_TRIG, value=names, srcs=srcs, hard=msg, review=review, note=msg)
    rows = [(c, e) for c, e in up if c not in r.border]
    if rows:
        groups: dict[str, list[Src]] = {}
        for c, e in rows:
            groups.setdefault(c, []).append(make_src(r, e))
        lvl, conflict = combine_levels(list(groups.values()), r)
        shown = ", ".join(sorted(groups))
        return result(r, item, lvl, value=shown, srcs=[s for g in groups.values() for s in g], review=review,
                      values=[{"value": k, "domains": sorted({s.domain for s in v})} for k, v in groups.items()],
                      note=("Sources disagree; lower level used. " if conflict else "") + f"No upstream land-border layer found ({shown}).")
    t8, aux = ctx.results.get(8), ctx.aux.get(8)
    indian = aux and (aux["promoters"] == "india" if aux.get("promoters") else bool(aux["rows"]) and aux["rows"][0]["country"] == "india")
    if t8 and indian and t8["level"] not in (L_UNRES, L_TRIG):
        return result(r, item, t8["level"], value="no upstream land-border layer", srcs=aux["srcs"], review=review,
                      note="No upstream land-border layer found; the promoters / largest holders are Indian (test 8).")
    return result(r, item, L_UNRES, review=review, note="No upstream layer information found, and test 8 does not show Indian top holders.")


def _nat_rows(ctx: Ctx, evs: list[Evidence]) -> list[tuple[str, str, Evidence]]:
    return [(e.field_name.split(":", 1)[1] if ":" in e.field_name else e.field_name, ctx.border.canon(e.observed_value), e) for e in evs if raw_usable(e)]


def ev_control(ctx: Ctx, item: dict) -> dict:
    """Test 9: a land-border person appoints the board majority or controls management (control.appointer_country), or land-border nationals are the
    majority of the directors whose nationality is known."""
    r = ctx.rules
    evs = ctx.pick(item)
    appoint = [(c, e) for c, e in _country_rows(ctx, [e for e in evs if e.field_name == "control.appointer_country"])]
    nat = [e for e in evs if e.field_name.startswith("director.nationality:")]
    # the board comes from the company's own page or an exchange filing: a registry aggregator page, or a nationality read from a name / university, is not used
    keep = [e for e in nat if not (e.source_url and any(_host(e.source_url) == d or _host(e.source_url).endswith("." + d) for d in r.aggregators))
            and not any(w in f"{e.evidence_excerpt or ''} {e.reason or ''}".lower() for w in r.inference_words)]
    dropped = len(nat) - len(keep)
    dirs = _nat_rows(ctx, keep)
    app_hit = [(c, e) for c, e in appoint if c in r.border]
    known = {n: c for n, c, _e in dirs}
    bor = [n for n, c in known.items() if c in r.border]
    if app_hit:
        msg = "A land-border person/entity appoints the board majority or controls management: " + "; ".join(make_src(r, e).value[:80] for _c, e in app_hit[:2])
        return result(r, item, L_TRIG, srcs=[make_src(r, e) for _c, e in app_hit], hard=msg, note=msg)
    if known and len(bor) * 2 > len(known):
        msg = f"Land-border nationals are the board majority ({len(bor)} of {len(known)} directors with a known nationality)."
        return result(r, item, L_TRIG, srcs=[make_src(r, e) for n, c, e in dirs if c in r.border], hard=msg, note=msg)
    srcs = [make_src(r, e) for _c, e in appoint] + [make_src(r, e) for _n, _c, e in dirs]
    if not srcs:
        return unresolved(r, item, "No board nationality or control-rights information found.")
    note = f"{len(bor)} of {len(known)} directors with a known nationality are from land-border countries; nobody land-border was found appointing the board." if known else "Control rights checked; director nationality not found."
    if dropped:
        note += f" {dropped} nationality row(s) ignored: not from the company's own board page or an exchange filing, or inferred."
    indian = [(c, e) for c, e in appoint if c == "india"]
    if indian:  # control.appointer_country decides: say who controls the board, not how many nationalities are known
        who = _chair_line(" ".join(f"{e.evidence_excerpt or ''}" for _c, e in indian))
        head = "Board controlled by Indian promoters" + (f" ({who})" if who else "")
        t8, aux = ctx.results.get(8), ctx.aux.get(8)
        if t8 and aux and aux.get("promoters") == "india" and t8["level"] not in (L_UNRES, L_TRIG):
            # (a) test 8 says the promoters are Indian and (b) a board page or exchange filing names a promoter as Chairman/MD: both are cited
            board = [e for e in ctx.findings if usable(e) and e.source_url and (_chair_line(f"{e.evidence_excerpt or ''} {e.observed_value or ''}"))
                     and make_src(r, e).cls in (GOV, OFFLINE)]
            if board or any(_chair_line(f"{e.evidence_excerpt or ''}") for _c, e in indian):
                bsrc = [make_src(r, e) for e in board] or [make_src(r, e) for _c, e in indian]
                who = who or _chair_line(" ".join(f"{e.evidence_excerpt or ''} {e.observed_value or ''}" for e in board))
                head = "Board controlled by Indian promoters" + (f" ({who})" if who else "")
                return result(r, item, t8["level"], value=head, srcs=aux["srcs"][:3] + bsrc, note=head + ".")
        note = head + "." + (f" {dropped} nationality row(s) ignored (not from the company's own board page or an exchange filing, or inferred)." if dropped else "")
        return result(r, item, group_level(srcs, r), value=head, srcs=srcs, note=note)
    return result(r, item, group_level(srcs, r), value=f"{len(known)} nationalities known", srcs=srcs, note=note)


_ROLE = r"(Executive Chairman|Non-Executive Chairman|Chairman and Managing Director|Chairman|Managing Director)"
_NAME = r"((?:[A-Z][\w.'-]*\s+){0,3}[A-Z][\w.'-]*)"


def _chair_line(text: str) -> str | None:
    """"Executive Chairman: <name>" read from the cited excerpts ("Mr. Sunil Vachani (KMP) Executive Chairman", "Executive Chairman Sunil Vachani")."""
    m = re.search(r"(?:Mr\.?|Ms\.?|Mrs\.?|Dr\.?|Shri|Smt\.?)\s+" + _NAME + r"\s*(?:\([^)]{0,20}\))?[\s,:-]*" + _ROLE, text)
    if m:
        return f"{m.group(2)}: {m.group(1).strip()}"
    m = re.search(_NAME + r"\s+(?:is|was|as)\s+(?:listed\s+as\s+|the\s+)?" + _ROLE, text)  # "Sunil Vachani is listed as Chairman"
    if m:
        return f"{m.group(2)}: {m.group(1).strip()}"
    m = re.search(_ROLE + r"[\s,:-]+(?:Mr\.?|Ms\.?|Mrs\.?|Dr\.?|Shri|Smt\.?)?\s*" + _NAME, text)
    return f"{m.group(1)}: {m.group(2).strip()}" if m else None


def _nature(rules: Rules, v: str) -> str | None:
    t = str(v).lower()
    if re.search(r"manufactur|factory|plant|assembl|fabricat|produc", t):
        return "manufacturer"
    if re.search(r"trader|trading|distribut|dealer|wholesal|reseller|retail|import|supplier|authori[sz]ed", t):
        return "trader"
    return None


def ev_agent(ctx: Ctx, item: dict) -> dict:
    """Test 4 (para 14): a trader that supplies finished goods made by a land-border entity is triggered; a manufacturer is fine (components may come from China)."""
    r = ctx.rules
    evs = [e for e in ctx.pick(item) if raw_usable(e)]
    nature = [(_nature(r, e.observed_value), e) for e in evs if e.field_name == "business.nature"]
    origin = [(ctx.border.canon(e.observed_value), e) for e in evs if e.field_name in ("goods.origin_country", "import.finished_goods_country")]
    kinds = {k for k, _e in nature if k}
    nic = ctx.decoded.get("nic_code")
    div = int(nic[:2]) if nic and nic[:2].isdigit() else None
    hint = None
    if not kinds and div is not None and div in r.manufacturing_div:
        hint = "manufacturer"  # NIC code in the CIN says manufacturing: a hint only, half evidence
    border_origin = [(c, e) for c, e in origin if c in r.border]
    is_mfr = "manufacturer" in kinds or (hint == "manufacturer" and not kinds)
    if border_origin and not (kinds == {"manufacturer"}):
        msg = "Finished goods supplied are made in a land-border country by a seller that is not (only) a manufacturer: " + "; ".join(make_src(r, e).value[:80] for _c, e in border_origin[:2])
        return result(r, item, L_TRIG, srcs=[make_src(r, e) for _c, e in border_origin], hard=msg, note=msg)
    srcs = [make_src(r, e) for _k, e in nature if _k] + [make_src(r, e) for _c, e in origin]
    if not srcs and hint:
        return result(r, item, L_SINGLE, value="manufacturer (NIC hint)", note=f"Only the NIC code {nic} in the CIN points to manufacturing; no page confirms it (half evidence).")
    if not srcs:
        return unresolved(r, item, "Could not tell whether the seller manufactures or trades, or where finished goods come from.")
    note = "Seller manufactures (components imported from China are allowed)." if is_mfr else "Finished goods are not from a land-border country."
    if border_origin:
        note += " Some imported finished goods from a land-border country were reported: officer review."
    return result(r, item, group_level(srcs, r), value="manufacturer" if is_mfr else "trader", srcs=srcs, note=note, review="Imported finished goods reported; review." if border_origin else None)


def ev_declaration(ctx: Ctx, item: dict) -> dict:
    """Test 7: the Annexure III declaration needs the document reader (NOT_CONFIGURED until set up). Hard flag when it says 'not land-border' but another land-border test triggered."""
    r = ctx.rules
    evs = [e for e in ctx.pick(item) if raw_usable(e)]
    if not evs:
        return unresolved(r, item, "Declaration not available (needs the document_reader tool or an upload).")
    clean = any(re.search(r"\bnot\b|\bno\b|clean|none", str(e.observed_value), re.I) for e in evs)
    srcs = [make_src(r, e) for e in evs]
    failed = [n for n, res in ctx.results.items() if n != item["no"] and n <= 12 and res["hard_flag"]]
    if clean and failed:
        msg = f"The seller declared 'not from a land-border country' but land-border test(s) {', '.join(map(str, failed))} failed: flag for para 18 (debarment)."
        return result(r, item, L_TRIG, srcs=srcs, hard=msg, note=msg)
    lvl = group_level(srcs, r)
    return result(r, item, lvl if lvl != L_UNRES else L_DECL, value="declaration on file", srcs=srcs, note="Declaration obtained and consistent with findings.")


def ev_entity(ctx: Ctx, item: dict) -> dict:
    d = ctx.decoded
    if not d.get("valid"):
        return unresolved(ctx.rules, item, "Entity type unknown (identifier not valid).")
    kind = "LLP" if d["kind"] == "LLPIN" else f"company ({d['type']})"
    return not_applicable(ctx.rules, item, f"{kind}: the company/LLP threshold (more than {ctx.rules.threshold:g}%) applies in tests 8-9; the 15% rules for partnerships, AOPs and trusts are not applicable.")


def ev_individual(ctx: Ctx, item: dict) -> dict:
    if ctx.decoded.get("valid"):
        return not_applicable(ctx.rules, item, "The bidder is a company/LLP, not a natural person (foreign directors belong to tests 9 and 11).")
    return unresolved(ctx.rules, item, "Bidder type unknown.")


def ev_consortium(ctx: Ctx, item: dict) -> dict:
    evs = ctx.pick(item)
    if not any(raw_usable(e) for e in evs):
        return not_applicable(ctx.rules, item, "Single-entity bid: no consortium member was found (the bidder's own subsidiaries are not members).")
    return ev_country(ctx, item)


def ev_senior(ctx: Ctx, item: dict) -> dict:
    t8 = ctx.results.get(8)
    if t8 and t8["level"] not in (L_UNRES,):
        return not_applicable(ctx.rules, item, "A beneficial owner was identified through the shareholding (tests 8-9).")
    return ev_country(ctx, item, hard_ok=False)


def ev_sbo(ctx: Ctx, item: dict) -> dict:
    return ev_country(ctx, item, hard_ok=False)


# ------------------------------------------------------------------ government records
def ev_cin_decode(ctx: Ctx, item: dict) -> dict:
    r, d = ctx.rules, ctx.decoded
    if not d.get("valid"):
        return unresolved(r, item, "The CIN/LLPIN is malformed.")
    if d["kind"] == "LLPIN":
        return result(r, item, L_DECODED, value=d["input"], note="LLPIN format decoded (limited liability partnership).")
    note = (f"{d['listed_name'].capitalize()}, state {d['state_name']} (GST code {d['gst_state_code']}), incorporated {d['year']}, "
            f"{d['type']} = {d['type_name']}, NIC {d['nic_code']}.")
    if d["type"] in ("FTC", "FLC"):
        note += " Foreign subsidiary: feeds tests 2-3."
    return result(r, item, L_DECODED, value=d["input"], note=note)


def ev_cin_public(ctx: Ctx, item: dict) -> dict:
    r = ctx.rules
    srcs = [make_src(r, e) for e in ctx.pick(item) if usable(e) and fv.norm_id(e.observed_value) == fv.norm_id(ctx.cin)]
    if srcs:
        return result(r, item, group_level(srcs, r), value=ctx.cin, srcs=srcs, note="The CIN appears on the cited public/official pages.")
    if ctx.checked:
        msg = "CIN not found on any official or public source that could be read (possibly fake)."
        return result(r, item, L_TRIG, hard=msg, note=msg)
    return unresolved(r, item, "No source could be read to look the CIN up (pages blocked or tools not run): not treated as 'not found'.")


def _name_tokens(rules: Rules, n: str) -> set[str]:
    return {t for t in fv.norm_company_name(n).split() if t.lower() not in rules.generic and t not in ("PRIVATE", "LIMITED", "AND", "COMPANY", "CORPORATION")}


def shares_distinctive_word(rules: Rules, entered: str, registered: str) -> bool:
    a, b = _name_tokens(rules, entered), _name_tokens(rules, registered)
    if not a or not b:  # only generic words on one side: compare every word
        a, b = set(fv.norm_company_name(entered).split()), set(fv.norm_company_name(registered).split())
    return bool(a & b)


def ev_name(ctx: Ctx, item: dict) -> dict:
    """Test 15. The CIN resolves to a company on the sources; a short or differently formatted entered name is NOT penalised (the registered name and
    the difference go into the notes). A hard flag only when the two names share no distinctive word."""
    r = ctx.rules
    gs = cluster("applicant.name", ctx.pick(item), r, norm_fn=lambda v: fv.norm_company_name(v) or None)
    if not gs:
        return unresolved(r, item, "Registered name not found on any source.")
    best = gs[0]
    reg = best["value"]
    lvl, conflict = combine_levels([g["srcs"] for g in gs], r)
    values = [{"value": g["value"], "domains": sorted({s.domain for s in g["srcs"]})} for g in gs]
    if not shares_distinctive_word(r, ctx.name, reg):
        msg = f"CIN belongs to a different company - possible impersonation (registered name {reg!r}, entered {ctx.name!r})."
        return result(r, item, L_TRIG, value=reg, srcs=best["srcs"], hard=msg, note=msg, values=values)
    note = f"Registered name: {reg}."
    if fv.norm_company_name(reg) != fv.norm_company_name(ctx.name):
        note += f" The entered name {ctx.name!r} is a short or differently formatted form of it (not penalised)."
    if conflict:
        note += " Sources give different registered names; lower level used."
    if conflict := entity_type_conflict(ctx.name, ctx.decoded):
        note += " Entity type differs: " + conflict
    return result(r, item, lvl, value=reg, srcs=[s for g in gs for s in g["srcs"]], note=note, values=values)


def _affirmed(text: str) -> str:
    t = re.sub(r"\([^)]*\)", " ", str(text).lower())
    return re.sub(r"\b(?:no|nil|not|without|never|free of|neither|nor)\b(?! active)[^.;,]*", " ", t)


def ev_status(ctx: Ctx, item: dict) -> dict:
    r = ctx.rules
    evs = [e for e in ctx.pick(item) if raw_usable(e)]
    if not evs:
        return unresolved(r, item, "Company status not found.")
    bad, good = [], []
    for e in evs:
        t = _affirmed(e.observed_value)
        (bad if any(w in t for w in r.status_bad) else good if re.search(r"\bactive\b", t) else []).append(e)
    if bad:
        msg = "Company status is not active: " + "; ".join(f"{make_src(r, e).value[:80]} ({make_src(r, e).domain})" for e in bad[:2])
        return result(r, item, L_TRIG, srcs=[make_src(r, e) for e in bad], hard=msg, note=msg + (" Other sources say active: officer to confirm." if good else ""))
    if not good:
        return unresolved(r, item, "Status text found but it does not say Active or an adverse status.")
    srcs = [make_src(r, e) for e in good]
    return result(r, item, group_level(srcs, r), value="Active", srcs=srcs, note="Active. A third-party 'Active' may be stale; GLEIF/official records outrank it.")


def ev_value(ctx: Ctx, item: dict) -> dict:
    r = ctx.rules
    evs = ctx.pick(item)
    fld = item["fields"][0]
    allnorm = lambda v: fv.normalize(fld, v)  # noqa: E731
    gs = cluster(fld, evs, r, norm_fn=allnorm)
    if not gs:
        return unresolved(r, item, "Not found: " + item.get("unresolved_when", "") + ".")
    lvl, conflict = combine_levels([g["srcs"] for g in gs], r)
    note = "Sources disagree; every value is kept, lower level used. " if conflict else ""
    value = gs[0]["value"]
    if item["no"] == 17:
        iso = fv.norm_date(gs[0]["value"])
        dec = ctx.decoded
        if iso and dec.get("year") and str(dec["year"]) != iso[:4]:
            note += f"The CIN year ({dec['year']}) differs from the incorporation date ({iso}): note, not a failure. "
        if iso and (date.today() - date.fromisoformat(iso)).days < r.new_days:
            note += "Company is less than a year old: extra review. "
        value = iso or value
    return result(r, item, lvl, value=value, srcs=[s for g in gs for s in g["srcs"]], note=note.strip() or "Found and consistent.", values=[{"value": g["value"], "domains": sorted({s.domain for s in g["srcs"]})} for g in gs])


# --- GST / PAN
@dataclass
class GstView:
    gstins: dict[str, list[Src]]  # valid-checksum GSTINs -> sources
    invalid: list[str]
    pans: dict[str, list[Src]]
    status: dict[str, list[tuple[str, Src]]]
    home: str | None


def gst_view(ctx: Ctx) -> GstView:
    r = ctx.rules
    gstins: dict[str, list[Src]] = {}
    invalid: list[str] = []
    pans: dict[str, list[Src]] = {}
    status: dict[str, list[tuple[str, Src]]] = {}
    gst_fields = ("gst.registrations", "gst.status", "applicant.gstin")
    per_dom: dict[str, set[str]] = {}
    for e in ctx.findings:
        if e.field_name in gst_fields and raw_usable(e):
            per_dom.setdefault(make_src(r, e).domain, set()).update(GSTIN_RE.findall(str(e.observed_value).upper()))
    for e in ctx.findings:
        if not raw_usable(e):
            continue
        s = make_src(r, e)
        if e.field_name in gst_fields:
            for g in GSTIN_RE.findall(str(e.observed_value).upper()):
                if id_checks.gstin_checksum(g):
                    gstins.setdefault(g, []).append(s)
                    pans.setdefault(id_checks.pan_from_gstin(g), []).append(s)
                elif g not in invalid:
                    invalid.append(g)
        if e.field_name in ("applicant.pan", "pan.format") and e.field_name == "applicant.pan":
            for p in PAN_RE.findall(str(e.observed_value).upper()):
                pans.setdefault(p, []).append(s)
        if e.field_name == "gst.status":
            for seg in (p.strip() for p in re.split(r"[;\n]", str(e.observed_value)) if p.strip()):
                st = re.search(r"\b(active|cancell?ed|suspended|inactive)\b", seg, re.I)
                if not st:
                    continue
                gs = GSTIN_RE.findall(seg.upper()) or (list(per_dom.get(s.domain, ())) if len(per_dom.get(s.domain, ())) == 1 else [])
                for g in gs:
                    status.setdefault(g, []).append((st.group(1).lower().replace("canceled", "cancelled"), s))
    code = ctx.decoded.get("gst_state_code")
    home_c = [g for g in gstins if code and g.startswith(code)]
    home = max(home_c, key=lambda g: len({s.domain for s in gstins[g]})) if home_c else None
    return GstView(gstins, invalid, pans, status, home)


def _best_gstin(v: GstView, r: Rules) -> str | None:
    if v.home:
        return v.home
    return max(v.gstins, key=lambda g: len({s.domain for s in v.gstins[g]}), default=None)


def ev_gst_reg(ctx: Ctx, item: dict) -> dict:
    r, v = ctx.rules, gst_view(ctx)
    if not v.gstins:
        return unresolved(r, item, "No GSTIN found" + (f" (ignored for a bad check character: {', '.join(v.invalid)})" if v.invalid else "") + ". Needs the gst_lookup tool or a readable mirror.")
    best = _best_gstin(v, r)
    note = f"{len(v.gstins)} GSTIN(s): " + ", ".join(sorted(v.gstins)) + (f". Home-state GSTIN: {v.home}." if v.home else " None is for the state in the CIN.")
    if v.invalid:
        note += f" Ignored (check character invalid): {', '.join(v.invalid)}."
    return result(r, item, group_level(v.gstins[best], r), value="; ".join(sorted(v.gstins)), srcs=[s for g in v.gstins.values() for s in g], note=note)


def ev_gst_status(ctx: Ctx, item: dict) -> dict:
    r, v = ctx.rules, gst_view(ctx)
    if not v.status:
        return unresolved(r, item, "GST status not visible on any source (the GST portal needs a CAPTCHA and is never scraped; needs the gst_lookup tool).")
    latest = {g: [(st, s) for st, s in rows] for g, rows in v.status.items()}
    def bad(g): return any(st in ("cancelled", "suspended") for st, _s in latest[g])  # noqa: E704
    def act(g): return [s for st, s in latest[g] if st == "active"]  # noqa: E704
    if all(bad(g) and not act(g) for g in latest):
        msg = "All GSTINs found are cancelled or suspended: " + ", ".join(sorted(latest))
        return result(r, item, L_TRIG, srcs=[s for rows in latest.values() for _st, s in rows], hard=msg, note=msg)
    target = v.home if v.home in latest else next((g for g in latest if act(g)), None)
    if target is None or not act(target):
        return unresolved(r, item, "No GSTIN is shown as Active for the supplying state.")
    note = f"{target} is Active." + (" A cancelled GSTIN in another state is noted, not a failure." if any(bad(g) for g in latest if g != target) else "")
    return result(r, item, group_level(act(target), r), value=f"{target} Active", srcs=act(target), note=note)


def ev_pan(ctx: Ctx, item: dict) -> dict:
    r, v = ctx.rules, gst_view(ctx)
    if not v.pans:
        return unresolved(r, item, "No GSTIN or PAN available.")
    if len(v.pans) > 1:
        msg = "PANs differ across the GSTINs claimed for this company: " + ", ".join(sorted(v.pans))
        return result(r, item, L_TRIG, srcs=[s for g in v.pans.values() for s in g], hard=msg, note=msg, values=[{"value": p, "domains": sorted({s.domain for s in x})} for p, x in v.pans.items()])
    pan, srcs = next(iter(v.pans.items()))
    t = id_checks.pan_type_letter(pan)
    d = ctx.decoded
    expect = "F" if d.get("kind") == "LLPIN" else "C"
    note = f"PAN {pan}: type letter {t}."
    if t != expect:
        note += f" Expected {expect} for this entity type; old GST records may show a different legal form (noted)."
    return result(r, item, group_level(srcs, r), value=pan, srcs=srcs, note=note)


def ev_directors(ctx: Ctx, item: dict) -> dict:
    r = ctx.rules
    dins: dict[str, list[Src]] = {}
    names: dict[str, str] = {}
    for e in ctx.findings:
        if e.field_name.startswith("director.din:") and usable(e):
            d = fv.norm_din(e.observed_value)
            if d:
                dins.setdefault(d, []).append(make_src(r, e))
                names.setdefault(d, e.field_name.split(":", 1)[1])
    if dins:
        lv = L_GOV
        for srcs in dins.values():
            lv = lower(lv, group_level(srcs, r), r)
        value = "; ".join(f"{names[d]} (DIN {d})" for d in sorted(dins))
        weak = [names[d] for d, s in dins.items() if group_level(s, r) in (L_SINGLE, L_UNRES)]
        return result(r, item, lv, value=value, srcs=[s for x in dins.values() for s in x],
                      note=f"{len(dins)} director(s) with DIN." + (f" On one source only: {', '.join(weak)}." if weak else " Every DIN is backed by two sources or an official record."))
    gs = cluster("company.directors", [e for e in ctx.findings if e.field_name == "company.directors"], r, norm_fn=lambda v: fv.normalize("company.directors", v))
    if not gs:
        return unresolved(r, item, "No director list found. Needs the company_data_api tool or two company-data pages.")
    lvl, _c = combine_levels([g["srcs"] for g in gs], r)
    return result(r, item, lvl, value=gs[0]["value"][:200], srcs=[s for g in gs for s in g["srcs"]], note="Director names found, without DINs.")


# ------------------------------------------------------------------ business, digital, social
_GSTIN_RE = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b")


def third_party(rules: Rules, url: str | None) -> bool:
    """True for a registry, aggregator or marketplace page (listed in source_classes.json); the company's own site is not on those lists."""
    host = _host(url)
    return bool(host) and any(host == d or host.endswith("." + d) for d in [*rules.gov_domains, *rules.public_domains])


def first_party(rules: Rules, srcs: list[Src]) -> Src | None:
    """The page IS the evidence for tests 23-25 (the website itself, its contact page, the store page): one such source is full evidence."""
    return next((s for s in srcs if s.url and not third_party(rules, s.url)), None)


_DOMAIN_RE = re.compile(r"(?:https?://)?(?:www\.)?([a-z0-9-]+(?:\.[a-z0-9-]+)+)", re.I)


def ev_website(ctx: Ctx, item: dict) -> dict:
    """Test 23. The company's own site (a page that is not a registry or aggregator) that names the company is itself the evidence: one is enough.
    A registry page that merely repeats the company name is not a website claim; only a value that is a web address counts from such a page."""
    r = ctx.rules
    web = [e for e in ctx.pick(item) if e.field_name == "website.official" and usable(e)]
    own = [make_src(r, e) for e in web if e.source_url and not third_party(r, e.source_url)]
    reg = next((e for e in ctx.pick(item) if e.field_name == "website.domain_registered" and usable(e)), None)
    tail = f" Domain registered {reg.observed_value} (RDAP)." if reg else ""
    if own:
        doms = sorted({s.domain for s in own})
        if len(doms) == 1:
            return result(r, item, L_AGREE, value=doms[0], srcs=own[:1], note="Official website found: " + doms[0] + "." + tail)
        return result(r, item, L_SINGLE, value=doms[0], srcs=own, values=[{"value": d, "domains": [d]} for d in doms],
                      note="Different own websites were named; lower level used." + tail)
    named = [e for e in web if _DOMAIN_RE.fullmatch(str(e.observed_value).strip())]
    gs = cluster("website.official", named, r)
    if not gs:
        return unresolved(r, item, "No official website found.")
    lvl, conflict = combine_levels([g["srcs"] for g in gs], r)
    note = ("Different websites were named; lower level used. " if conflict else "") + tail.strip()
    return result(r, item, lvl, value=gs[0]["value"], srcs=[s for g in gs for s in g["srcs"]], note=note.strip() or "Official website found.")


def ev_presence(ctx: Ctx, item: dict, *, na_if_b2b: bool = False, store: bool = False) -> dict:
    """Tests 24-25. Contact details on the company's own site, or a matching store page on a marketplace, are first-party evidence: one source is full.
    Contact details seen only on a third-party page need two independent domains."""
    r = ctx.rules
    evs = [e for e in ctx.pick(item) if usable(e)]
    note_extra = ""
    if store:  # a marketplace page that prints a GSTIN of ANOTHER PAN is another company with a similar name: it is not this company's store
        pans = {k[2:12] for k in gst_view(ctx).gstins} | {fv.norm_id(e.observed_value) for e in ctx.findings if e.field_name == "applicant.pan" and usable(e)}
        keep = []
        for e in evs:
            seen = {m[2:12] for m in _GSTIN_RE.findall(f"{e.observed_value} {e.evidence_excerpt or ''}".upper())}
            if pans and seen and not (seen & pans):
                note_extra = f" {e.source_url and fv.domain(e.source_url)} shows a GSTIN of another PAN: not this company, ignored."
                continue
            keep.append(e)
        evs = keep
    srcs = [make_src(r, e) for e in evs]
    if not srcs:
        if na_if_b2b:
            text = " ".join(str(e.observed_value) for e in ctx.findings if e.field_name in ("company.business_activity", "business.nature") and raw_usable(e)).lower()
            if text and any(k in text for k in r.b2b):
                return not_applicable(r, item, "No listing, and the business is B2B contract manufacturing: marketplace presence is not expected.")
        return unresolved(r, item, "Not found: " + item.get("unresolved_when", "") + ".")
    lvl = L_AGREE if store or first_party(r, srcs) else group_level(srcs, r)
    return result(r, item, lvl, value="; ".join(dict.fromkeys(s.value[:80] for s in srcs))[:240], srcs=srcs, note=f"Found on {', '.join(sorted({s.domain for s in srcs}))}." + note_extra)


def ev_marketplace(ctx: Ctx, item: dict) -> dict:
    return ev_presence(ctx, item, na_if_b2b=True, store=True)


def ev_social(ctx: Ctx, item: dict) -> dict:
    r = ctx.rules
    srcs = [make_src(r, e) for e in ctx.pick(item) if usable(e)]
    if not srcs:
        return unresolved(r, item, "None found: " + item.get("unresolved_when", "") + ".")
    return result(r, item, group_level(srcs, r, social=True), value=srcs[0].value[:200], srcs=srcs, note="One source is enough for social and news tests.")


def ev_news(ctx: Ctx, item: dict) -> dict:
    r = ctx.rules
    evs = ctx.pick(item)
    adverse = [e for e in evs if e.field_name == "news.adverse" and usable(e)]
    other = [e for e in evs if e.field_name != "news.adverse" and usable(e)]
    srcs = [make_src(r, e) for e in other + adverse]
    if not srcs:
        return unresolved(r, item, "No news found (searches ran; nothing relevant, or the sources were unreadable).")
    note = "Relevant news found." if other else "Only adverse news was found."
    if adverse:
        note += " Adverse news (unresolved, officer review): " + "; ".join(make_src(r, e).value[:100] for e in adverse[:3]) + ". Not a hard flag; the verdict becomes Hold."
    return result(r, item, group_level(srcs, r, social=True), value=srcs[0].value[:200], srcs=srcs, note=note, adverse=bool(adverse),
                  review="Adverse news found" if adverse else None)


EVALUATORS = {"country": ev_country, "agent": ev_agent, "individual": ev_individual, "consortium": ev_consortium, "declaration": ev_declaration,
              "ownership_pct": ev_ownership, "layers": ev_layers, "control": ev_control, "entity_threshold": ev_entity, "senior_official": ev_senior, "sbo": ev_sbo,
              "cin_decode": ev_cin_decode, "cin_public": ev_cin_public, "registered_name": ev_name, "status": ev_status, "value": ev_value,
              "gst_registrations": ev_gst_reg, "gst_status": ev_gst_status, "pan": ev_pan, "directors": ev_directors, "website": ev_website,
              "presence": ev_presence, "marketplace": ev_marketplace, "social": ev_social, "news": ev_news}
DEFERRED = ("layers", "senior_official", "declaration", "control")  # need other tests' results


def evaluate_tests(rules: Rules, findings: list[Evidence], cin: str, name: str) -> dict[int, dict]:
    ctx = Ctx(rules=rules, cin=cin.strip().upper(), name=name, decoded=decode_cin(cin), findings=list(findings), border=Border(rules),
              checked=any((e.field_name == "gleif.lookup" and e.access_status.value in USABLE) or (e.field_name == "applicant.cin" and e.access_status.value == "NOT_FOUND")
                          for e in findings))
    order = sorted(rules.items.values(), key=lambda i: (i["kind"] in DEFERRED, i["no"]))
    for it in order:
        res = EVALUATORS[it["kind"]](ctx, it)
        if res["hard_flag"] and not it.get("can_hard_flag"):  # "Never a hard flag" tests: keep the zero score, raise a review note instead
            res["review_note"], res["hard_flag"], res["hard_flag_reason"] = res["hard_flag_reason"], False, None
        ctx.results[it["no"]] = res
    return dict(sorted(ctx.results.items()))


# ------------------------------------------------------------------ verdict
def dpiit_valid(rules: Rules, findings: list[Evidence]) -> bool:
    """A valid DPIIT Competent Authority registration is on record (government source or a seller upload read by the document reader).
    A Press Note 3 approval does NOT count."""
    for e in findings:
        if e.field_name == "dpiit.registration" and raw_usable(e):
            t = str(e.observed_value).lower()
            s = make_src(rules, e)
            if "competent authority" in t and not re.search(r"expired|invalid|revoked|not valid", t) and (s.cls == GOV or e.access_status.value == "MANUAL_EVIDENCE"):
                return True
    return False


def decide(rules: Rules, total: float, hard_flags: list[dict], adverse_news: bool, dpiit: bool = False) -> dict:
    """Recommendation only. Rejected: a hard flag (unless a valid DPIIT registration is on record) or total < 50. Hold: 50 <= total <= 90, or
    unresolved adverse news. Selected: no hard flag and total > 90."""
    v = rules.verdict
    reasons: list[str] = []
    waived = bool(hard_flags and dpiit and v.get("dpiit_waives_hard_flags"))
    if hard_flags and not waived:
        verdict = "Rejected"
        reasons.append(f"{len(hard_flags)} hard flag(s): " + "; ".join(f"test {f['test_no']}" for f in hard_flags))
    elif total < v["reject_below"]:
        verdict = "Rejected"
        reasons.append(f"Total {total:g} is below {v['reject_below']}.")
    elif waived:
        verdict = "Hold"
        reasons.append("Hard flag(s) raised but a valid DPIIT Competent Authority registration is on record: officer review (never Selected).")
    elif total <= v["hold_max"]:
        verdict = "Hold"
        reasons.append(f"Total {total:g} is between {v['reject_below']} and {v['hold_max']}.")
    else:
        verdict = "Selected"
        reasons.append(f"No hard flag and total {total:g} is above {v['hold_max']}.")
    if adverse_news and verdict == "Selected" and v.get("hold_on_adverse_news"):
        verdict = "Hold"
    if adverse_news:
        reasons.append("Unresolved adverse news (test 28): manual review.")
    return {"recommendation": verdict, "total": round(total, 2), "reasons": reasons, "hard_flags": [f["test_no"] for f in hard_flags], "dpiit_waiver": waived,
            "adverse_news": adverse_news, "final_decision_status": "PENDING_HUMAN_REVIEW"}


def evaluate(cfg_dir, findings: list[Evidence], cin: str, name: str) -> dict:
    """Run all 28 tests. -> {tests: [28 results], sections, flags, total, max, verdict}."""
    rules = load_rules(cfg_dir)
    res = evaluate_tests(rules, findings, cin, name)
    flags = [{"item": r["id"], "test_no": r["no"], "severity": "hard", "message": r["hard_flag_reason"]} for r in res.values() if r["hard_flag"]]
    flags += [{"item": r["id"], "test_no": r["no"], "severity": "review", "message": r["review_note"]} for r in res.values() if r["review_note"] and not r["hard_flag"]]
    total = round(sum(r["score"] for r in res.values()), 2)
    adverse = any(r["adverse_news"] for r in res.values())
    verdict = decide(rules, total, [f for f in flags if f["severity"] == "hard"], adverse, dpiit_valid(rules, findings))
    return {"tests": list(res.values()), "flags": flags, "total": total, "max": sum(i["marks"] for i in rules.items.values()), "verdict": verdict, "rules": rules}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
