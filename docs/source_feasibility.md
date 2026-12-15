# Source feasibility

"Tested" means an actual call was executed on **2026-12-06** from this prototype. Everything else is stated as not tested.

| Source | Integration status | Access / coverage | Manual step? |
|---|---|---|---|
| GLEIF REST API | **Tested live** (name search; returned LEI records and real record URLs). Parent/child endpoints covered by mocked tests only. | Free, no key. Only entities with an LEI; many Indian companies have none. Parent links are accounting-consolidation, **not** beneficial ownership. No LEI is not evidence of invalidity. | No |
| Tavily | **Tested live** (basic search, 1 credit; also through the four ADK agents). `extract` covered by mocked tests only. | Needs `TAVILY_API_KEY`; budget set by `TAVILY_MONTHLY_CREDIT_BUDGET` (configurable limit, not a provider guarantee). Snippets only unless extracted. | No |
| Exa | **Tested live** (search). `contents` mocked only. | Needs `EXA_API_KEY`; optional. | No |
| Domo AI (DomoGPT) | **Tested live** (text generation; tool calling via the JSON text protocol through ADK worked in a 4-agent run). | Needs `DOMO_DEVELOPER_TOKEN`. Native function calling not verified; the adapter parses `{"tool_call":...}` text. Token usage metadata not exposed by the response shape we use. | No |
| MCA (company master data, filings) | **Not integrated.** | No assumed open API. Master data/filings need CAPTCHA and/or login; filings may be paid. Never bypassed. Replay fixtures simulate it (labelled synthetic). | **Yes** - task with portal URL |
| GST taxpayer search | **Not integrated.** | CAPTCHA required. | **Yes** |
| BIS (certification) | **Not integrated.** | Possible via an authorised dataset placed in `data/government_datasets/` (CSV/JSON/XLSX); none installed, dataset search tested with a mocked file only. | Yes unless dataset supplied |
| IP India | **Not integrated / not assessed.** | - | Yes |
| DPIIT (registration) | **Not integrated.** | Registration list publication unconfirmed (open point in the scorecard document). Officer verifies the certificate. | **Yes** |
| Company websites | Via Tavily/Exa/`fetch_public_page` (fetch tested for SSRF blocking and restricted-host classification with mocks, not on live sites). | Content varies; treated as untrusted data. | No |
| Regulatory filings (annual reports, NSE/BSE) | Only via web search; **no dedicated integration.** | Listed companies only. | Often |
| News | Via Tavily/Exa and GDELT (see below); allegations are not confirmed findings and never an independent rejection reason. | - | No |
| Probe42 (company registry slot) | **Implemented, not tested live** (mocked tests only; sandbox key stored in .env, base URL not yet set, so no real call made; see docs/probe42_integration.md). Base URL, paths and auth header are configurable because they are not confirmed. | Licensed MCA-derived data: directors, DINs, shareholding, charges. Needs `PROBE42_API_KEY` + `PROBE42_BASE_URL`. Returns `NOT_CONFIGURED` until set. | Until configured |
| RDAP (domain registration) | **Implemented, not tested live** (mocked). | Free, no key; rdap.org bootstrap redirects to the domain's registry. Some ccTLD registries may not answer: treated as not found. | No |
| GDELT DOC 2.0 (news) | **Implemented, not tested live** (mocked). | Free, no key; only about the last 3 months, so older coverage comes from one Tavily search. Keyword flags are a screening aid only. | No |
| Company website profile | Uses the existing SSRF-safe fetch; parsing tested with a fixture page, not on live sites. | The site's own statements (copyright name, emails, phones, PIN-code address, social links). | No |
| Marketplaces (Amazon.in, Flipkart, IndiaMART, TradeIndia) | One Tavily search restricted to those domains; **mocked only**. | Search-result signal, not a verified seller identity; marketplaces are not scraped. | No |
| GSTIN / PAN / CIN format | **Offline, tested** (checksum verified against a published valid GSTIN). | Proves format only, never registration or status. | No |
| Social media / LinkedIn | **Not scraped by design.** | Login-restricted; reported as `LOGIN_REQUIRED`. | Yes |

Passport/ID proofs of nationality have no public source; they come from the applicant's documents and the manual review step.

## Free aggregator pages (tier 1 playbook) - fetch test 2026-12-14
One plain HTTP GET per page for Dixon Technologies and Acer India (CIN-based and GSTIN-based URLs from `backend/config/source_playbook.json`). Presence of a value in the page text was checked; no bot checks were bypassed.
- Worked: zaubacorp.com, tofler.in, falconebiz.com (CIN pages); knowyourgst.com, gst.iadv.io, gstverify.co.in (GSTIN pages).
- Partial: economictimes.indiatimes.com (Acer 200; Dixon 404). Unusable: thecompanycheck.com (JS shell). Blocked: gst.jamku.app (challenge page).
- Limits: zaubacorp email is obfuscated and its director table is not in static HTML; tofler lists directors with DINs. Sources disagreed on Acer's registered address (see the playbook). Terms-of-use for automated access to these sites has not been reviewed.

## Source playbook wired into the agents (2026-12-14)
- New MCP tool `fetch_playbook_sources` (`backend/app/mcp_server/tools/playbook_tools.py`) fetches the fixed pages of `backend/config/source_playbook.json` for tier 1 or 2 (tier 3 = the Probe42 pipeline). Only pages actually fetched are returned with a URL; failures are listed with their access status.
- Government and Ownership agents have the tool; tier 1 runs in the parallel prefetch, so no model turn is spent on it. Their prompts ask for one finding per page (2-3 citations per field) and a single tier-2 call on conflict or gap.
- Real run for Dixon: tofler, falconebiz, gst.iadv.io and knowyourgst returned data; zaubacorp answered RATE_LIMITED right after my earlier test (reported as such, not retried); economictimes NOT_FOUND for the listed-company URL. Excerpts from zaubacorp's directors page are noisy; tofler's contain names and DINs.
- Probe42 is now level 3: it runs after the research agents (levels 1-2), only when the interim profile score leaves Probe42-suppliable items unverified (`ExecutionManager._level3_gaps`); the run emits `escalation.decided` with the item list. Free-source citations are kept next to Probe42's.
- Not done: an end-to-end LIVE run with real agents, playbook and Probe42 together has not been made (tests mock the research and Probe42 steps). Nationality is almost never on free pages, so land-border checks will normally reach level 3.

## Level 3 reads the company database (2026-12-14)
- `backend/company_database/<CIN>.json` holds stored Probe42 comprehensive-details responses (9 companies: Dixon, Bhagwati Products, Henkel Adhesives, Samsung India, Acer India, Delta Electronics India, TP-Link India, Thermo Fisher India, HMD Mobile India; data dates 2026-09-01 to 2026-12-13, as received). Level 3 reads these files (`LEVEL3_SOURCE=database`, default), so no Probe42 API call or credit is used. `database_then_api` calls the live API only for CINs not stored; `api` is live only.
- A CIN that is not stored is an evidence gap (NOT_FOUND), never a mismatch. Stored data ages: citations show the snapshot's last-updated date.
- Add companies with `python backend/scripts/import_company_json.py <file>`. The `/api/v1/verification/company` endpoint still uses the live API client.

## 31-check open-source scorecard (2026-12-14)
- `backend/config/profile_scorecard.json` now follows the officer table: land border T1-T8 = 45, government records = 35 (13 checks), business and digital = 10 (6), social media and news = 10 (4); total 100. Each check returns up to 2 cited websites and a note ("Validated from open-source data: A and B agree", "Fetched from open-source data (single source: X)", "Data not available in open source. Deeper analysis needed.").
- Research uses open-source web search and web fetch only (plus offline CIN/GSTIN/PAN format checks). The Government agent covers rows 9-21 and the business/social agents rows 22-31. The Ownership and Land-Border agent runs last, after the others, with their findings; it feeds the T1-T8 rules, which Python scores.
- Probe42 and the stored company database are switched off in this flow (`LEVEL3_SOURCE=off`, the default); the code remains for `database`, `database_then_api` and `api`.
- The CIN is read from the screen's CIN box (it was previously stored as a GSTIN). A 15-character entry is still treated as a GSTIN.
- Unresolved land-border tests earn no points, so companies whose owners' nationality is not on public pages will score low on the 45-point block. Not yet run end to end with real agents and websites.

## Verification table (replaces the four cards)
- The /ui results are now one 31-row table: Government records (35), Business and digital (10), Social media and news (10), then Land border (45, T1-T8) last, followed by the ownership tree and map.
- Citations: at least two websites per row when two have the data, at most five. One site is cited alone and the Verified column and the note say "single site".
- Notes: with `LLM_NOTES=true` (default) one extra model call writes each note from the cited sources; if it fails, or a row has no citation and no value, the deterministic note stays. Not yet tested against the real Domo model; only the parsing and the guards are unit-tested.
- Not yet checked end to end on a live run with the new table.

## Table fixes (bad links, formats, partial credit)
- Cited links are now checked once per run (LIVE only, `CHECK_CITATION_LINKS`): a page whose website does not exist (DNS failure) or that returns 404/410 is dropped from the citations and scores (the user found a news link on a domain that does not resolve). 403/429/timeouts are NOT treated as dead. Not run against real providers yet; one unit test uses a `.invalid` domain.
- Dates in different formats, an address with "India" added, and director/GSTIN lists are compared by meaning: sources that overlap only in part earn proportional points instead of a mismatch.
- Contact, LinkedIn/social, news, marketplaces and products are presence checks: one cited page is enough for Verified.
- With `LLM_JUDGE=true` (default) the notes call also scores how far the cited sites agree on gst_registrations, directors, registered_office, incorporation, filings_capital and business_activity (0..1, clamped, only with 2+ cited sites). This is the one place an LLM influences points; it is marked "AI" in the table. Land-border rules, status flags and all other rows stay deterministic. Untested against the live Domo model.

## Land-border audit (T1-T8) and capital scraping
- Bug: a UI run (entity name + CIN only) passed T2, T5 and T6 on NO information (empty owner list, `docs.source` defaulting to "own", nobody known) and left T1 unresolved because the form has no country. Now: T1 takes India from a valid CIN (proof "verified" only when a reliable page shows the same CIN); T2/T6 are unresolved when no owners/directors are known; T5 passes only when the form or a reliable page (product.manufacturer, goods_source, registered business activity) says the company manufactures. Regression tests in `test_ownership_tree.py`.
- Still assumed, not evidenced: `docs.agreements` defaults to "none" and `consortium` to "na" (the UI never asks), so T4's agreement check and T7 pass on that default.
- Capital: credhive.in, tofler.in and zaubacorp.com were each fetched once (2026-12-14, Dixon) and their static HTML does carry authorised/paid-up capital and last AGM/balance-sheet dates. `filings_capital` is now a tier-1 playbook field, so the prefetch gives the agent those pages instead of search snippets (the "25-09-23" the agent read was "2025-09-23" on credhive).
