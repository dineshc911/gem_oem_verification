# CLAUDE.md
- Backend: `python -m backend.app` (web research runs on the Claude SDK: `ANTHROPIC_API_KEY`; there is no MCP server). Tests: `.venv\Scripts\python -m pytest -q`; lint: `ruff check .`.
- Never modify `../gem-oem-verification-frontend`. Never print or log secrets; `.env` is gitignored.
- Scores/recommendations are deterministic (`services/`); LLM agents only research and explain. Final status is always `PENDING_HUMAN_REVIEW` until an officer decides.
- Research = Claude's server-side `web_search` + `web_fetch` (dynamic filtering) in `backend/app/claude_research/`. Every Claude API call must go through `ClaudeResearch` so its tokens land in `data/logs/token_usage.xlsx`. Cost caps are settings (`CLAUDE_*`).
- Don't claim a provider/source works unless a real call was made.
- Agents are listed once in `backend/app/agents/keys.py`; the /ui profile score is deterministic (`services/profile_scorecard.py`, `config/profile_scorecard.json`).
