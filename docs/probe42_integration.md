# Probe42 company verification: integration notes

## Existing codebase analysis (reused, not rebuilt)
- Backend: FastAPI app factory `backend/app/main.py`, `Settings` in `config.py`, JSON file storage under `data/`, `/api/v1/health` already exists (reused, no new health route).
- Existing LLM path is Domo AI Services (`agents/domo_llm.py`); existing research agents already use Tavily/Exa through the embedded MCP server (digital presence, media/news). Those are **not duplicated**: business/digital-presence and news/social checks remain with the existing agents.
- A Probe42 "slot" already existed in `mcp_server/providers/company_registry_provider.py` (untested). It is left untouched; the new pipeline lives in the backend (`mcp_server` must not import backend).
- `.env` and config conventions were kept; new settings were added to `Settings` and `.env.example`.

## What was added (all under `backend/app/`)
| Area | Files |
|---|---|
| Client | `clients/probe42_client.py` (8 endpoints, retry/backoff, Retry-After, budget, cache), `clients/claude_client.py` (Domo-backed) |
| Services | `company_verification`, `gst_verification`, `director_verification`, `shareholder_verification`, `ownership_analysis`, `land_border_verification`, `document_verification`, `evidence_service` |
| Agent | `agents/verification_agent.py` (9-step workflow) |
| API | `api/verification_routes.py`: `POST /api/v1/verification/company`, `GET /{id}`, `/{id}/shareholders`, `/{id}/ownership`, `/{id}/evidence` |
| Schemas/policy | `schemas/request.py`, `response.py`, `probe42_models.py` (lenient), `policies/land_border_rules.json` |
| Utils | `utils/validators.py`, `utils/cache.py` |
| Tests | `tests/verification/test_verification.py` (mocked HTTP; no live call has been made) |

## Gaps in the supplied Excel (not guessed; need Probe42 integration docs)
1. **Base URL** and **authentication**: not in the listing. `PROBE42_API_KEY_HEADER` defaults to the project's earlier, unconfirmed `x-api-key`. The sandbox key was placed in `.env`; `PROBE42_BASE_URL` is still empty, so no live call has been made.
2. **Query parameters, observed in the sandbox (not from documentation; re-confirm for production):** Search Entities takes `filters=<JSON>` with keys `nameStartsWith` and `pinCode`; Director Network takes `din=<DIN>` (`pan=` is rejected in the sandbox); `x-api-version: 1.3` is required and the sandbox paths omit the `/probe_pro` prefix (set in `.env` via `PROBE42_*_PATH`).
3a. **Director Details (API 2) does not work in the sandbox as called**: `/directors/{dinorpan}` answers 400 "DIN or PAN must be given" for every DIN tried and every parameter variation; director nationality therefore comes only from the comprehensive response (`authorized_signatories[].nationality`). Company Secretaries / CFOs have no DIN and no nationality in Probe42.
3. **Documents (APIs 4 and 5) are NOT working.** No sandbox endpoint or parameter name for `reference-document` / `reference-document-by-id` could be found (`/probe_reports` rejects the key; `/probe_reports_sandbox` answers "invalid url"). The MGT-7 document id is available at `shareholdings_summary[].metadata.doc_id`. Needs Probe42's documentation.
4. Several endpoint paths are truncated in the Excel (`...comprehensive`, `...reference-docume`); paths follow the brief and are overridable (`PROBE42_*_PATH`).
5. **Response envelope** and nesting of `shareholdings` (category vs share class), `holding_entities` etc. are inferred; parsing is defensive. Validate against a real response, then tighten `probe42_models.py`.
6. No name-history field was identified in the listing: a name mismatch is reported as MISMATCH with that caveat.
7. "Country of incorporation" is not a Probe42 field: it is derived (valid MCA CIN + Indian registered office) and flagged `derived_by_rule` in evidence.

## Behaviour that matters
- Deterministic Python decides every fact, number and status. The LLM (via the existing Domo AI Services credentials) only writes the summary from a minimal facts JSON; with neither, a template summary is used.
- Nationality only from Probe42 fields (signatories, then Director Details by DIN); otherwise `UNKNOWN`. `all_shareholders_indian` is never `true`.
- Percentages use the share-class total as denominator; director shareholdings and >5% holders are kept separate and never summed.
- Indirect ownership = product of path percentages, summed over distinct paths (60% x 80% = 48%). Unresolved branches plus the undisclosed remainder form `unverified_ultimate_ownership_percentage`.
- Land-border policy is a **DRAFT** (`approved_by_compliance: false`): the engine can report exposure and gaps but never returns a final VERIFIED land-border result until compliance approves the file. Overall status is always for human review.
- Raw company PAN is masked in responses/logs; evidence uses internal `EV-n` references, no authenticated URLs.

## Next steps
Set `PROBE42_BASE_URL` and parameter names from Probe42 docs, run one sandbox verification, compare the real JSON against `probe42_models.py`, then have compliance approve `land_border_rules.json`.
