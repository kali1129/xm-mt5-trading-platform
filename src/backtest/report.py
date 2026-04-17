"""Report generation for backtest and walk-forward runs."""

from __future__ import annotations

import csv
import json
import math
from pathlib import Path
from typing import Any

from backtest.engine import BacktestRunResult
from backtest.walk_forward import WalkForwardResult


def _json_default(value: Any) -> Any:
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if hasattr(value, "value"):
        return value.value
    raise TypeError(f"Object of type {type(value)!r} is not JSON serializable")


def _sanitize_for_json(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _sanitize_for_json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_sanitize_for_json(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


class BacktestReportWriter:
    """Writes professional HTML/JSON summaries and data exports."""

    def __init__(self, output_dir: Path) -> None:
        self.output_dir = output_dir
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def _write_json(self, path: Path, payload: dict[str, Any]) -> None:
        path.write_text(
            json.dumps(
                _sanitize_for_json(payload),
                indent=2,
                sort_keys=True,
                default=_json_default,
            ),
            encoding="utf-8",
        )

    def _write_csv(self, path: Path, rows: list[dict[str, Any]]) -> None:
        if not rows:
            path.write_text("", encoding="utf-8")
            return
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)

    def _render_summary_html(
        self,
        result: BacktestRunResult,
        *,
        walk_forward: WalkForwardResult | None = None,
    ) -> str:
        metrics = result.metrics
        session_rows = "\n".join(
            f"<tr><td>{session}</td><td>{stat.trades}</td><td>{stat.wins}</td><td>{stat.losses}</td><td>{stat.win_rate:.2%}</td><td>{stat.net_pnl:.2f}</td></tr>"
            for session, stat in sorted(metrics.session_stats.items())
        ) or "<tr><td colspan='6'>No trades</td></tr>"
        month_rows = "\n".join(
            f"<tr><td>{month}</td><td>{value:.2%}</td></tr>"
            for month, value in sorted(metrics.return_by_month.items())
        ) or "<tr><td colspan='2'>No monthly returns</td></tr>"
        failure_rows = "\n".join(
            f"<tr><td>{reason}</td><td>{count}</td></tr>"
            for reason, count in sorted(result.failure_reason_counts.items())
        ) or "<tr><td colspan='2'>No blocked decisions</td></tr>"
        parameter_rows = "\n".join(
            f"<tr><td>{key}</td><td>{value}</td></tr>"
            for key, value in sorted(result.parameter_group.items())
        )
        walk_rows = ""
        if walk_forward is not None:
            walk_rows = "\n".join(
                f"<tr><td>{window.index}</td><td>{window.train_result.summary.final_equity:.2f}</td><td>{window.test_result.summary.final_equity:.2f}</td><td>{window.test_result.metrics.total_trades}</td></tr>"
                for window in walk_forward.window_results
            ) or "<tr><td colspan='4'>No walk-forward windows</td></tr>"

        return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Backtest Report</title>
  <style>
    body {{ font-family: "Segoe UI", Tahoma, sans-serif; margin: 24px; color: #18202a; background: #f6f8fb; }}
    .grid {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; margin-bottom: 24px; }}
    .card {{ background: #ffffff; border: 1px solid #d6dde8; border-radius: 12px; padding: 16px; box-shadow: 0 4px 18px rgba(12, 23, 38, 0.05); }}
    h1, h2 {{ margin-top: 0; color: #102033; }}
    table {{ width: 100%; border-collapse: collapse; background: #ffffff; }}
    th, td {{ text-align: left; padding: 10px 12px; border-bottom: 1px solid #e4eaf2; }}
    th {{ background: #edf3fa; font-weight: 600; }}
    .section {{ margin-bottom: 24px; }}
    .muted {{ color: #5d6b7b; }}
  </style>
</head>
<body>
  <h1>Backtest Report</h1>
  <p class="muted">{result.symbol} {result.timeframe} | {result.start.isoformat() if result.start else "n/a"} to {result.end.isoformat() if result.end else "n/a"}</p>

  <div class="grid">
    <div class="card"><h2>Trades</h2><p>Total trades: <strong>{metrics.total_trades}</strong><br/>Win rate: <strong>{metrics.win_rate:.2%}</strong><br/>Expectancy: <strong>{metrics.expectancy:.2f}</strong></p></div>
    <div class="card"><h2>Profitability</h2><p>Profit factor: <strong>{metrics.profit_factor:.2f}</strong><br/>Average win: <strong>{metrics.average_win:.2f}</strong><br/>Average loss: <strong>{metrics.average_loss:.2f}</strong></p></div>
    <div class="card"><h2>Risk</h2><p>Max drawdown: <strong>{metrics.maximum_drawdown_pct:.2%}</strong><br/>Max consecutive losses: <strong>{metrics.max_consecutive_losses}</strong><br/>Final equity: <strong>{result.summary.final_equity:.2f}</strong></p></div>
  </div>

  <div class="section">
    <h2>Parameters</h2>
    <table><tbody>{parameter_rows}</tbody></table>
  </div>

  <div class="section">
    <h2>Monthly Returns</h2>
    <table><thead><tr><th>Month</th><th>Return</th></tr></thead><tbody>{month_rows}</tbody></table>
  </div>

  <div class="section">
    <h2>Session Stats</h2>
    <table><thead><tr><th>Session</th><th>Trades</th><th>Wins</th><th>Losses</th><th>Win Rate</th><th>Net PnL</th></tr></thead><tbody>{session_rows}</tbody></table>
  </div>

  <div class="section">
    <h2>Failure Reasons</h2>
    <table><thead><tr><th>Reason</th><th>Count</th></tr></thead><tbody>{failure_rows}</tbody></table>
  </div>

  <div class="section">
    <h2>Exposure</h2>
    <table><tbody>
      <tr><td>Time in market</td><td>{metrics.exposure.time_in_market_pct:.2%}</td></tr>
      <tr><td>Average open positions</td><td>{metrics.exposure.average_open_positions:.2f}</td></tr>
      <tr><td>Max open positions</td><td>{metrics.exposure.max_open_positions}</td></tr>
      <tr><td>Average exposure units</td><td>{metrics.exposure.average_exposure_units:.2f}</td></tr>
    </tbody></table>
  </div>

  {"<div class='section'><h2>Walk-Forward</h2><table><thead><tr><th>Window</th><th>Train Equity</th><th>Test Equity</th><th>Test Trades</th></tr></thead><tbody>" + walk_rows + "</tbody></table></div>" if walk_forward is not None else ""}
</body>
</html>"""

    def write(
        self,
        result: BacktestRunResult,
        *,
        walk_forward: WalkForwardResult | None = None,
    ) -> dict[str, Path]:
        summary_json = self.output_dir / "summary.json"
        summary_html = self.output_dir / "summary.html"
        trade_log_csv = self.output_dir / "trade_log.csv"
        equity_curve_csv = self.output_dir / "equity_curve.csv"

        self._write_json(summary_json, result.to_dict())
        summary_html.write_text(self._render_summary_html(result, walk_forward=walk_forward), encoding="utf-8")
        self._write_csv(trade_log_csv, [trade.to_dict() for trade in result.trade_log])
        self._write_csv(equity_curve_csv, [point.to_dict() for point in result.equity_curve])

        outputs = {
            "summary_json": summary_json,
            "summary_html": summary_html,
            "trade_log_csv": trade_log_csv,
            "equity_curve_csv": equity_curve_csv,
        }
        if walk_forward is not None:
            walk_json = self.output_dir / "walk_forward.json"
            self._write_json(walk_json, walk_forward.to_dict())
            outputs["walk_forward_json"] = walk_json
        return outputs
