"""Claude SDK research client: Anthropic's server-side web search + web fetch tools (dynamic filtering) and a plain text call.

Replaces the Tavily / Exa / Domo path. Cost levers, all in one place:
  * web_search_20260318 / web_fetch_20260318 = dynamic filtering: Claude filters search/fetch results with code before they enter its
    context, so far fewer page tokens are billed. (Needs Claude 4.6+; no separate code-execution tool is declared.)
  * hard caps: max_uses on both tools, max_content_tokens on web_fetch, max_tokens and a continuation limit.
  * login-wall / CAPTCHA portals are blocked for web_fetch (they cannot be read anyway and the prompts forbid them).
  * effort is set explicitly (medium for research, low for text-only calls) and the system prompt is prompt-cached.
  * identical research requests are answered from a local cache (no API call; logged as a zero-token 'local cache hit' row).
  * a small model for the text-only notes / explanation calls.
Every API call writes its token usage to the Excel log (token_log.py).
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..utils.logger import get_logger
from .pricing import estimate_cost
from .token_log import TokenLog, get_token_log

log = get_logger("gem.claude")

# Official portals need CAPTCHA / login, social networks are login walls: never worth fetching tokens for.
FETCH_BLOCKED = ["linkedin.com", "facebook.com", "instagram.com", "x.com", "twitter.com", "mca.gov.in", "services.gst.gov.in"]
_URL_RE = re.compile(r"https?://[^\s\"'<>\\)\]]+")
_RESULT_TYPES = ("web_search_tool_result", "web_fetch_tool_result")


class ClaudeError(Exception):
    """Raised for refusals / empty answers so callers can record a model error for the agent."""


@dataclass
class ResearchResult:
    text: str = ""
    urls: set[str] = field(default_factory=set)
    searches: int = 0
    fetches: int = 0
    turns: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: float = 0.0
    stop_reason: str | None = None
    from_cache: bool = False
    queries: list[str] = field(default_factory=list)  # web_search queries the model issued
    fetched: list[str] = field(default_factory=list)  # web_fetch URLs the model requested
    raw_blocks: list = field(default_factory=list)  # tool results, kept only when CLAUDE_RECORD_RAW=true (scripts/record_fixture.py)


def _walk_urls(obj, out: set[str]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "url" and isinstance(v, str) and v.startswith(("http://", "https://")):
                out.add(v)
            else:
                _walk_urls(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _walk_urls(v, out)


def _tool_inputs(content, res) -> None:
    """Record the web_search queries and web_fetch URLs the model asked for (server_tool_use blocks), for the run's event log."""
    for b in content or []:
        if isinstance(b, dict):
            d = b
        elif hasattr(b, "model_dump"):
            try:
                d = b.model_dump(mode="json")
            except TypeError:
                d = b.model_dump()
        else:
            d = {}
        if not isinstance(d, dict):
            continue
        if d.get("type") != "server_tool_use":
            continue
        inp = d.get("input") or {}
        if d.get("name") == "web_search" and inp.get("query"):
            res.queries.append(str(inp["query"])[:200])
        elif d.get("name") == "web_fetch" and inp.get("url"):
            res.fetched.append(str(inp["url"])[:300])


def collect_urls(content) -> set[str]:
    """URLs that a search/fetch actually returned (the only URLs a finding may cite): result blocks, text citations, and the URLs that
    appear in code-execution output (dynamic filtering processes the raw results in code)."""
    out: set[str] = set()
    for b in content or []:
        d = b.model_dump() if hasattr(b, "model_dump") else dict(b)
        t = d.get("type", "")
        if t in _RESULT_TYPES:
            _walk_urls(d.get("content"), out)
        elif "code_execution" in t and t.endswith("_result"):
            out.update(u.rstrip(".,;") for u in _URL_RE.findall(json.dumps(d.get("content"), default=str)))
        elif t == "text":
            _walk_urls(d.get("citations") or [], out)
    return out


def final_text(content) -> str:
    """The answer = text after the last tool activity (text before it is narration such as 'let me search')."""
    blocks = list(content or [])
    last_tool = max((i for i, b in enumerate(blocks) if getattr(b, "type", "") != "text" and getattr(b, "type", "") != "thinking"), default=-1)
    tail = [b.text for b in blocks[last_tool + 1:] if getattr(b, "type", "") == "text"]
    return "".join(tail) or "".join(getattr(b, "text", "") for b in blocks if getattr(b, "type", "") == "text")


def _usage(msg) -> dict:
    u = msg.usage
    st = getattr(u, "server_tool_use", None)
    return {"input_tokens": getattr(u, "input_tokens", 0) or 0, "output_tokens": getattr(u, "output_tokens", 0) or 0,
            "cache_write_tokens": getattr(u, "cache_creation_input_tokens", 0) or 0, "cache_read_tokens": getattr(u, "cache_read_input_tokens", 0) or 0,
            "web_searches": getattr(st, "web_search_requests", 0) or 0, "web_fetches": getattr(st, "web_fetch_requests", 0) or 0}


class ClaudeResearch:
    def __init__(self, settings, token_log: TokenLog | None = None, client=None):
        self.s = settings
        self.tlog = token_log or get_token_log(settings)
        self._client = client
        self.tokens = {"input": 0, "output": 0}
        # every call's usage, including agents that later fail: the run total must equal the Excel log
        self.totals = {"prompt_tokens": 0, "output_tokens": 0, "cache_write_tokens": 0, "cache_read_tokens": 0, "web_searches": 0,
                       "web_fetches": 0, "estimated_cost_usd": 0.0, "claude_calls": 0}
        self._cache_dir = Path(settings.data_dir) / "cache" / "claude"

    def over_budget(self) -> bool:
        """True once this run's estimated Claude spend reached CLAUDE_MAX_USD_PER_RUN (0 = no ceiling)."""
        cap = float(getattr(self.s, "claude_max_usd_per_run", 0) or 0)
        return cap > 0 and self.totals["estimated_cost_usd"] >= cap

    def configured(self) -> bool:
        return bool(self.s.anthropic_api_key)

    @property
    def client(self):
        if self._client is None:
            import anthropic
            self._client = anthropic.AsyncAnthropic(api_key=self.s.anthropic_api_key or None, max_retries=self.s.max_retries,
                                                    timeout=float(self.s.llm_request_timeout_seconds))
        return self._client

    # ------------------------------------------------------------------ request pieces
    def web_tools(self, searches: int | None = None, fetches: int | None = None) -> list[dict]:
        s = self.s
        search = {"type": "web_search_20260318", "name": "web_search", "max_uses": searches if searches is not None else s.claude_max_searches_per_agent,
                  "user_location": {"type": "approximate", "country": "IN"}}
        fetch = {"type": "web_fetch_20260318", "name": "web_fetch", "max_uses": fetches if fetches is not None else s.claude_max_fetches_per_agent,
                 "max_content_tokens": s.claude_fetch_max_content_tokens, "blocked_domains": FETCH_BLOCKED}
        return [search] if fetches == 0 else [search, fetch]

    def _base(self, model: str, effort: str, system: str, max_tokens: int) -> dict:
        return {"model": model, "max_tokens": max_tokens, "output_config": {"effort": effort},
                "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]}

    async def _call(self, kw: dict, *, agent: str, purpose: str, turn: int, app_id, run_id):
        """One streamed API call + one Excel row. Streaming keeps long server-tool turns from hitting HTTP timeouts."""
        t0 = time.monotonic()
        async with self.client.messages.stream(**kw) as stream:
            msg = await stream.get_final_message()
        u = _usage(msg)
        cost = estimate_cost(kw["model"], u["input_tokens"], u["output_tokens"], u["cache_write_tokens"], u["cache_read_tokens"],
                             u["web_searches"], self.s.claude_web_search_usd_per_1k)
        self.tokens["input"] += u["input_tokens"] + u["cache_write_tokens"] + u["cache_read_tokens"]
        self.tokens["output"] += u["output_tokens"]
        for k, v in (("prompt_tokens", u["input_tokens"]), ("output_tokens", u["output_tokens"]), ("cache_write_tokens", u["cache_write_tokens"]),
                     ("cache_read_tokens", u["cache_read_tokens"]), ("web_searches", u["web_searches"]), ("web_fetches", u["web_fetches"]),
                     ("estimated_cost_usd", cost or 0.0), ("claude_calls", 1)):
            self.totals[k] += v
        await self.tlog.arecord({"application_id": app_id, "run_id": run_id, "agent": agent, "purpose": purpose, "model": kw["model"], "turn": turn,
                                 **u, "cost_usd": cost, "duration_s": round(time.monotonic() - t0, 2), "stop_reason": msg.stop_reason,
                                 "request_id": getattr(msg, "_request_id", None) or getattr(msg, "id", None)})
        return msg, u, cost or 0.0

    # ------------------------------------------------------------------ local result cache
    def _cache_key(self, *parts: str) -> Path:
        return self._cache_dir / (hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest() + ".json")

    def _cache_get(self, path: Path) -> dict | None:
        if not self.s.claude_local_cache or not self.s.search_cache_enabled:
            return None
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            return d if time.time() - d["ts"] <= self.s.search_cache_ttl_seconds else None
        except (OSError, ValueError, KeyError):
            return None

    def _cache_put(self, path: Path, data: dict) -> None:
        if not self.s.claude_local_cache or not self.s.search_cache_enabled:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({**data, "ts": time.time()}), encoding="utf-8")
        except OSError:
            pass

    # ------------------------------------------------------------------ research (web search + web fetch)
    async def research(self, *, system: str, user: str, agent: str, app_id: str | None = None, run_id: str | None = None,
                       on_turn=None, valid=None, max_searches: int | None = None, max_fetches: int | None = None) -> ResearchResult:
        s = self.s
        model = s.claude_research_model
        ckey = self._cache_key("research", model, agent, system, user)
        hit = self._cache_get(ckey)
        if hit and valid and not valid(hit.get("text", "")):
            hit = None  # a cached answer that is not valid findings JSON is never replayed
        if hit:
            await self.tlog.arecord({"application_id": app_id, "run_id": run_id, "agent": agent, "purpose": "research", "model": model, "turn": 0,
                                     "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "stop_reason": "local_cache", "local_cache_hit": "yes"})
            return ResearchResult(text=hit["text"], urls=set(hit["urls"]), from_cache=True, stop_reason="local_cache", queries=hit.get("queries", []), fetched=hit.get("fetched", []))
        res = ResearchResult()
        kw = {**self._base(model, s.claude_research_effort, system, s.claude_max_tokens), "tools": self.web_tools(max_searches, max_fetches)}
        messages = [{"role": "user", "content": user}]
        repaired = False
        for turn in range(1, s.claude_max_continuations + 2):
            if self.over_budget():  # the run's cost ceiling was reached (by this or another agent): no further API call
                raise ClaudeError("COST_CEILING")
            msg, u, cost = await self._call({**kw, "messages": messages}, agent=agent, purpose="research", turn=turn, app_id=app_id, run_id=run_id)
            res.turns, res.stop_reason = turn, msg.stop_reason
            res.input_tokens += u["input_tokens"]; res.output_tokens += u["output_tokens"]  # noqa: E702
            res.cache_write_tokens += u["cache_write_tokens"]; res.cache_read_tokens += u["cache_read_tokens"]  # noqa: E702
            res.searches += u["web_searches"]; res.fetches += u["web_fetches"]; res.cost_usd += cost  # noqa: E702
            res.urls |= collect_urls(msg.content)
            _tool_inputs(msg.content, res)
            if getattr(s, "claude_record_raw", False):
                res.raw_blocks += [b.model_dump(mode="json") if hasattr(b, "model_dump") else b for b in msg.content
                                   if "tool" in str(getattr(b, "type", "") or (b.get("type") if isinstance(b, dict) else ""))]
            if on_turn:
                on_turn(res)
            if msg.stop_reason == "pause_turn":  # a server tool loop hit its iteration limit: send the turn back to continue it
                messages.append({"role": "assistant", "content": msg.content})
                continue
            if msg.stop_reason == "refusal":
                raise ClaudeError("REFUSAL")
            if msg.stop_reason == "max_tokens":  # the JSON answer was cut off: raise CLAUDE_MAX_TOKENS or lower CLAUDE_RESEARCH_EFFORT
                raise ClaudeError("MAX_TOKENS")
            res.text = final_text(msg.content)
            if valid and not valid(res.text):
                alt = "".join(getattr(b, "text", "") for b in msg.content if getattr(b, "type", "") == "text")  # the JSON may sit in an earlier text block
                if valid(alt):
                    res.text = alt
                elif not repaired:  # one bounded repair turn: ask for the JSON object alone, from what the model already read
                    repaired = True
                    messages.append({"role": "assistant", "content": msg.content})
                    messages.append({"role": "user", "content": "Your last reply was not the JSON object. Reply now with ONLY the JSON object {\"findings\": [...]} built from the pages you already read. No other text."})
                    continue
            break
        if not res.text:
            raise ClaudeError("EMPTY_ANSWER" if res.stop_reason != "pause_turn" else "CONTINUATION_LIMIT")
        if res.stop_reason == "end_turn" and (not valid or valid(res.text)):  # a truncated or invalid answer is not cached
            self._cache_put(ckey, {"text": res.text, "urls": sorted(res.urls), "queries": res.queries, "fetched": res.fetched})
        return res

    # ------------------------------------------------------------------ plain text (no tools): notes, explanation, summaries
    async def complete(self, *, system: str, user: str, purpose: str, app_id: str | None = None, run_id: str | None = None,
                       max_tokens: int | None = None, model: str | None = None) -> str:
        s = self.s
        model = model or s.claude_aux_model
        kw = {**self._base(model, s.claude_aux_effort, system, max_tokens or s.claude_aux_max_tokens),
              "messages": [{"role": "user", "content": user}]}
        msg, _, _ = await self._call(kw, agent=purpose, purpose=purpose, turn=1, app_id=app_id, run_id=run_id)
        if msg.stop_reason == "refusal":
            raise ClaudeError("REFUSAL")
        if msg.stop_reason == "max_tokens":
            raise ClaudeError("MAX_TOKENS")
        text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text").strip()
        if not text:
            raise ClaudeError("EMPTY_ANSWER")
        return text
