"""Robust file-based MT5 bridge connector for the XM execution EA."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import json
import logging
import math
import os
from pathlib import Path
import time
from typing import Any, Callable

from brokers.base import Broker
from common.clock import utc_now
from common.enums import OrderStatus, SignalAction
from common.models import (
    AccountSnapshot,
    ClosedTradeEvent,
    ExecutionReport,
    MarketBar,
    TradeIntent,
    TradePerformanceSummary,
)
from decision.decision_contract import (
    BridgeAction,
    ConfidenceInfo,
    ContractValidationError,
    DecisionMessage,
    ExecutionResultMessage,
    ExecutionStatus,
    StateMessage,
    build_message_id,
)
from execution.reconciliation import BridgeReconciliationStore


class BridgeTimeoutError(TimeoutError):
    """Raised when the EA does not produce an execution result in time."""


class BridgeStateUnavailableError(RuntimeError):
    """Raised when no fresh EA state payload is available."""


@dataclass(slots=True)
class BridgePaths:
    """Local bridge directories."""

    inbound_dir: Path
    outbound_dir: Path


class MT5ExecutionBridge(Broker):
    """Broker-like adapter that exchanges JSON messages with the MT5 EA."""

    def __init__(
        self,
        inbound_dir: Path,
        outbound_dir: Path,
        reconciliation: BridgeReconciliationStore,
        *,
        state_max_age_seconds: int = 15,
        decision_timeout_seconds: int = 15,
        result_poll_interval_seconds: float = 0.25,
        file_settle_seconds: float = 0.25,
        mt5_path: str | None = None,
        contract_size_by_symbol: dict[str, int] | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self.paths = BridgePaths(inbound_dir=inbound_dir, outbound_dir=outbound_dir)
        self.reconciliation = reconciliation
        self.state_max_age_seconds = state_max_age_seconds
        self.decision_timeout_seconds = decision_timeout_seconds
        self.result_poll_interval_seconds = result_poll_interval_seconds
        self.file_settle_seconds = file_settle_seconds
        self.mt5_path = mt5_path
        self.logger = logger or logging.getLogger("xm_bot.mt5_bridge")
        self.contract_size_by_symbol = {
            str(key).upper(): int(value)
            for key, value in (contract_size_by_symbol or {}).items()
        }
        self._day_start_equity: float | None = None
        self._peak_equity: float | None = None
        self._last_state: StateMessage | None = None
        self._mt5_history_warning_emitted = False

    def connect(self) -> None:
        self.paths.inbound_dir.mkdir(parents=True, exist_ok=True)
        self.paths.outbound_dir.mkdir(parents=True, exist_ok=True)
        self._cleanup_inbound_decision_backlog()

    def shutdown(self) -> None:
        return None

    def _load_mt5_module(self) -> Any | None:
        try:
            import MetaTrader5 as mt5  # type: ignore[import-not-found]
        except ImportError:
            return None
        return mt5

    def _with_mt5(self, operation: Callable[[Any], Any]) -> Any | None:
        mt5 = self._load_mt5_module()
        if mt5 is None:
            return None
        initialized = mt5.initialize(path=self.mt5_path) if self.mt5_path else mt5.initialize()
        if not initialized:
            if not self._mt5_history_warning_emitted:
                self.logger.warning("MT5 history access unavailable: %s", mt5.last_error())
                self._mt5_history_warning_emitted = True
            return None
        try:
            return operation(mt5)
        finally:
            mt5.shutdown()

    @staticmethod
    def _close_trade_scope(symbol: str) -> str:
        return f"closed-trade:{symbol.upper()}"

    @staticmethod
    def _deal_timestamp(mt5_deal: Any) -> datetime:
        time_msc = int(getattr(mt5_deal, "time_msc", 0) or 0)
        if time_msc > 0:
            return datetime.fromtimestamp(time_msc / 1000.0, tz=UTC)
        raw_time = int(getattr(mt5_deal, "time", 0) or 0)
        return datetime.fromtimestamp(raw_time, tz=UTC)

    @staticmethod
    def _position_side_from_exit_deal(mt5: Any, deal_type: int) -> str:
        buy = int(getattr(mt5, "DEAL_TYPE_BUY", 0))
        sell = int(getattr(mt5, "DEAL_TYPE_SELL", 1))
        if int(deal_type) == sell:
            return "BUY"
        if int(deal_type) == buy:
            return "SELL"
        return "UNKNOWN"

    @staticmethod
    def _exit_deal_reason(mt5: Any, entry: int) -> str:
        out_value = int(getattr(mt5, "DEAL_ENTRY_OUT", 1))
        out_by_value = int(getattr(mt5, "DEAL_ENTRY_OUT_BY", 3))
        if int(entry) == out_by_value:
            return "OUT_BY"
        if int(entry) == out_value:
            return "OUT"
        return "UNKNOWN"

    def _load_exit_deals(
        self,
        *,
        symbol: str | None,
        since: datetime,
        until: datetime,
    ) -> list[Any]:
        def _operation(mt5: Any) -> list[Any]:
            history = mt5.history_deals_get(since, until)
            if history is None:
                return []
            out_value = int(getattr(mt5, "DEAL_ENTRY_OUT", 1))
            out_by_value = int(getattr(mt5, "DEAL_ENTRY_OUT_BY", 3))
            items: list[Any] = []
            for deal in history:
                if symbol and str(getattr(deal, "symbol", "")).upper() != symbol.upper():
                    continue
                entry = int(getattr(deal, "entry", -1))
                if entry not in {out_value, out_by_value}:
                    continue
                items.append(deal)
            return items

        result = self._with_mt5(_operation)
        return list(result or [])

    def _settled_files(self, directory: Path, pattern: str) -> list[Path]:
        now = time.time()
        candidates = [
            path
            for path in directory.glob(pattern)
            if path.is_file() and (now - path.stat().st_mtime) >= self.file_settle_seconds
        ]
        return sorted(candidates, key=lambda item: item.stat().st_mtime, reverse=True)

    def _archive_outbound_message(self, path: Path, *, category: str) -> bool:
        archive_dir = self.paths.outbound_dir / "_archive" / category
        archive_dir.mkdir(parents=True, exist_ok=True)
        target = archive_dir / path.name
        if target.exists():
            suffix = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
            target = archive_dir / f"{path.stem}_{suffix}{path.suffix}"
        try:
            os.replace(path, target)
        except OSError as exc:
            self.logger.debug("Unable to archive outbound message %s: %s", path, exc)
            return False
        return True

    def _archive_inbound_message(self, path: Path, *, category: str) -> bool:
        archive_dir = self.paths.inbound_dir / "_archive" / category
        archive_dir.mkdir(parents=True, exist_ok=True)
        target = archive_dir / path.name
        if target.exists():
            suffix = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
            target = archive_dir / f"{path.stem}_{suffix}{path.suffix}"
        try:
            os.replace(path, target)
        except OSError as exc:
            self.logger.debug("Unable to archive inbound message %s: %s", path, exc)
            return False
        return True

    @staticmethod
    def _message_id_from_file_name(path: Path, *, prefix: str) -> str | None:
        if not path.name.startswith(prefix):
            return None
        return path.stem[len(prefix) :]

    def _archive_inbound_decision_files(self, decision_id: str, *, category: str) -> int:
        archived = 0
        for path in self._settled_files(self.paths.inbound_dir, "decision_*.json"):
            decision = self._load_message(path, DecisionMessage.from_json)
            if decision is None:
                if path.exists():
                    self._archive_inbound_message(path, category="invalid_decision")
                continue
            if decision.decision_id != decision_id:
                continue
            if not path.exists():
                continue
            if self._archive_inbound_message(path, category=category):
                archived += 1
        return archived

    def _cleanup_inbound_decision_backlog(self) -> dict[str, int]:
        archived_processed = 0
        archived_stale = 0
        archived_invalid = 0
        stale_reference = utc_now() - timedelta(seconds=max(self.decision_timeout_seconds * 2, 60))
        for path in self._settled_files(self.paths.inbound_dir, "decision_*.json"):
            decision = self._load_message(path, DecisionMessage.from_json)
            if decision is None:
                if path.exists():
                    if self._archive_inbound_message(path, category="invalid_decision"):
                        archived_invalid += 1
                continue
            if self.reconciliation.get_result_for_decision(decision.decision_id) is not None:
                if path.exists():
                    if self._archive_inbound_message(path, category="processed_decision"):
                        archived_processed += 1
                continue
            if decision.is_stale(as_of=stale_reference):
                if path.exists():
                    if self._archive_inbound_message(path, category="stale_decision"):
                        archived_stale += 1
        return {
            "archived_processed_decisions": archived_processed,
            "archived_stale_decisions": archived_stale,
            "archived_invalid_decisions": archived_invalid,
        }

    def cleanup_bridge_backlog(
        self,
        *,
        older_than_seconds: float | None = None,
        max_execution_files: int | None = None,
    ) -> dict[str, int]:
        summary = self._cleanup_inbound_decision_backlog()
        summary.update(
            self._cleanup_outbound_execution_backlog(
                older_than_seconds=older_than_seconds,
                max_files=max_execution_files,
            )
        )
        return summary

    def _cleanup_outbound_execution_backlog(
        self,
        *,
        older_than_seconds: float | None = None,
        max_files: int | None = None,
    ) -> dict[str, int]:
        archived_processed = 0
        archived_invalid = 0
        imported_results = 0
        processed_files = 0
        threshold = float(older_than_seconds or max(self.decision_timeout_seconds * 4, 60))
        now = time.time()
        for path in reversed(self._settled_files(self.paths.outbound_dir, "execution_*.json")):
            if max_files is not None and processed_files >= max_files:
                break
            if (now - path.stat().st_mtime) < threshold:
                break
            processed_files += 1
            message_id = self._message_id_from_file_name(path, prefix="execution_")
            if message_id and self.reconciliation.has_result_message(message_id):
                if path.exists():
                    if self._archive_outbound_message(path, category="processed_execution"):
                        archived_processed += 1
                continue
            result = self._load_message(path, ExecutionResultMessage.from_json)
            if result is None:
                if path.exists():
                    if self._archive_outbound_message(path, category="invalid_execution"):
                        archived_invalid += 1
                continue
            self.reconciliation.record_result(result, file_path=str(path))
            self._archive_inbound_decision_files(result.decision_id, category="processed_decision")
            if path.exists():
                if self._archive_outbound_message(path, category="processed_execution"):
                    imported_results += 1
                    continue
            imported_results += 1
        return {
            "archived_processed_execution": archived_processed,
            "archived_invalid_execution": archived_invalid,
            "imported_execution_results": imported_results,
        }

    def _cleanup_outbound_state_backlog(self) -> None:
        fresh_states: list[tuple[Path, StateMessage]] = []
        for path in self._settled_files(self.paths.outbound_dir, "state_*.json"):
            state = self._load_message(path, StateMessage.from_json)
            if state is None:
                if path.exists():
                    self._archive_outbound_message(path, category="invalid_state")
                continue
            if state.is_stale(self.state_max_age_seconds):
                self.logger.info(
                    "Archiving stale state message %s aged beyond %ss.",
                    state.message_id,
                    self.state_max_age_seconds,
                )
                if path.exists():
                    self._archive_outbound_message(path, category="stale_state")
                continue
            fresh_states.append((path, state))

        for path, state in fresh_states[1:]:
            if not self.reconciliation.has_state(state.message_id):
                continue
            if not path.exists():
                continue
            self._archive_outbound_message(path, category="processed_state")

    def _load_message(
        self,
        path: Path,
        factory: Callable[[str], Any],
    ) -> Any | None:
        try:
            raw = path.read_text(encoding="utf-8")
            return factory(raw)
        except (OSError, json.JSONDecodeError, ContractValidationError, ValueError) as exc:
            self.logger.warning("Skipping invalid bridge message %s: %s", path.name, exc)
            return None

    def probe_terminal(self) -> dict[str, Any]:
        """Optionally probe the local terminal through the MetaTrader5 Python package."""

        try:
            import MetaTrader5 as mt5  # type: ignore[import-not-found]
        except ImportError:
            return {"probe_available": False, "initialized": False}

        initialized = mt5.initialize(path=self.mt5_path) if self.mt5_path else mt5.initialize()
        if not initialized:
            return {
                "probe_available": True,
                "initialized": False,
                "last_error": mt5.last_error(),
            }

        terminal_info = mt5.terminal_info()
        account_info = mt5.account_info()
        payload = {
            "probe_available": True,
            "initialized": True,
            "terminal": terminal_info._asdict() if terminal_info else None,
            "account": account_info._asdict() if account_info else None,
            "version": mt5.version(),
        }
        mt5.shutdown()
        return payload

    def iter_new_state_messages(self, limit: int | None = None) -> list[StateMessage]:
        """Return fresh state messages not yet recorded in the reconciliation store."""

        self._cleanup_outbound_state_backlog()
        messages: list[StateMessage] = []
        for path in self._settled_files(self.paths.outbound_dir, "state_*.json"):
            state = self._load_message(path, StateMessage.from_json)
            if state is None:
                continue
            if state.is_stale(self.state_max_age_seconds):
                self.logger.warning(
                    "Ignoring stale state message %s aged beyond %ss.",
                    state.message_id,
                    self.state_max_age_seconds,
                )
                continue
            if self.reconciliation.has_state(state.message_id):
                continue
            self.reconciliation.record_state(state, file_path=str(path))
            self._last_state = state
            messages.append(state)
            if limit is not None and len(messages) >= limit:
                break
        return messages

    def receive_latest_state(
        self,
        *,
        accept_processed: bool = True,
        max_age_seconds: int | None = None,
    ) -> StateMessage:
        """Return the latest valid state snapshot from the EA."""

        self._cleanup_outbound_state_backlog()
        effective_max_age = max_age_seconds or self.state_max_age_seconds
        for path in self._settled_files(self.paths.outbound_dir, "state_*.json"):
            state = self._load_message(path, StateMessage.from_json)
            if state is None:
                continue
            if state.is_stale(effective_max_age):
                continue
            if not accept_processed and self.reconciliation.has_state(state.message_id):
                continue
            self.reconciliation.record_state(state, file_path=str(path))
            self._last_state = state
            return state

        if self._last_state is not None and not self._last_state.is_stale(effective_max_age):
            return self._last_state
        raise BridgeStateUnavailableError("No fresh MT5 bridge state message is available.")

    def receive_latest_states_by_symbol(
        self,
        *,
        symbols: list[str] | tuple[str, ...] | None = None,
        accept_processed: bool = True,
        max_age_seconds: int | None = None,
    ) -> dict[str, StateMessage]:
        """Return the freshest state snapshot for each requested symbol."""

        self._cleanup_outbound_state_backlog()
        effective_max_age = max_age_seconds or self.state_max_age_seconds
        symbol_filter = {
            str(item).strip().upper()
            for item in (symbols or [])
            if str(item).strip()
        }
        latest_by_symbol: dict[str, StateMessage] = {}
        for path in self._settled_files(self.paths.outbound_dir, "state_*.json"):
            state = self._load_message(path, StateMessage.from_json)
            if state is None:
                continue
            if state.is_stale(effective_max_age):
                continue
            normalized_symbol = str(state.symbol).upper()
            if symbol_filter and normalized_symbol not in symbol_filter:
                continue
            if not accept_processed and self.reconciliation.has_state(state.message_id):
                continue
            if normalized_symbol in latest_by_symbol:
                continue
            self.reconciliation.record_state(state, file_path=str(path))
            latest_by_symbol[normalized_symbol] = state
        if not symbol_filter:
            return latest_by_symbol
        return {symbol: latest_by_symbol[symbol] for symbol in symbol_filter if symbol in latest_by_symbol}

    def receive_state_for_symbol(
        self,
        symbol: str,
        *,
        accept_processed: bool = True,
        max_age_seconds: int | None = None,
    ) -> StateMessage:
        """Return the freshest state snapshot for one symbol."""

        normalized_symbol = str(symbol).strip().upper()
        latest_by_symbol = self.receive_latest_states_by_symbol(
            symbols=[normalized_symbol],
            accept_processed=accept_processed,
            max_age_seconds=max_age_seconds,
        )
        state = latest_by_symbol.get(normalized_symbol)
        if state is not None:
            self._last_state = state
            return state
        if (
            self._last_state is not None
            and str(self._last_state.symbol).upper() == normalized_symbol
            and not self._last_state.is_stale(max_age_seconds or self.state_max_age_seconds)
        ):
            return self._last_state
        raise BridgeStateUnavailableError(
            f"No fresh MT5 bridge state message is available for symbol {normalized_symbol}."
        )

    def state_to_market_bars(self, state: StateMessage) -> list[MarketBar]:
        """Convert a bridge state snapshot into normalized bars."""

        return [
            MarketBar(
                symbol=state.symbol,
                timeframe=state.timeframe,
                timestamp=bar.timestamp,
                open=bar.open,
                high=bar.high,
                low=bar.low,
                close=bar.close,
                volume=bar.volume,
                spread_points=int(round(state.spread)),
            )
            for bar in state.recent_bars
        ]

    def _contract_size_for(self, symbol: str) -> int:
        normalized = symbol.upper()
        if normalized in self.contract_size_by_symbol:
            return max(1, int(self.contract_size_by_symbol[normalized]))
        if "DEFAULT" in self.contract_size_by_symbol:
            return max(1, int(self.contract_size_by_symbol["DEFAULT"]))
        return 100000

    def _volume_to_units(self, symbol: str, volume: float) -> int:
        raw_units = float(volume) * self._contract_size_for(symbol)
        if raw_units <= 0.0:
            return 0
        return max(1, int(math.ceil(raw_units - 1e-12)))

    def get_account_snapshot(self, symbol: str, mark_price: float | None = None) -> AccountSnapshot:
        del mark_price
        state = self.receive_state_for_symbol(symbol, accept_processed=True)
        if self._day_start_equity is None:
            self._day_start_equity = state.equity
        self._peak_equity = state.equity if self._peak_equity is None else max(self._peak_equity, state.equity)
        open_positions_by_symbol: dict[str, int] = {}
        symbol_exposure_units: dict[str, int] = {}
        for position in state.open_positions:
            open_positions_by_symbol[position.symbol] = open_positions_by_symbol.get(position.symbol, 0) + 1
            symbol_exposure_units[position.symbol] = (
                symbol_exposure_units.get(position.symbol, 0)
                + self._volume_to_units(position.symbol, position.volume)
            )
        return AccountSnapshot(
            balance=state.balance,
            equity=state.equity,
            free_margin=state.free_margin,
            day_start_equity=self._day_start_equity,
            open_positions=len(state.open_positions),
            peak_equity=self._peak_equity,
            open_positions_by_symbol=open_positions_by_symbol,
            symbol_exposure_units=symbol_exposure_units,
        )

    def publish_decision(self, decision: DecisionMessage) -> Path:
        """Persist one bounded decision for the EA to consume."""

        self._cleanup_inbound_decision_backlog()
        if self.reconciliation.has_decision(decision.decision_id):
            target = self.paths.inbound_dir / f"decision_{decision.message_id}.json"
            self.logger.info("Decision %s already published; reusing existing record.", decision.decision_id)
            return target

        target = self.paths.inbound_dir / f"decision_{decision.message_id}.json"
        temporary = target.with_suffix(".json.tmp")
        temporary.write_text(decision.to_json(), encoding="utf-8")
        os.replace(temporary, target)
        self.reconciliation.record_decision(decision, file_path=str(target))
        return target

    def publish_bounded_decision(
        self,
        *,
        symbol: str,
        timeframe: str,
        action: BridgeAction,
        stop_loss: float | None,
        take_profit: float | None,
        risk_pct: float,
        reason_codes: list[str],
        valid_for_seconds: int,
        state_message_id: str | None,
        confidence_score: float,
        confidence_source: str,
        confidence_notes: list[str] | None = None,
        decision_id: str | None = None,
    ) -> DecisionMessage:
        """Create and publish a decision object using the bridge contract."""

        decision = DecisionMessage(
            decision_id=decision_id or build_message_id("decision"),
            symbol=symbol,
            timeframe=timeframe,
            action=action,
            stop_loss=stop_loss,
            take_profit=take_profit,
            risk_pct=risk_pct,
            reason_codes=reason_codes,
            confidence_info=ConfidenceInfo(
                score=confidence_score,
                source=confidence_source,
                notes=list(confidence_notes or []),
            ),
            valid_for_seconds=valid_for_seconds,
            state_message_id=state_message_id,
        )
        self.publish_decision(decision)
        return decision

    def await_execution_result(
        self,
        decision_id: str,
        *,
        timeout_seconds: float | None = None,
        not_before: datetime | None = None,
    ) -> ExecutionResultMessage:
        """Wait until the EA emits an execution result for a decision."""

        existing = self.reconciliation.get_result_for_decision(decision_id)
        if existing is not None:
            self._archive_inbound_decision_files(decision_id, category="processed_decision")
            return existing

        cutoff_epoch = not_before.timestamp() if not_before is not None else None
        deadline = time.monotonic() + float(timeout_seconds or self.decision_timeout_seconds)
        while time.monotonic() <= deadline:
            existing = self.reconciliation.get_result_for_decision(decision_id)
            if existing is not None:
                self._archive_inbound_decision_files(decision_id, category="processed_decision")
                return existing
            for path in self._settled_files(self.paths.outbound_dir, "execution_*.json"):
                if cutoff_epoch is not None and path.stat().st_mtime < cutoff_epoch:
                    break
                message_id = self._message_id_from_file_name(path, prefix="execution_")
                if message_id and self.reconciliation.has_result_message(message_id):
                    if path.exists():
                        self._archive_outbound_message(path, category="processed_execution")
                    continue
                result = self._load_message(path, ExecutionResultMessage.from_json)
                if result is None:
                    if path.exists():
                        self._archive_outbound_message(path, category="invalid_execution")
                    continue
                if not self.reconciliation.has_result_message(result.message_id):
                    self.reconciliation.record_result(result, file_path=str(path))
                self._archive_inbound_decision_files(result.decision_id, category="processed_decision")
                if path.exists():
                    self._archive_outbound_message(path, category="processed_execution")
                if result.decision_id == decision_id:
                    return result
            time.sleep(self.result_poll_interval_seconds)
        raise BridgeTimeoutError(f"Timed out waiting for execution result for {decision_id}.")

    def _estimate_risk_pct(self, intent: TradeIntent, equity: float) -> float:
        if intent.risk_pct is not None:
            return max(0.0, min(1.0, intent.risk_pct))
        stop_distance = abs(intent.entry_price - intent.stop_loss)
        if stop_distance <= 0 or equity <= 0:
            return 0.0
        approximate_risk = stop_distance * intent.units
        return max(0.0, min(1.0, approximate_risk / equity))

    def poll_closed_trade_events(
        self,
        *,
        symbol: str,
        timeframe: str | None = None,
        lookback_days: int = 30,
        limit: int = 20,
    ) -> list[ClosedTradeEvent]:
        watermark = self.reconciliation.get_runtime_watermark(self._close_trade_scope(symbol))
        if watermark is None:
            replay_window = min(max(self.decision_timeout_seconds * 4, 300), 1800)
            watermark_timestamp = max(
                utc_now() - timedelta(days=lookback_days),
                utc_now() - timedelta(seconds=replay_window),
            )
        else:
            watermark_timestamp = watermark[0]
        watermark_metadata = watermark[1] if watermark is not None else {}
        watermark_ticket = int(watermark_metadata.get("deal_ticket", 0) or 0)
        since = watermark_timestamp - timedelta(minutes=5)
        until = utc_now() + timedelta(seconds=5)
        deals = self._load_exit_deals(symbol=symbol, since=since, until=until)
        mt5 = self._load_mt5_module()
        if mt5 is None:
            return []

        events: list[ClosedTradeEvent] = []
        sorted_deals = sorted(
            deals,
            key=lambda item: (self._deal_timestamp(item), int(getattr(item, "ticket", 0) or 0)),
        )
        for deal in sorted_deals:
            closed_at = self._deal_timestamp(deal)
            deal_ticket = int(getattr(deal, "ticket", 0) or 0)
            if closed_at < watermark_timestamp:
                continue
            if closed_at == watermark_timestamp and deal_ticket <= watermark_ticket:
                continue
            profit = float(getattr(deal, "profit", 0.0) or 0.0)
            commission = float(getattr(deal, "commission", 0.0) or 0.0)
            swap = float(getattr(deal, "swap", 0.0) or 0.0)
            fee = float(getattr(deal, "fee", 0.0) or 0.0)
            entry = int(getattr(deal, "entry", -1))
            comment = str(getattr(deal, "comment", "") or "").strip() or None
            decision_ref = None
            if comment and ":" in comment:
                decision_ref = comment.split(":", 1)[-1].strip() or None
            events.append(
                ClosedTradeEvent(
                    deal_id=str(deal_ticket),
                    symbol=str(getattr(deal, "symbol", symbol)),
                    side=self._position_side_from_exit_deal(mt5, int(getattr(deal, "type", -1))),
                    volume=float(getattr(deal, "volume", 0.0) or 0.0),
                    closed_at=closed_at,
                    exit_price=float(getattr(deal, "price", 0.0) or 0.0),
                    net_pnl=profit + commission + swap + fee,
                    gross_pnl=profit,
                    commission=commission,
                    swap=swap,
                    fee=fee,
                    position_id=str(getattr(deal, "position_id", "") or "") or None,
                    order_id=str(getattr(deal, "order", "") or "") or None,
                    comment=comment,
                    reason=self._exit_deal_reason(mt5, entry),
                    timeframe=timeframe,
                    decision_ref=decision_ref,
                )
            )
            if len(events) >= limit:
                break

        if events:
            latest = events[-1]
            self.reconciliation.set_runtime_watermark(
                self._close_trade_scope(symbol),
                watermark_timestamp=latest.closed_at,
                metadata={
                    "symbol": latest.symbol,
                    "timeframe": timeframe,
                    "deal_ticket": latest.deal_id,
                },
            )
        return events

    def get_trade_performance_summary(
        self,
        *,
        symbol: str,
        lookback_days: int = 30,
    ) -> TradePerformanceSummary | None:
        since = utc_now() - timedelta(days=lookback_days)
        until = utc_now() + timedelta(seconds=5)
        deals = self._load_exit_deals(symbol=symbol, since=since, until=until)
        if not deals:
            return TradePerformanceSummary(
                generated_at=utc_now(),
                symbol=symbol,
                closed_trades=0,
                wins=0,
                losses=0,
                win_rate=0.0,
                realized_pnl=0.0,
                last_closed_at=None,
            )

        realized_pnl = 0.0
        wins = 0
        losses = 0
        last_closed_at: datetime | None = None
        for deal in deals:
            net = (
                float(getattr(deal, "profit", 0.0) or 0.0)
                + float(getattr(deal, "commission", 0.0) or 0.0)
                + float(getattr(deal, "swap", 0.0) or 0.0)
                + float(getattr(deal, "fee", 0.0) or 0.0)
            )
            realized_pnl += net
            if net > 0.0:
                wins += 1
            elif net < 0.0:
                losses += 1
            closed_at = self._deal_timestamp(deal)
            if last_closed_at is None or closed_at > last_closed_at:
                last_closed_at = closed_at

        closed_trades = len(deals)
        return TradePerformanceSummary(
            generated_at=utc_now(),
            symbol=symbol,
            closed_trades=closed_trades,
            wins=wins,
            losses=losses,
            win_rate=(wins / closed_trades) if closed_trades else 0.0,
            realized_pnl=realized_pnl,
            last_closed_at=last_closed_at,
        )

    def _result_to_execution_report(
        self,
        result: ExecutionResultMessage,
        trace_id: str,
    ) -> ExecutionReport:
        if result.status in {ExecutionStatus.FILLED, ExecutionStatus.PARTIAL}:
            status = OrderStatus.FILLED
        elif result.status in {
            ExecutionStatus.REJECTED,
            ExecutionStatus.BLOCKED,
            ExecutionStatus.DUPLICATE_IGNORED,
            ExecutionStatus.STALE_REJECTED,
            ExecutionStatus.INVALID_FILL,
            ExecutionStatus.TERMINAL_DISCONNECTED,
        }:
            status = OrderStatus.REJECTED
        else:
            status = OrderStatus.ERROR

        return ExecutionReport(
            status=status,
            trace_id=trace_id,
            timestamp=result.created_at,
            message=result.reason,
            broker_order_id=result.broker_order_id,
            fill_price=result.fill_price,
        )

    def place_order(self, intent: TradeIntent) -> ExecutionReport:
        """Convert a trade intent into a bounded decision and wait for the EA result."""

        try:
            state = self.receive_state_for_symbol(intent.symbol, accept_processed=True)
        except BridgeStateUnavailableError as exc:
            return ExecutionReport(
                status=OrderStatus.ERROR,
                trace_id=intent.trace_id,
                timestamp=utc_now(),
                message=str(exc),
            )

        if intent.action == SignalAction.BUY:
            action = BridgeAction.OPEN_LONG
        elif intent.action == SignalAction.SELL:
            action = BridgeAction.OPEN_SHORT
        else:
            action = BridgeAction.HOLD

        risk_pct = self._estimate_risk_pct(intent, max(state.equity, 1.0))
        decision = DecisionMessage(
            decision_id=intent.decision_id,
            symbol=intent.symbol,
            timeframe=intent.timeframe,
            action=action,
            stop_loss=intent.stop_loss,
            take_profit=intent.take_profit,
            risk_pct=risk_pct,
            reason_codes=["PYTHON_APPROVED", "BRIDGE_EXECUTION"],
            confidence_info=ConfidenceInfo(
                score=1.0,
                source="deterministic_python_engine",
                notes=[intent.comment],
            ),
            valid_for_seconds=self.decision_timeout_seconds,
            state_message_id=state.message_id,
        )

        try:
            self.publish_decision(decision)
            result = self.await_execution_result(
                decision.decision_id,
                not_before=decision.created_at - timedelta(seconds=2),
            )
        except (BridgeTimeoutError, OSError, ContractValidationError) as exc:
            return ExecutionReport(
                status=OrderStatus.ERROR,
                trace_id=intent.trace_id,
                timestamp=utc_now(),
                message=str(exc),
            )

        return self._result_to_execution_report(result, trace_id=intent.trace_id)
