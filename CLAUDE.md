# CLAUDE.md
- Backend: `python -m backend.app` (embedded MCP at `/mcp`). Tests: `.venv\Scripts\python -m pytest -q`; lint: `ruff check .`.
- Never modify `../gem-oem-verification-frontend`. Never print or log secrets; `.env` is gitignored.
- Scores/recommendations are deterministic (`services/`); LLM agents only research and explain. Final status is always `PENDING_HUMAN_REVIEW` until an officer decides.
- `backend/app/mcp_server/` (the Tavily/Exa/GLEIF research MCP) stays self-contained: it must not import from the rest of `backend/app/` (api, agents, services).
- Don't claim a provider/source works unless a real call was made; update `docs/source_feasibility.md` honestly.
- Agents are listed once in `backend/app/agents/keys.py`; the /ui profile score is deterministic (`services/profile_scorecard.py`, `config/profile_scorecard.json`).
