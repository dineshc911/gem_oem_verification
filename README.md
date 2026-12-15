# GeM OEM Verification Backend (prototype)

FastAPI + Google ADK backend that researches an OEM/reseller application, cross-checks evidence deterministically,
applies the T1-T8 scorecard and produces an **explainable recommendation**. It never approves or rejects: every run ends in
`PENDING_HUMAN_REVIEW` and an officer decides. The frontend in `../gem-oem-verification-frontend` is untouched.

## Project layout

```
backend/
  app/          api/ (routes) · agents/ (ADK research agents, orchestrator, Probe42 agent)
                mcp_server/ (Tavily, Exa, GLEIF MCP; self-contained) · services/ (deterministic logic)
                clients/ · schemas/ · repositories/ · utils/ · policies/ · prompts/ · static/
  config/       tunable JSON (weights, rules, scorecard, source priority, agent settings)
  data/         runtime data (gitignored)      demo_cases/  sample inputs
  tests/  scripts/  .env  .env.example  Dockerfile  requirements.txt
frontend/       React/Vite UI
docs/  README.md  CLAUDE.md  pyproject.toml  docker-compose.yml  start_ui.bat  start_dev.bat
```

## Architecture (see `docs/architecture.md` for 7 Mermaid diagrams)
- 6 parallel ADK research agents (government/registry, ownership, digital presence, social media & news, public intelligence, product) + a tool-less recommendation agent (explanation only).
- Offline GSTIN/PAN/CIN checks (format + checksum) run before the agents in every mode.
- Speed: the form-determined first searches of every agent run in parallel up front (prefetch); each agent then runs in its own
  ADK Runner with its own time limit (`AGENT_TIMEOUT_SECONDS`), a soft deadline that stops its tool use, and a Domo request
  timeout with one retry, so a stuck agent or model call never holds up the others. The /ui page also polls the run status,
  so it never stays on "scanning" if the live stream drops.
- Research MCP server (`backend/app/mcp_server/`: Tavily, Exa, GLEIF, safe page fetch, government datasets, URL validation, identifier checks,
  company-registry slot (Probe42), RDAP domain records, GDELT news, website profile, marketplace and social-profile search). **Embedded** in the backend at `/mcp` by default; deployable alone later.
- Deterministic engines: field matching, NetworkX ownership, rule engine, T1-T8 scorecard, recommendation, and the four-section
  OEM profile trust score (`services/profile_scorecard.py`, weights in `config/profile_scorecard.json`).
- JSON-file storage (`data/`), SSE progress, 10-sheet Excel export, audit log.
- LLM: Domo (`DomoLlm` adapter, `domo.domo_ai.domogpt-large-v3:anthropic`), tool calls via a JSON text protocol.

## Setup (Windows PowerShell)
```powershell
cd "C:\New folder\GEM\gem-oem-verification"
python -m venv .venv
.\.venv\Scripts\python -m pip install -r backend\requirements.txt
```
Edit `.env` (never committed): `DOMO_DEVELOPER_TOKEN`, `TAVILY_API_KEY`, optional `EXA_API_KEY`. GLEIF needs no key.

## Run
```powershell
.\.venv\Scripts\python -m backend.app        # API + embedded MCP on http://127.0.0.1:8000
```
Swagger: http://127.0.0.1:8000/docs. Health: `/api/v1/health`, `/api/v1/health/providers`.

**OEM verification screen:** http://127.0.0.1:8000/ui - enter an entity name and GSTIN (or pick a demo case in REPLAY mode).
The page follows the live SSE stream, fills the four sections (government records, business & digital presence, directors &
shareholding with the land-border map, social media & news) as each agent reports, then shows the deterministic profile score.
It is served by the backend; the React frontend is unchanged.

Standalone MCP (later): set `EMBED_MCP=false`, `MCP_SERVER_URL=http://host:8001/mcp`, run `python -m backend.app.mcp_server.server` (or `docker compose --profile standalone up`).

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
  ready but untested against a live account. See `docs/source_feasibility.md`.
- The three demo cases use made-up GSTINs whose check character is wrong, so the new offline GSTIN check marks them as mismatches
  (correct last characters: case 1 `Z`, case 2 `D`, case 3 `W`).
- Domo native function calling is unverified; the JSON text protocol is used. Token/cost usage is reported as unavailable.
- ADK `ParallelAgent` emits a deprecation warning (still functional).
- Scoring weights/rules are proposals pending GeM approval.

## Docs
`docs/architecture.md`, `docs/low_level_design.md`, `docs/api_contract.md`, `docs/source_feasibility.md`.
