"""Bounded market-universe helpers for multi-symbol opportunity scans."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class MarketUniverseSnapshot:
    configured_universe: tuple[str, ...]
    active_watchlist: tuple[str, ...]
    entry_eligible_symbols: tuple[str, ...]
    disabled_symbols_today: tuple[str, ...]

    def to_dict(self) -> dict[str, list[str]]:
        return {
            "configured_universe": list(self.configured_universe),
            "active_watchlist": list(self.active_watchlist),
            "entry_eligible_symbols": list(self.entry_eligible_symbols),
            "disabled_symbols_today": list(self.disabled_symbols_today),
        }


class MarketUniverseManager:
    """Resolves the configured universe and today's bounded watchlist."""

    def build(
        self,
        *,
        configured_symbols: list[str] | tuple[str, ...],
        allowed_symbols_today: list[str] | tuple[str, ...] | None,
    ) -> MarketUniverseSnapshot:
        configured = self._normalize(configured_symbols)
        allowed_today = self._normalize(allowed_symbols_today or configured)
        if not allowed_today:
            allowed_today = configured
        active_watchlist = tuple(symbol for symbol in configured if symbol in set(allowed_today))
        disabled = tuple(symbol for symbol in configured if symbol not in set(active_watchlist))
        return MarketUniverseSnapshot(
            configured_universe=configured,
            active_watchlist=active_watchlist,
            entry_eligible_symbols=active_watchlist,
            disabled_symbols_today=disabled,
        )

    @staticmethod
    def _normalize(raw_symbols: list[str] | tuple[str, ...]) -> tuple[str, ...]:
        normalized: list[str] = []
        seen: set[str] = set()
        for raw in raw_symbols:
            symbol = str(raw or "").strip().upper()
            if not symbol or symbol in seen:
                continue
            seen.add(symbol)
            normalized.append(symbol)
        return tuple(normalized)


__all__ = ["MarketUniverseManager", "MarketUniverseSnapshot"]
