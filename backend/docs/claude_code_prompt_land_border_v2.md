# Land border v2: accurate and cost-effective

Goal: the land-border tests (1–12) should give the same results a careful manual check gives, at about **$1 per company**.
The method is **code first, model second**:
- free fixed sources are read in Python;
- Claude searches only for facts that are still missing;
- one ownership graph decides tests 2, 3, 8, 9 and 11 using fixed rules.

The other sections (government records, digital, social) keep their logic. They only connect to the shared pieces in Part A.

Hard rules: generic logic, nothing specific to one company. No mca.gov.in. Don't change the Excel export. Don't run live tests. Don't commit.

---

## Part A: Shared pieces (used by every section)

### A1. Classify the company before any search (`app/services/company_type.py`, Python only)
Decide `company_type` from the CIN decode plus GLEIF:
- `listed`: the CIN starts with `L`.
- `foreign_subsidiary`: GLEIF names a direct or ultimate parent outside India, OR the CIN has FTC or FLC.
- `unlisted_indian`: the CIN starts with `U` and there's no foreign parent.
- `llp`: the identifier is an LLPIN.

Store it in the run and show it in the UI header, for example "Listed company" or "Foreign subsidiary".

### A2. `config/public_sources.json`: the source plan
For each `company_type` and each fact, give an ordered list of sources. Each source has: `id`, `kind` (`python` | `search` | `fetch`), `class` (`GOVERNMENT` | `PUBLIC`), `query` or `url` template, and `stop_when` (the fact is decided).

Starting content:
```json
{
  "listed": {
    "shareholding": ["equitymaster_shp(py)", "screener(py)", "nse_shp(py, optional)"],
    "parent": ["gleif(py)", "derive_from_promoters(py)", "annual_report_search"],
    "control": ["company_board_page", "exchange_filing_search"],
    "nature": ["brsr_search", "company_site_fetch"]
  },
  "foreign_subsidiary": {
    "parent": ["gleif(py)", "rating_rationale_search", "parent_annual_report_search", "sec_edgar(py, US parents)", "companies_house(py, UK parents, needs key)"],
    "shareholding": ["rating_rationale_search", "company_site_annual_return", "tofler_zauba(secondary)"],
    "upstream": ["parent_major_shareholders_search (listed foreign parent only)"],
    "control": ["company_board_page", "rating_rationale_search"],
    "nature": ["company_site_fetch", "rating_rationale_search"]
  },
  "unlisted_indian": {
    "shareholding": ["rating_rationale_search", "company_site_annual_return", "tofler_zauba(secondary)"],
    "parent": ["gleif(py)", "rating_rationale_search", "holding_company_search"],
    "control": ["company_board_page", "rating_rationale_search"],
    "nature": ["company_site_fetch", "rating_rationale_search"]
  },
  "llp": { "...": "same as unlisted_indian; partners in place of shareholders" }
}
```
The runner walks the plan in order and **stops a fact as soon as it is decided**. A decision needs one GOVERNMENT source, or two PUBLIC sources that agree. Claude doesn't pick sites; the plan does.

### A3. Search only for missing facts
Agents get a **list of missing facts**, not a list of tests. They also get the query templates for those facts only (see B4).
Before an agent runs, the runner removes any fact that Python sources or other agents have already decided.

### A4. One shared evidence pool
Every finding goes into one pool keyed by fact (for example `parent.country` or `holder.pct:promoters`), not by test. Tests read facts from the pool. One fact found once serves every test that needs it. For example, the annual report's directors list also feeds test 22.

### A5. Cache (`app/services/result_store.py`)
Cache by CIN:
- shareholding and rating rationale: 90 days
- GLEIF: 30 days
- registry and website facts: 30 days
- news: 7 days

A re-run inside these windows reuses the evidence and makes no paid calls for those facts. Add a "Refresh" flag on the run API to skip the cache.

### A6. Track failing sources
Record each source's failures per run (403, login wall, timeout, empty) in `data/source_health.json` as rolling counts. A source that fails 5 times in a row is skipped for 24 hours and the next source in the plan is used. Log it as `source.skipped`.

---

## Part B: Land border

### B1. Ownership graph decides the tests (extend `ownership_graph.json` / `ownership_calculator.py`; no new module)
- Nodes: the bidder, each holder or parent, each person. Edges: `owns` (%), `controls` (board or appointer), with `direction` (upstream or downstream relative to the bidder), `country`, and `sources`.
- Build it from the evidence pool. Then decide the tests from it with fixed rules:
  - **Test 2:** the immediate holding company (an upstream edge over 50%) and its country. Or "none" when the code rule holds: listed company, foreign promoters 0 (or every named promoter Indian), GLEIF exception, and no holding company named.
  - **Test 3:** walk upstream to the top of the chain. Land-border countries combined at any level over 25%, or control → triggered. Downstream edges (the bidder's own subsidiaries and JVs) → review_note only.
  - **Test 8:** the worst-case rule. Land-border % + foreign_unknown % must be 25 or less. Counts category rows and named holders once each.
  - **Test 9:** the appointer rule. The largest holder group is Indian and its member is Chairman or MD → India. Otherwise use stated nationalities only.
  - **Test 11:** Not applicable when tests 8 and 9 found a beneficial owner.
- Remove any separate per-test reasoning in `oem_scoring.py` that the graph replaces. Keep `result()` and the levels.

### B2. Python sources at $0 (no model)
- `equitymaster_shp.py` (as specified before): Indian and foreign promoter split, plus the categories.
- `screener` (exists): the category check.
- `nse_shp` (exists): optional, often 403.
- `sec_edgar.py`: only when the parent country is the USA. Use EDGAR full-text search for the Indian company's name in Exhibit 21 and record `parent.confirmed`. Send the User-Agent SEC requires (`<app name> <contact email>` from env). GOVERNMENT class.
- `companies_house.py`: only when the parent country is the UK and `COMPANIES_HOUSE_API_KEY` is set. Read the parent's persons with significant control and add them as upstream edges. GOVERNMENT class.

All of these: timeout 15s, 1 retry, never raise, and report failures to A6.

### B3. Rating rationales (`rating_rationale_search`, the main source for unlisted companies)
- The search runs only if the parent or shareholding fact is still missing. Use one query first:
  `"{name}" rating rationale (site:icra.in OR site:careratings.com OR site:crisilratings.com OR site:acuite.in OR site:indiaratings.co.in)`
  If nothing comes back, try two single-site queries.
- Fetch the **newest** rationale (prefer the last 24 months; older ones get a note). Read only the ownership-related sections: "Company profile", "Analytical approach", "Key rating drivers – parent support", and the shareholding table.
- **Extraction uses Haiku** (`claude_aux_model`). The code fetches the PDF and Haiku reads those sections. It returns `parent.name`, `parent.country`, `holder.pct:<name>` plus country, and `promoters`, each with the quoted sentence.
- PUBLIC class. Two agencies agreeing, or one agency plus GLEIF, = full marks.

### B4. Query templates (`config/query_templates.json`), used only for missing facts
- `parent`:
  - `"{name}" "wholly owned subsidiary"`
  - `"{name}" "holding company"`
  - `"{name}" "ultimate holding company"`
- `shareholding_unlisted`:
  - `site:{company_domain} "annual return"`
  - `"{name}" "shareholding pattern"`
  - `"{name}" "major shareholders"`
- `parent_upward` (when the parent is known):
  - `"{parent}" annual report subsidiaries`
  - `"{parent}" "major shareholders"`. Run this only for a **listed foreign parent**, and use it to check whether any land-border holder has more than 25%.
- `land_border_links`:
  - `"{name}" stake acquisition`
  - `"{name}" foreign joint venture`
  - Every result needs a `direction`.
- `dpiit`: `"{name}" DPIIT registration procurement`. Run this **only when** a land-border upstream edge exists (the exemption check).
- Don't use: transfer-of-technology queries, DPIIT FDI statistics, or `"{cin}" shareholding`.

### B5. Recursive parent search: at most 3 levels
- After the immediate parent is found, repeat the parent search on the parent. Stop when you reach:
  - a natural person, a government or a state-owned company;
  - a **listed** parent in a non-land-border country whose major-shareholder table has been checked (no land-border holder over 25%);
  - level 3 (then mark `upstream_incomplete` and add a review_note; it is not a hard flag);
  - any land-border entity (then trigger, and stop).
- Each level costs at most 2 searches and 1 fetch.

### B6. Nationality only from a document
`director.nationality` and `holder.country` must quote a page that states it: a filing, rating report, annual report or registry. Never infer nationality from a name, university or address. If nationality is unknown, use the appointer rule (B1, test 9) and the worst-case rule (test 8).

---

## Part C: Cost controls

1. **Shorter output.** Every agent prompt: excerpts of 300 characters or less, no explanations, JSON only. Reject (and trim) any excerpt over 400 characters. Output tokens were the largest cost (28,653 in the last Dixon run).
2. **Haiku for extraction.** Any step where the code has already fetched the page and only needs facts read from it (rating PDF, annual-report section, Equitymaster fallback) uses `claude_aux_model` (Haiku 5.5). Sonnet only for agents that search.
3. **Smaller media agent.** Adverse news only, at most 3 searches. Ownership-change news comes from B4 `land_border_links` inside the ownership lane, so drop the duplicate.
4. **Budgets per lane, used only if needed:** ownership up to 5 searches and 4 fetches; control up to 4 searches and 3 fetches. The lane ends as soon as all its facts are decided (A2 `stop_when`).
5. **Prompt caching** on the long, fixed system prompts and the evidence contract (`cache_control` on those blocks).
6. **Accurate usage logging.** `usage.recorded` must add up input tokens including search results and fetched content, plus cache-read and cache-write tokens, per agent. Compute `estimated_cost_usd` from `config` prices:
   - Sonnet 5.5: $2 / M input, $10 / M output
   - Haiku 5.5: $0.10 / M input, $0.50 / M output
   - web search: $0.01 each

   Show the cost per run in the UI footer.
7. Keep `claude_max_usd_per_run = 2.0` as the hard limit.

Target: listed company ≤ $1.0, unlisted ≤ $1.5, and about $0 on a cached re-run.

---

## Part D: Check (one only)

- Don't write new unit tests and don't run the full suite.
- Re-score the saved Dixon run `ed58a9ad-1cf4-480e-a7dd-b2f1cf512efe` with a saved Equitymaster HTML fixture (no live calls).
- Expected: land border 46/50.
  - Tests 1, 2, 3, 4, 8 and 9 full.
  - Tests 5, 6, 10 and 11 Not applicable.
  - Tests 7 and 12 Unresolved.
  - No hard flag, and a review_note on test 3 about the downstream China JVs.
- Print that run's `company_type` and the source plan that was used.
