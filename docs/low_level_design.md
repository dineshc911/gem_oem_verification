# Low-level design

## Existing prototype (frontend) -> backend mapping
The frontend `src/legacy/engine.js` defines tests T1-T8 and `sampleCases.js` the form shape. The backend keeps that form
shape (`schemas/application.py`) and ports the engine to `services/scoring_engine.py`; output matches the scorecard
document (96 / 60 / 85 overall for the three mock cases). The frontend was not modified.

| Test | OM clause | Check | Weight OEM/Reseller |
|---|---|---|---|
| T1 Incorporation | 12(a) | country is not a border country | 10/10 |
| T2 Subsidiary | 12(b) | border firm effectively owns >50% (working rule, to confirm) | 10/8 |
| T3 Control | 12(c) | >25% (15% partnership) holding; directors 25/50/50 | 15/12 |
| T4 Beneficial owner | 12(d),13 | effective owner >25% from border country; missing nationality = gap | 30/30 |
| T5 Agent | 12(e),14 | buys finished goods from border entity | 8/15 |
| T6 Citizenship | 12(f) | owners/directors, proof required | 12/12 |
| T7 Consortium | 12(g) | N/A if no group; others rescaled | 5/5 |
| T8 Registration | 20 | valid DPIIT registration when a link exists | 10/8 |

Confidence = 0.45 Evidence + 0.25 Chain + 0.20 Consistency + 0.10 Documents; "cannot confirm" x0.6; overall = weight-averaged
over applicable tests; if T4 or T6 is a gap below 50 the overall is capped at 60. Bands: >=85 and no fail/gap = clear;
any fail without a valid DPIIT registration = concern; otherwise review.

## Mapping to the three metrics
- **Verified match score** = overall confidence (or `null` if nothing could be evaluated).
- **Evidence coverage** = weight of tests resolved as ok/fail / applicable weight (gaps lower coverage, never the match score).
- **Mandatory rule status** = PASSED / UNRESOLVED / FAILED from `rule_engine` (a failure covered by a valid DPIIT exception is UNRESOLVED, not FAILED).

## Recommendation
FAILED mandatory rule (no exception) -> `RECOMMEND_REJECTION`; PASSED + coverage 100 + score >= approval threshold + no open tasks ->
`RECOMMEND_APPROVAL`; else `NEEDS_HUMAN_VERIFICATION`. In LIVE mode, rules with `approved:false` can only yield
`NEEDS_HUMAN_VERIFICATION` (the provisional outcome is recorded alongside).

## Pipeline (identical for LIVE and REPLAY; no case ids)
evidence -> `aggregate` (dedupe, deterministic re-verify, CONFLICTING detection) -> overlays (manual corrections) -> `apply_evidence`
(only accessible, reliable evidence; only >=0.85 reliability can upgrade a proof to "verified") -> `Scorer.analyze` -> ownership graph -> rules -> recommendation -> manual tasks.

## Storage layout
`data/applications/{uuid}/application.json, documents/, runs/{run}/{events.jsonl, run_status.json, research_findings.json, evidence.json, ...,
revisions/{n}/*}, manual_tasks.json, decisions.jsonl, audit.jsonl, usage.jsonl, exports/`. Revisions are immutable; writes are atomic with file locks; ids must be UUIDs (no path traversal).

## Security notes
SSRF guard (public http/https only, DNS-resolved private/metadata ranges blocked, per-hop redirect check, size cap); tool output is wrapped as
untrusted data; credentials only in headers; logs redact key patterns; Excel cells neutralise formula injection; CORS limited to `ALLOWED_ORIGINS`.
