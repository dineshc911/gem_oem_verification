# GeM OEM Verification Backend (prototype)

FastAPI + Claude SDK backend that researches an OEM/reseller application, cross-checks evidence deterministically,
applies the T1-T8 scorecard and produces an **explainable recommendation**. It never approves or rejects: every run ends in
`PENDING_HUMAN_REVIEW` and an officer decides. The frontend in `../gem-oem-verification-frontend` is untouched.

## Project layout

```
backend/
  app/          api/ (routes) · agents/ (research runner on the Claude SDK, Probe42 agent) · claude_research/ (web search/fetch client, Excel token log)
                services/ (deterministic logic)
                clients/ · schemas/ · repositories/ · utils/ · policies/ · prompts/ · static/
  config/       tunable JSON (weights, rules, scorecard, source priority, agent settings)
  data/         runtime data (gitignored)      demo_cases/  sample inputs
  tests/  scripts/  .env  .env.example  Dockerfile  requirements.txt
frontend/       React/Vite UI
README.md  CLAUDE.md  pyproject.toml  docker-compose.yml  start_ui.bat  start_backend.bat  start_frontend.bat
```

## Architecture
- 5 parallel Claude research agents (government/registry, ownership, digital presence, social media & news, public intelligence) using Anthropic's server-side `web_search` + `web_fetch` tools with dynamic filtering (`backend/app/claude_research/`), + a tool-less explanation call and a notes call (small model).
- Offline GSTIN/PAN/CIN checks (format + checksum) run before the agents in every mode.
- Speed: the free, deterministic first calls (identifier checks, playbook pages) run in parallel up front (prefetch); each agent then runs as
  its own Claude request with its own time limit (`AGENT_TIMEOUT_SECONDS`) and a per-call timeout, so a stuck agent never holds up the others.
- Cost: dynamic filtering, `max_uses` caps on search/fetch, a page-token cap, medium effort, prompt-cached system prompts, a local cache for repeated
  requests, and Haiku for the text-only calls. Every API call is a row in `data/logs/token_usage.xlsx` (tokens, cache, searches, estimated USD). The /ui page also polls the run status,
  so it never stays on "scanning" if the live stream drops.
- Deterministic engines: field matching, NetworkX ownership, rule engine, T1-T8 scorecard, recommendation, and the four-section
  OEM profile trust score (`services/profile_scorecard.py`, weights in `config/profile_scorecard.json`).
- JSON-file storage (`data/`), SSE progress, 10-sheet Excel export, audit log.
- LLM and web research: Claude SDK (`CLAUDE_RESEARCH_MODEL`, `CLAUDE_AUX_MODEL`); only `ANTHROPIC_API_KEY` is needed.

## Setup (Windows PowerShell)
```powershell
cd "C:\New folder\GEM\gem-oem-verification"
python -m venv .venv
.\.venv\Scripts\python -m pip install -r backend\requirements.txt
```
Edit `.env` (never committed): `ANTHROPIC_API_KEY` is the only key research needs (Claude web search + web fetch). Token usage per API call is logged to `data/logs/token_usage.xlsx`. GLEIF needs no key.

## Run
```powershell
.\.venv\Scripts\python -m backend.app        # API + UI on http://127.0.0.1:8000
```
Swagger: http://127.0.0.1:8000/docs. Health: `/api/v1/health`, `/api/v1/health/providers`.

**OEM verification screen:** http://127.0.0.1:8000/ui - enter an entity name and GSTIN (or pick a demo case in REPLAY mode).
The page follows the live SSE stream, fills the four sections (government records, business & digital presence, directors &
shareholding with the land-border map, social media & news) as each agent reports, then shows the deterministic profile score.
It is served by the backend; the React frontend is unchanged.


## Modes
- `EXECUTION_MODE=replay` (default): uses synthetic fixtures in `demo_cases/`; no network/LLM. Demo cases always run in REPLAY and are labelled synthetic.
- `EXECUTION_MODE=live`: real agents and providers. Missing credentials -> HTTP 409; the system never silently falls back to replay.

## Demo cases
```powershell
.\.venv\Scripts\python backend\scripts\run_demo.py
```
Complete (96, clear), partial (60, needs verification), mismatch (85 / reseller, concern) cases, run through the same pipeline as live.

## Typical flow
1. `POST /api/v1/applications` with `{"form": {...}}` -> `id`
2. `POST /api/v1/applications/{id}/verify` -> `run_id`; follow `/stream` (SSE)
3. `GET /scorecard`, `/evidence`, `/ownership`, `/manual-tasks`
4. Officer (headers `X-Officer-Id`, `X-Officer-Token` from `DEMO_OFFICERS`): `POST /manual-review`, then `POST /decision` with `reason` and `verification_run_id`
5. `GET /export` for Excel

## Company registry (Probe42) slot
Set `PROBE42_API_KEY` and `PROBE42_BASE_URL` (and, if their docs differ, the paths / header) in `.env`. Until then the
`company_registry_lookup` tool returns `NOT_CONFIGURED` and registry facts (incorporation date, business activity, registered
office, directors, DINs, shareholding) show as "not verified" - never as a mismatch. The raw vendor record goes to the agents,
which extract fields as facts, so no vendor schema is hard-coded.

## Configuration
`config/weightage.json` (scorecard weights/thresholds from the scorecard docx), `config/profile_scorecard.json` (the /ui trust score),
`config/business_rules.json`, `source_priority.json`,
`search_templates.json`, `agent_settings.json`. Both weightage and rules are marked **not approved**; in LIVE mode this forces `NEEDS_HUMAN_VERIFICATION`.

## Tests
```powershell
.\.venv\Scripts\python -m pytest -q          # live tests are deselected by default
.\.venv\Scripts\python -m pytest -m live     # spends provider credits; needs keys
.\.venv\Scripts\python -m ruff check .
```

## Known limitations
- Demo officer auth (static tokens) is not production identity management.
- Single-instance in-memory execution manager and JSON storage; not for multi-worker deployment.
- MCA, GST, BIS, IP India, DPIIT are not integrated (CAPTCHA/login/unknown access): they produce manual tasks. The Probe42 slot is
  ready but untested against a live account.
- The three demo cases use made-up GSTINs whose check character is wrong, so the new offline GSTIN check marks them as mismatches
  (correct last characters: case 1 `Z`, case 2 `D`, case 3 `W`).
- The Claude web-search path is covered by mocked tests only; no live call has been made yet. Cost figures are list-price estimates.
- `domain_lookup` (RDAP) is no longer reachable by the agents, so `website.domain_registered` is only reported when a fetched page states it.
- Scoring weights/rules are proposals pending GeM approval.

