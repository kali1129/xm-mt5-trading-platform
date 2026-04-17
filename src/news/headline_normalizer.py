"""Deterministic normalization for raw news headlines."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
import re
from typing import Any

from common.enums import ImpactLevel
from news.collector import CollectedHeadline


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


@dataclass(frozen=True, slots=True)
class NormalizedHeadline:
    """Structured headline used by downstream ranking and gating."""

    source: str
    headline_id: str
    title: str
    normalized_title: str
    published_at: datetime
    symbols: tuple[str, ...]
    asset_classes: tuple[str, ...]
    macro_themes: tuple[str, ...]
    impact_level: ImpactLevel
    sentiment_label: str
    confidence_info: dict[str, Any] = field(default_factory=dict)
    url: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "published_at", _ensure_utc(self.published_at))

    def is_stale(self, *, as_of: datetime, stale_after_minutes: int) -> bool:
        age_minutes = (_ensure_utc(as_of) - self.published_at).total_seconds() / 60.0
        return age_minutes > stale_after_minutes

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "headline_id": self.headline_id,
            "title": self.title,
            "normalized_title": self.normalized_title,
            "published_at": self.published_at.isoformat(),
            "symbols": list(self.symbols),
            "asset_classes": list(self.asset_classes),
            "macro_themes": list(self.macro_themes),
            "impact_level": self.impact_level.value,
            "sentiment_label": self.sentiment_label,
            "confidence_info": dict(self.confidence_info),
            "url": self.url,
            "metadata": dict(self.metadata),
        }


class HeadlineNormalizer:
    """Normalizes raw headlines into deterministic structured records."""

    def __init__(
        self,
        *,
        symbol_aliases: dict[str, list[str]] | None = None,
        asset_class_by_symbol: dict[str, str] | None = None,
        macro_theme_keywords: dict[str, list[str]] | None = None,
    ) -> None:
        self.symbol_aliases = {
            symbol.upper(): [_slug(alias) for alias in aliases]
            for symbol, aliases in (symbol_aliases or {}).items()
        }
        self.asset_class_by_symbol = {
            symbol.upper(): asset_class.upper()
            for symbol, asset_class in (asset_class_by_symbol or {}).items()
        }
        self.macro_theme_keywords = {
            theme: [_slug(keyword) for keyword in keywords]
            for theme, keywords in (macro_theme_keywords or self._default_macro_theme_keywords()).items()
        }
        self.high_impact_keywords = {
            "cpi",
            "inflation",
            "nfp",
            "nonfarm payrolls",
            "rate decision",
            "fomc",
            "ecb",
            "boj",
            "boe",
            "gdp",
            "employment",
            "pce",
            "tariff",
            "war",
        }
        self.medium_impact_keywords = {
            "pmi",
            "retail sales",
            "consumer confidence",
            "manufacturing",
            "services",
            "minutes",
            "speech",
            "guidance",
            "forecast",
            "downgrade",
            "upgrade",
        }
        self.positive_keywords = {
            "beat",
            "beats",
            "boost",
            "boosts",
            "rise",
            "rises",
            "surge",
            "strong",
            "hawkish",
            "expands",
            "gain",
            "gains",
        }
        self.negative_keywords = {
            "drag",
            "drags",
            "lower",
            "miss",
            "misses",
            "fall",
            "falls",
            "drop",
            "drops",
            "weak",
            "dovish",
            "contracts",
            "cuts",
            "risk-off",
        }

    def _default_macro_theme_keywords(self) -> dict[str, list[str]]:
        return {
            "inflation": ["inflation", "cpi", "pce", "prices"],
            "rates": ["rate", "rates", "fomc", "ecb", "boj", "boe", "hawkish", "dovish"],
            "growth": ["gdp", "pmi", "manufacturing", "services", "recession"],
            "labor": ["employment", "jobs", "nonfarm payrolls", "nfp", "wages"],
            "energy": ["oil", "gas", "opec"],
            "geopolitics": ["war", "sanctions", "tariff", "election", "conflict"],
            "metals": ["gold", "silver", "bullion", "xau", "xag"],
        }

    def _match_symbols(self, normalized_title: str) -> tuple[str, ...]:
        matches: set[str] = set()
        compact = normalized_title.replace(" ", "")
        for symbol, aliases in self.symbol_aliases.items():
            symbol_slug = _slug(symbol)
            if symbol_slug and symbol_slug in normalized_title:
                matches.add(symbol)
                continue
            if symbol.lower() in compact:
                matches.add(symbol)
                continue
            if any(alias and alias in normalized_title for alias in aliases):
                matches.add(symbol)
        return tuple(sorted(matches))

    def _classify_asset_classes(self, symbols: tuple[str, ...]) -> tuple[str, ...]:
        classes = {self.asset_class_by_symbol[symbol] for symbol in symbols if symbol in self.asset_class_by_symbol}
        return tuple(sorted(classes))

    def _classify_macro_themes(self, normalized_title: str) -> tuple[str, ...]:
        matches = {
            theme
            for theme, keywords in self.macro_theme_keywords.items()
            if any(keyword and keyword in normalized_title for keyword in keywords)
        }
        return tuple(sorted(matches))

    def _classify_impact(self, normalized_title: str, macro_themes: tuple[str, ...]) -> ImpactLevel:
        if any(keyword in normalized_title for keyword in self.high_impact_keywords):
            return ImpactLevel.HIGH
        if any(keyword in normalized_title for keyword in self.medium_impact_keywords):
            return ImpactLevel.MEDIUM
        if macro_themes:
            return ImpactLevel.MEDIUM
        return ImpactLevel.LOW

    def _classify_sentiment(self, normalized_title: str) -> str:
        positive = any(keyword in normalized_title for keyword in self.positive_keywords)
        negative = any(keyword in normalized_title for keyword in self.negative_keywords)
        if positive and negative:
            return "mixed"
        if positive:
            return "positive"
        if negative:
            return "negative"
        return "neutral"

    def normalize(self, headline: CollectedHeadline, *, as_of: datetime) -> NormalizedHeadline:
        del as_of
        normalized_title = _slug(headline.title)
        symbols = self._match_symbols(normalized_title)
        macro_themes = self._classify_macro_themes(normalized_title)
        asset_classes = self._classify_asset_classes(symbols)
        impact_level = self._classify_impact(normalized_title, macro_themes)
        sentiment_label = self._classify_sentiment(normalized_title)
        confidence = {
            "source": headline.source,
            "normalization_version": "1.0",
            "symbol_matches": len(symbols),
            "macro_theme_matches": len(macro_themes),
        }
        return NormalizedHeadline(
            source=headline.source,
            headline_id=headline.headline_id,
            title=headline.title,
            normalized_title=normalized_title,
            published_at=headline.published_at,
            symbols=symbols,
            asset_classes=asset_classes,
            macro_themes=macro_themes,
            impact_level=impact_level,
            sentiment_label=sentiment_label,
            confidence_info=confidence,
            url=headline.url,
            metadata=dict(headline.metadata),
        )

    def normalize_many(
        self,
        headlines: list[CollectedHeadline],
        *,
        as_of: datetime,
    ) -> list[NormalizedHeadline]:
        return [self.normalize(headline, as_of=as_of) for headline in headlines]
