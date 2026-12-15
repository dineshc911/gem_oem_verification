# GeM OEM Verification Backend (prototype)

FastAPI + Claude SDK backend that researches an OEM/reseller application on open-source web pages, cross-checks the evidence
deterministically, scores it on the **28-test OEM verification list** (100 marks, `docs/OEM_verification_test_list.xlsx`), and produces an **explainable recommendation** (Rejected / Hold / Selected).
It never approves or rejects: every run ends in `PENDING_HUMAN_REVIEW` and an officer decides.

## Layout

```
gem_oem_verification/
  .gitignore          repo-wide ignores
  backend/
    app/              api/ (routes) · agents/ (research runner, agent list in keys.py, Probe42 agent) · claude_research/ (web search/fetch
                      client, cost ceiling, Excel token log) · services/ (deterministic logic) · clients/ · schemas/ · repositories/ ·
                      utils/ · policies/ · prompts/ · static/
    config/           business_rules.json · gst_state_codes.json · profile_scorecard.json · source_priority.json · weightage.json
    company_database/ stored Probe42 records, one <CIN>.json per company (used by level 2; see "Data in git" below)
    demo_cases/       synthetic replay fixtures      data/  runtime data (gitignored)      reports/  local Excel exports (gitignored)
    tests/            unit/ · end_to_end/ · verification/ · live/ (-m live only)      scripts/
    main.py  pyproject.toml  uv.lock  requirements.txt  Dockerfile  docker-compose.yml  vercel.json  .env.example
  frontend/           Vite + TypeScript UI (its own Dockerfile)
```

## The 28 tests, evidence levels and verdict
Input is only a company name and a CIN/LLPIN; the rest is found on open web sources. The 28 tests (sections: Land border 50, Government 34,
Business 8, Social 8 = 100 marks; Critical = tests 2, 3, 4, 8, 15, 16, 20) live in `config/test_list.json`, generated from the Excel file:
```powershell
uv run python scripts/import_test_list.py    # docs/OEM_verification_test_list.xlsx -> config/test_list.json + config/test_rules.json
```
`config/profile_scorecard.json` maps each test to a generic evaluator in `services/oem_scoring.py`; nothing company-specific is in `app/` or `config/`.
**The portal mca.gov.in is not used anywhere** (login + CAPTCHA + paid): not searched, fetched, cited or listed as a place to check.

Source classes are in `config/source_classes.json`: GOVERNMENT (GLEIF, GST/foreign registry APIs, official domains) - one source is enough;
PUBLIC (Probe42, RDAP, Tofler/Zauba-style pages, anything unknown) - needs two independent registrable domains. Python assigns the level,
never the model; the multiplier is in `config/business_rules.json -> oem_scoring.evidence_multipliers`:

| Level | x | Level | x |
|---|---|---|---|
| GOVERNMENT, PUBLIC_AGREE, SOCIAL, DECODED, NOT_APPLICABLE | 1.0 | PUBLIC_SINGLE, DECLARATION | 0.5 |
| UNRESOLVED (nothing found, or page unreadable) | 0 | TRIGGERED (hard flag) | 0 |

Score = marks x multiplier. Sources that disagree lower the level; all values are kept. **Verdict** (a recommendation only; the final status is
always `PENDING_HUMAN_REVIEW`): *Rejected* on any hard flag (unless a valid DPIIT Competent Authority registration is on record; a Press Note 3
approval does not count) or total < 50; *Hold* for 50-90, or when test 28 has unresolved adverse news; *Selected* above 90 with no hard flag.
Tests that are "never a hard flag" only add a review note. Thresholds are config.

## Free tools and paid slots
`utils/id_checks.py` (CIN decode, GSTIN checksum, PAN from GSTIN, PAN type letter, home-state GSTIN) and the web APIs
`services/gleif_lookup.py` (LEI record, parents, exceptions) and `services/rdap_lookup.py` (domain registration) run before the agents.
Each run's findings are stored in `data/findings/<CIN>/<date>.json`; a record younger than `FINDINGS_TTL_DAYS` (30) is reused and only
unresolved tests are researched again. Paid tools are empty slots in `clients/tool_slots.py`, reported as NOT_CONFIGURED:
`company_data_api` (Probe42, configured only with its key and base URL), `gst_lookup`, `foreign_registry_lookup`, `trade_data_lookup`,
`document_reader`. A test whose tool is missing is unresolved and listed under manual checks.

## Research agents (`app/agents/keys.py`)
Up to seven Claude requests per live run (only agents with unresolved tests run), each with the server-side `web_search` + `web_fetch` tools.
Prompts are built from `config/test_list.json`, the Rules-sheet system prompt and common rules (`app/agents/prompts.py`):

| Key | Tests |
|---|---|
| `registry` | 1, 14-18 (name, CIN, status, dates, NIC, address, capital) |
| `directors` | 22 |
| `gst` | 19-21 |
| `ownership` | 2, 5-8, 10-12 (parent, ownership above 25%, senior official, BEN-2; runs after registry and directors) |
| `control` | 3, 4, 9 (control through upstream layers, manufacturer or trader, board control; runs after registry and directors, own search/fetch budget) |
| `digital` | 23-25 |
| `media` | 26-28 |

Known registry pages built from the CIN (Tofler, Zauba, Instafinancials, Qorpiq) and the GLEIF API URL are listed in each prompt under
"Known pages - web_fetch these directly". A 403 or bot block is UNREADABLE, never NOT_FOUND. Budgets: `CLAUDE_MAX_SEARCHES_PER_AGENT` (8),
`CLAUDE_MAX_FETCHES_PER_AGENT` (6), `CLAUDE_FETCH_MAX_CONTENT_TOKENS` (10000). The link check (`services/link_check.py`) drops gone / login-walled pages.
Every Claude call goes through `ClaudeResearch` and is a row in `data/logs/token_usage.xlsx`. `CLAUDE_MAX_USD_PER_RUN` (default 2.0) stops
further API turns and agent launches once a run's estimated spend reaches it.

## Setup and run
```powershell
cd backend
uv sync                      # creates backend/.venv from pyproject.toml + uv.lock
copy .env.example .env       # then set ANTHROPIC_API_KEY, EXECUTION_MODE, APP_API_KEY
uv run main.py               # same as: uv run python -m backend.app   -> http://127.0.0.1:8000
```
Frontend (separate terminal): `cd frontend; npm install; npm run dev` -> http://localhost:5173.
Docker: `cd backend; docker compose up --build` (backend on 8000, frontend on 5173).
`requirements.txt` is generated, never edited: `uv export --no-dev --no-emit-project --format requirements-txt -o requirements.txt`.

## API access
Every endpoint except `GET /api/v1/health*` and the `/ui` page needs the header `X-API-Key: <APP_API_KEY>`. Endpoints that start a run or
spend API credit (`/applications/{id}/verify`, `/ui/verifications`, `/ui/verifications/live`, `/level2`, `/level2/live`,
`/verification/company`, live demo runs) also count against `APP_RUNS_PER_HOUR` per key (in memory, per process) and return 429 past it.
With `APP_API_KEY` blank the API is open (local development; a warning is logged). The frontend does not send the header yet.

## Modes
- `EXECUTION_MODE=replay` (default): synthetic fixtures in `demo_cases/`; no network, no LLM. Demo cases always run in replay.
- `EXECUTION_MODE=live`: real agents. Missing `ANTHROPIC_API_KEY` -> HTTP 409; never a silent fallback to replay.
- `EXECUTION_MODE=replay_fixture`: a live run recorded by `scripts/record_fixture.py` (`tests/fixtures/<CIN>.json`, dir set by
  `REPLAY_FIXTURE_DIR`) is replayed: parsing, GST pivot, the recorded link check, verify and scoring, with zero API and network calls.
  No fixture for the CIN -> the run fails with the command to record one.

## Configuration
`config/test_list.json` + `config/test_rules.json` (generated, 28 tests), `config/profile_scorecard.json` (test -> evaluator, section -> agents), `config/source_classes.json`, `config/business_rules.json` (`oem_scoring`), `config/registry_pages.json` (registry page templates built from the CIN), `config/weightage.json`, `config/business_rules.json`
(`oem_scoring` plus legacy T1-T8), `config/source_priority.json`, `config/gst_state_codes.json`. Weights and rules are proposals, **not approved**.

## Tests
```powershell
uv run pytest -q                                   # unit, end-to-end, verification; live tests deselected
uv run pytest -m live tests/live/test_live_pipeline.py   # spends API credit; needs ANTHROPIC_API_KEY
uv run ruff check .
```
There is exactly one live test (`tests/live/test_live_pipeline.py`, the company in `tests/delta_case.py`). It runs with the test-time
settings `CLAUDE_RESEARCH_MODEL=claude-haiku-5-5`, `CLAUDE_RESEARCH_EFFORT=low`, `CLAUDE_MAX_SEARCHES_PER_AGENT=4`,
`CLAUDE_MAX_FETCHES_PER_AGENT=3`, `CLAUDE_LOCAL_CACHE=true`, `CLAUDE_MAX_USD_PER_RUN=0.50` (a value already in the environment wins).
`tests/unit/test_replay_fixture.py` checks the same assertions (28 rows, CIN decode, tests 15-17 and 19, PAN, no hard flag from tests 13-22) and the total score from the recorded fixture, offline; it is skipped
until the fixture is recorded:
```powershell
uv run python scripts/record_fixture.py --cin U32109TN2008FTC120482 --name "Delta Electronics Pvt. Ltd."   # one live run
uv run python scripts/record_fixture.py --cin <CIN> --name "<name>" [--agent registry|directors|gst|ownership|digital|media]                 # any other company
```
Neither the live test nor the recorder has been run yet. Other unit tests need no network (`tests/conftest.py` stubs GLEIF/RDAP).

## Field verification
Agents report each site's value as a separate finding (field vocabulary in `app/prompts/evidence_contract.md`); Python decides. Values are
normalised (names: Pvt/Ltd/&, punctuation, case; dates to ISO; DIN to 8 digits; GSTIN/PAN upper case; land-border countries via aliases, Hong Kong
and Macau count as China, Taiwan is not a border country) and distinct registrable domains are counted. The Excel export layout is unchanged
(Section, Field, What is checked, Points, Value, Citation 1, Citation 2, Notes, Status, Score).

## Deploying on Vercel: limitations
- Storage is `/tmp` on the function instance: ephemeral and not shared between instances, so results can vanish or be missing on the next request.
- The execution manager and the run quota are in memory, per instance; a run started on one instance is unknown to another.
- A function has a time limit; a live run (up to seven agents, often 1-3 minutes) can exceed it. `/ui/verifications/live` streams so the run
  finishes inside one request where the limit allows.
- The Vercel project root must be `backend/` (where `vercel.json` is); the backend then cannot serve `frontend/dist`, so deploy the
  frontend separately and set `ALLOWED_ORIGINS`.

## Data in git
`company_database/*.json` are third-party (Probe42) licensed records that include directors' PANs, dates of birth and other personal data.
They should not be in a public repository (see the report on phase 3, item 14).

## Known limitations
- Demo officer auth (static tokens) is not production identity management; the API key is a single shared secret.
- GST, BIS, IP India and DPIIT portals are not integrated (CAPTCHA/login); they produce manual tasks. MCA is never used.
- The built frontend (`../frontend`) was not changed: it renders the 28 rows from `/ui/config`, but has no icons for the new agent keys and no Critical badge yet.
- The Tofler `/directors` URL pattern is assumed, not confirmed against the live site.
- Scoring weights and rules are proposals pending GeM approval.
