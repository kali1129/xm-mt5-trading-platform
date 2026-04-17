"""Memory layer — writes per-trade and per-day records to CLAUDE.md.

CLAUDE.md is read by the DECISION slot at startup to calibrate confidence.
Format is structured for fast LLM parsing (no prose sections).

File layout::

    # CLAUDE.md — XM Bot Trading Memory
    ## Session 2026-04-15

    ### Trades
    | ts | symbol | dir | entry | exit | sl | tp | pnl_usd | rr | result | signal |
    ...

    ### Daily Summary
    | date | trades | wins | wr | pnl_usd | avg_rr | max_loss | kill_switch |
    ...

The DECISION slot should read only the last N_CONTEXT_DAYS of data to keep
token usage within the 300-token input budget.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger("xm_bot.memory_layer")

# Number of calendar days to include when building the context block for
# the DECISION slot (keeps total tokens well under 300).
N_CONTEXT_DAYS = 7

_HEADER = "# CLAUDE.md — XM Bot Trading Memory\n"
_SECTION_TRADES = "### Trades\n"
_SECTION_DAILY = "### Daily Summary\n"
_TRADE_HEADER = "| ts | symbol | dir | entry | exit | sl | tp | pnl_usd | rr | result | signal |\n|---|---|---|---|---|---|---|---|---|---|---|\n"
_DAILY_HEADER = "| date | trades | wins | wr | pnl_usd | avg_rr | max_loss | kill_switch |\n|---|---|---|---|---|---|---|---|\n"


def _claude_md_path(root_path: Path | str) -> Path:
    return Path(root_path) / "CLAUDE.md"


def _today_section_header() -> str:
    return f"## Session {datetime.now(tz=UTC).date().isoformat()}\n\n"


# ---------------------------------------------------------------------------
# Public write functions
# ---------------------------------------------------------------------------

def write_trade_memory(
    root_path: Path | str,
    *,
    symbol: str,
    direction: str,
    entry_price: float,
    exit_price: float | None,
    stop_loss: float,
    take_profit: float,
    pnl_usd: float,
    signal_reason: str = "",
) -> None:
    """Append one closed trade to CLAUDE.md.

    Called after every trade close / SL hit.
    """
    ts = datetime.now(tz=UTC).strftime("%H:%M")
    rr = _compute_rr(direction, entry_price, exit_price, stop_loss)
    result = "WIN" if pnl_usd > 0 else ("LOSS" if pnl_usd < 0 else "BE")

    exit_str = f"{exit_price:.2f}" if exit_price is not None else "open"
    row = (
        f"| {ts} | {symbol} | {direction} | {entry_price:.2f} | "
        f"{exit_str} | "
        f"{stop_loss:.2f} | {take_profit:.2f} | "
        f"{pnl_usd:+.2f} | {rr:.2f} | {result} | {signal_reason[:40]} |\n"
    )

    _append_trade_row(Path(root_path), row)
    logger.info("memory_layer: wrote trade %s %s pnl=%.2f", symbol, result, pnl_usd)


def write_daily_summary(
    root_path: Path | str,
    *,
    date: str | None = None,
    total_trades: int,
    wins: int,
    total_pnl_usd: float,
    avg_rr: float,
    max_single_loss_usd: float,
    kill_switch_triggered: bool,
) -> None:
    """Append one day's summary row to CLAUDE.md.

    Called once per day at EOD or when kill switch fires.
    """
    date = date or datetime.now(tz=UTC).date().isoformat()
    wr = wins / total_trades if total_trades > 0 else 0.0
    ks = "YES" if kill_switch_triggered else "no"

    row = (
        f"| {date} | {total_trades} | {wins} | {wr:.0%} | "
        f"{total_pnl_usd:+.2f} | {avg_rr:.2f} | {max_single_loss_usd:.2f} | {ks} |\n"
    )

    _append_daily_row(Path(root_path), row)
    logger.info(
        "memory_layer: daily summary date=%s trades=%d wins=%d pnl=%.2f ks=%s",
        date, total_trades, wins, total_pnl_usd, ks,
    )


# ---------------------------------------------------------------------------
# Read function for DECISION slot context
# ---------------------------------------------------------------------------

def read_memory_context(root_path: Path | str, n_days: int = N_CONTEXT_DAYS) -> str:
    """Return a compact context block from the last `n_days` of CLAUDE.md.

    Designed to fit within the 300-token input budget of the DECISION slot.
    Returns empty string if CLAUDE.md doesn't exist yet.
    """
    path = _claude_md_path(root_path)
    if not path.exists():
        return ""

    lines = path.read_text(encoding="utf-8").splitlines()
    # Collect only trade/summary rows from the last n_days sessions
    cutoff_prefix = f"## Session {_oldest_date(n_days)}"
    collecting = False
    result_lines: list[str] = []
    for line in lines:
        if line.startswith("## Session"):
            collecting = line >= cutoff_prefix
        if collecting:
            result_lines.append(line)

    # Cap at ~1200 chars ≈ 300 tokens (4 chars/token).  Take the LAST lines so
    # the most recent trades are always included within budget.
    joined = "\n".join(result_lines)
    if len(joined) > 1200:
        joined = joined[-1200:]
        # Trim to a clean line boundary
        first_newline = joined.find("\n")
        if first_newline != -1:
            joined = joined[first_newline + 1:]
    return joined


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _oldest_date(n_days: int) -> str:
    from datetime import timedelta
    return (datetime.now(tz=UTC).date() - timedelta(days=n_days)).isoformat()


def _compute_rr(direction: str, entry: float, exit_price: float | None, sl: float) -> float:
    if exit_price is None or entry == sl:
        return 0.0
    gain = exit_price - entry if direction == "BUY" else entry - exit_price
    risk = abs(entry - sl)
    if risk <= 0:
        return 0.0
    return round(gain / risk, 2)


def _ensure_file(path: Path) -> None:
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_HEADER + "\n" + _today_section_header(), encoding="utf-8")


def _append_trade_row(root: Path, row: str) -> None:
    path = _claude_md_path(root)
    _ensure_file(path)
    content = path.read_text(encoding="utf-8")

    # Find or create today's section → Trades sub-section
    today_header = _today_section_header().strip()
    if today_header not in content:
        content += f"\n{today_header}\n\n{_SECTION_TRADES}{_TRADE_HEADER}{row}"
    elif _SECTION_TRADES not in content.split(today_header, 1)[-1].split("## Session")[0]:
        # Section exists but no Trades sub-section yet
        content = content.replace(
            today_header,
            f"{today_header}\n\n{_SECTION_TRADES}{_TRADE_HEADER}{row}",
        )
    else:
        # Find the last trade row under today's section and append after it
        parts = content.split(today_header, 1)
        section = parts[1]
        trades_split = section.split(_SECTION_TRADES, 1)
        if len(trades_split) > 1:
            # Insert before the next ## section or end of string
            rest = trades_split[1]
            next_section = rest.find("\n## ")
            if next_section == -1:
                trades_split[1] = rest + row
            else:
                trades_split[1] = rest[:next_section] + row + rest[next_section:]
            section = _SECTION_TRADES.join(trades_split)
        parts[1] = section
        content = today_header.join(parts)

    path.write_text(content, encoding="utf-8")


def _append_daily_row(root: Path, row: str) -> None:
    path = _claude_md_path(root)
    _ensure_file(path)
    content = path.read_text(encoding="utf-8")

    if _SECTION_DAILY not in content:
        content += f"\n{_SECTION_DAILY}{_DAILY_HEADER}{row}"
    else:
        # Append to existing daily section
        parts = content.split(_SECTION_DAILY, 1)
        parts[1] = parts[1].rstrip("\n") + "\n" + row
        content = _SECTION_DAILY.join(parts)

    path.write_text(content, encoding="utf-8")
