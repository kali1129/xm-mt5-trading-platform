"""Run a synthetic walk-forward validation session."""

from __future__ import annotations

import argparse
from pathlib import Path

from backtest.walk_forward import WalkForwardValidator
from decision.coordinator import build_coordinator
from market_data.feed import SyntheticMarketDataFeed
from settings.loader import load_settings
from settings.startup_self_check import run_startup_self_check


def main() -> int:
    parser = argparse.ArgumentParser(description="Run walk-forward validation.")
    parser.add_argument("--bars", type=int, default=300)
    parser.add_argument("--window-size", type=int, default=120)
    parser.add_argument("--step-size", type=int, default=60)
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[1]
    settings = load_settings(
        mode="backtest",
        config_dir=repo_root / "config",
        env_file=repo_root / ".env",
    )
    self_check = run_startup_self_check(
        settings,
        news_config_path=settings.root_path / "config" / "news.yaml",
        failover_policy_path=settings.integrations.failover_policy_file,
    )
    if self_check.has_errors:
        raise RuntimeError(self_check.to_text())
    feed = SyntheticMarketDataFeed(
        symbol=settings.broker.symbol,
        timeframe=settings.broker.timeframe,
        seed=settings.app.demo_seed,
    )
    bars = feed.generate(args.bars)
    validator = WalkForwardValidator(
        coordinator_factory=lambda: build_coordinator(settings),
        window_size=args.window_size,
        step_size=args.step_size,
    )
    result = validator.run(bars)
    print(
        {
            "windows": result.windows,
            "average_final_equity": round(result.average_final_equity, 2),
        }
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
