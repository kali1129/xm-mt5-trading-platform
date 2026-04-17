"""MetaTrader 5 broker adapter."""

from __future__ import annotations

from typing import Any

from brokers.base import Broker
from common.clock import utc_now
from common.enums import OrderStatus, SignalAction
from common.models import AccountSnapshot, ExecutionReport, TradeIntent
from settings.models import BrokerSettings, ExecutionSettings


class MT5Broker(Broker):
    """Live broker adapter backed by the MetaTrader5 Python package."""

    def __init__(self, broker_settings: BrokerSettings, execution_settings: ExecutionSettings) -> None:
        self.broker_settings = broker_settings
        self.execution_settings = execution_settings
        self._connected = False
        self._day_start_equity: float | None = None
        self._peak_equity: float | None = None

    def _mt5(self) -> Any:
        try:
            import MetaTrader5 as mt5  # type: ignore[import-not-found]
        except ImportError as exc:  # pragma: no cover - depends on local installation
            raise RuntimeError("MetaTrader5 package is not installed.") from exc
        return mt5

    def connect(self) -> None:
        mt5 = self._mt5()
        initialized = (
            mt5.initialize(path=self.broker_settings.mt5_path)
            if self.broker_settings.mt5_path
            else mt5.initialize()
        )
        if not initialized:
            raise RuntimeError(f"Failed to initialize MT5: {mt5.last_error()}")

        if self.broker_settings.login and self.broker_settings.password and self.broker_settings.server:
            authorized = mt5.login(
                login=int(self.broker_settings.login),
                password=self.broker_settings.password,
                server=self.broker_settings.server,
            )
            if not authorized:
                raise RuntimeError(f"Failed to log into MT5: {mt5.last_error()}")

        self._connected = True

    def shutdown(self) -> None:
        if self._connected:
            self._mt5().shutdown()
            self._connected = False

    def get_account_snapshot(self, symbol: str, mark_price: float | None = None) -> AccountSnapshot:
        del mark_price
        mt5 = self._mt5()
        account = mt5.account_info()
        if account is None:
            raise RuntimeError(f"Unable to read MT5 account info: {mt5.last_error()}")

        positions = mt5.positions_get(symbol=symbol) or []
        equity = float(account.equity)
        if self._day_start_equity is None:
            self._day_start_equity = equity
        self._peak_equity = equity if self._peak_equity is None else max(self._peak_equity, equity)
        open_positions_by_symbol = {symbol: len(positions)} if positions else {}
        symbol_exposure_units = (
            {symbol: int(round(sum(float(position.volume) for position in positions) * 100000))}
            if positions
            else {}
        )

        return AccountSnapshot(
            balance=float(account.balance),
            equity=equity,
            free_margin=float(account.margin_free),
            day_start_equity=self._day_start_equity,
            open_positions=len(positions),
            peak_equity=self._peak_equity,
            open_positions_by_symbol=open_positions_by_symbol,
            symbol_exposure_units=symbol_exposure_units,
        )

    def place_order(self, intent: TradeIntent) -> ExecutionReport:
        if self.execution_settings.dry_run:
            return ExecutionReport(
                status=OrderStatus.SIMULATED,
                trace_id=intent.trace_id,
                timestamp=utc_now(),
                message="Dry-run enabled; live MT5 order skipped.",
                fill_price=intent.entry_price,
            )

        mt5 = self._mt5()
        tick = mt5.symbol_info_tick(intent.symbol)
        if tick is None:
            return ExecutionReport(
                status=OrderStatus.ERROR,
                trace_id=intent.trace_id,
                timestamp=utc_now(),
                message=f"Unable to retrieve tick for {intent.symbol}.",
            )

        order_type = mt5.ORDER_TYPE_BUY if intent.action == SignalAction.BUY else mt5.ORDER_TYPE_SELL
        price = float(tick.ask if intent.action == SignalAction.BUY else tick.bid)
        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": intent.symbol,
            "volume": intent.lots if intent.lots is not None else intent.units / 100000.0,
            "type": order_type,
            "price": price,
            "sl": intent.stop_loss,
            "tp": intent.take_profit,
            "deviation": self.broker_settings.max_deviation_points,
            "magic": self.broker_settings.magic_number,
            "comment": f"{self.execution_settings.comment_prefix}:{intent.trace_id[:8]}",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }
        result = mt5.order_send(request)
        if result is None:
            return ExecutionReport(
                status=OrderStatus.ERROR,
                trace_id=intent.trace_id,
                timestamp=utc_now(),
                message=f"MT5 order_send returned None: {mt5.last_error()}",
            )

        status = (
            OrderStatus.FILLED
            if result.retcode in {mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_DONE_PARTIAL}
            else OrderStatus.REJECTED
        )
        return ExecutionReport(
            status=status,
            trace_id=intent.trace_id,
            timestamp=utc_now(),
            message=str(result.comment),
            broker_order_id=str(getattr(result, "order", "")) or None,
            fill_price=price,
        )
