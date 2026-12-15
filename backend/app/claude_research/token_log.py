"""Token-consumption log: one Excel row per Claude API call (openpyxl), plus a JSONL backup next to it.

Sheet "Calls"   - one row per API call (a research agent that pauses and resumes writes one row per turn).
Sheet "Summary" - formulas over "Calls": totals per agent/purpose and per model. Excel computes them when the file is opened.

Safe under concurrent agents (file lock + atomic replace). A logging failure never fails a verification: if the workbook cannot be
written (typically because it is open in Excel on Windows) the row is still appended to the .jsonl file and a warning is logged.
"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from filelock import FileLock
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill

from ..utils.logger import get_logger

log = get_logger("gem.claude.tokenlog")

# (header, key in the row dict, column width)
COLUMNS = [
    ("Timestamp (UTC)", "timestamp", 21), ("Application", "application_id", 38), ("Run", "run_id", 38), ("Agent", "agent", 18),
    ("Purpose", "purpose", 18), ("Model", "model", 18), ("Turn", "turn", 6), ("Input tokens", "input_tokens", 13),
    ("Output tokens", "output_tokens", 13), ("Cache write tokens", "cache_write_tokens", 14), ("Cache read tokens", "cache_read_tokens", 14),
    ("Total tokens", "total_tokens", 13), ("Web searches", "web_searches", 10), ("Web fetches", "web_fetches", 10),
    ("Est. cost (USD)", "cost_usd", 14), ("Duration (s)", "duration_s", 11), ("Stop reason", "stop_reason", 13),
    ("Local cache hit", "local_cache_hit", 11), ("Request ID", "request_id", 32),
]
COL = {key: i + 1 for i, (_, key, _) in enumerate(COLUMNS)}


def _letter(key: str) -> str:
    return "ABCDEFGHIJKLMNOPQRSTUVWXYZ"[COL[key] - 1]


def _sum_formula(sheet_key: str, crit_col: str, crit_cell: str) -> str:
    return f"=SUMIFS(Calls!${_letter(sheet_key)}:${_letter(sheet_key)},Calls!${_letter(crit_col)}:${_letter(crit_col)},{crit_cell})"


def _summary_block(ws, start_row: int, title: str, crit_col: str, labels: list[str]) -> int:
    heads = ["Calls", "Input tokens", "Output tokens", "Cache write tokens", "Cache read tokens", "Total tokens", "Web searches", "Web fetches", "Est. cost (USD)"]
    keys = [None, "input_tokens", "output_tokens", "cache_write_tokens", "cache_read_tokens", "total_tokens", "web_searches", "web_fetches", "cost_usd"]
    ws.cell(start_row, 1, title).font = Font(bold=True, size=12)
    for j, h in enumerate([title.split(" ")[-1].capitalize(), *heads], start=1):
        c = ws.cell(start_row + 1, j, h)
        c.font, c.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F4E78")
    r = start_row + 2
    first = r
    for label in labels:
        ws.cell(r, 1, label)
        for j, k in enumerate(keys, start=2):
            ws.cell(r, j, (f"=COUNTIFS(Calls!${_letter(crit_col)}:${_letter(crit_col)},$A{r},Calls!${_letter('local_cache_hit')}:${_letter('local_cache_hit')},\"no\")"
                           if k is None else _sum_formula(k, crit_col, f"$A{r}")))
        r += 1
    ws.cell(r, 1, "TOTAL").font = Font(bold=True)
    for j in range(2, len(keys) + 2):
        col = ws.cell(1, j).column_letter
        ws.cell(r, j, f"=SUM({col}{first}:{col}{r - 1})").font = Font(bold=True)
    return r + 2


class TokenLog:
    def __init__(self, path: Path, enabled: bool = True, agents: list[str] | None = None, models: list[str] | None = None):
        self.path, self.enabled = Path(path), enabled
        self.agents = list(agents or [])
        self.models = list(models or [])
        self._warned = False

    # ---------------------------------------------------------------- workbook
    def _new_workbook(self) -> Workbook:
        wb = Workbook()
        ws = wb.active
        ws.title = "Calls"
        for i, (head, _, width) in enumerate(COLUMNS, start=1):
            c = ws.cell(1, i, head)
            c.font, c.fill, c.alignment = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F4E78"), Alignment(wrap_text=True, vertical="center")
            ws.column_dimensions[c.column_letter].width = width
        ws.freeze_panes = "A2"
        sm = wb.create_sheet("Summary")
        sm.column_dimensions["A"].width = 24
        for col in "BCDEFGHIJ":
            sm.column_dimensions[col].width = 16
        nxt = _summary_block(sm, 1, "Tokens by agent", "agent", self.agents)
        _summary_block(sm, nxt, "Tokens by model", "model", self.models)
        sm.cell(nxt + len(self.models) + 5, 1, "Costs are estimates from list prices (see claude_research/pricing.py); rows with 'Local cache hit' = yes cost nothing.")
        return wb

    def _write_excel(self, row: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with FileLock(str(self.path) + ".lock", timeout=20):
            wb = load_workbook(self.path) if self.path.exists() else self._new_workbook()
            ws = wb["Calls"]
            ws.append([row.get(key) for _, key, _ in COLUMNS])
            for key in ("input_tokens", "output_tokens", "cache_write_tokens", "cache_read_tokens", "total_tokens"):
                ws.cell(ws.max_row, COL[key]).number_format = "#,##0"
            ws.cell(ws.max_row, COL["cost_usd"]).number_format = "$#,##0.0000"
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
            os.close(fd)
            try:
                wb.save(tmp)
                os.replace(tmp, self.path)
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)

    # ---------------------------------------------------------------- public
    def record(self, row: dict) -> None:
        if not self.enabled:
            return
        row = {**row, "timestamp": row.get("timestamp") or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")}
        row.setdefault("local_cache_hit", "no")
        row["total_tokens"] = sum(int(row.get(k) or 0) for k in ("input_tokens", "output_tokens", "cache_write_tokens", "cache_read_tokens"))
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with FileLock(str(self.path) + ".jsonl.lock", timeout=20), open(self.path.with_suffix(".jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(row, default=str) + "\n")
        except Exception as exc:  # noqa: BLE001 - logging must never break a verification
            log.warning("token jsonl backup failed: %s", type(exc).__name__)
        try:
            self._write_excel(row)
        except Exception as exc:  # noqa: BLE001
            if not self._warned:
                self._warned = True
                log.warning("token log workbook not written (%s); rows are kept in %s. Close the file in Excel.", type(exc).__name__,
                            self.path.with_suffix(".jsonl").name)

    async def arecord(self, row: dict) -> None:
        await asyncio.to_thread(self.record, row)


_instances: dict[str, TokenLog] = {}


def get_token_log(s) -> TokenLog:
    """One TokenLog per workbook path in the process."""
    from ..agents.keys import AGENT_KEYS
    path = Path(s.token_log_path) if s.token_log_path else Path(s.data_dir) / "logs" / "token_usage.xlsx"
    if str(path) not in _instances:
        models = [m for m in dict.fromkeys([s.claude_research_model, s.claude_aux_model]) if m]
        _instances[str(path)] = TokenLog(path, s.token_log_enabled, [*AGENT_KEYS, "notes", "explain", "verification_summary"], models)
    return _instances[str(path)]
