from decimal import Decimal, InvalidOperation, ROUND_DOWN
from typing import Optional

from nautilus_trader.config import StrategyConfig
from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.enums import OrderSide, TimeInForce
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.instruments import Instrument
from nautilus_trader.model.objects import Quantity
from nautilus_trader.trading.strategy import Strategy

from .indicators import IndicatorState
from .sizing import resolve_sizing


class BbwRsiCciReversionStrategyConfig(StrategyConfig):
    instrument_id: Optional[InstrumentId] = None
    bar_type: Optional[BarType] = None
    instrument_ids: tuple[InstrumentId, ...] = ()
    bar_types: tuple[BarType, ...] = ()
    bbw_fast_period: int = 10
    bbw_slow_period: int = 14
    bbw_stddev: float = 2.0
    bollinger_period: int = 14
    bollinger_stddev: float = 2.0
    bollinger_ma_type: int = 2
    rsi_period: int = 14
    rsi_oversold: float = 30.0
    rsi_overbought: float = 70.0
    ema_fast_period: int = 12
    ema_slow_period: int = 48
    cci_period: int = 14
    cci_long_threshold: float = -90.0
    cci_short_threshold: float = 90.0
    supertrend_5m_period: int = 10
    supertrend_5m_multiplier: float = 3.0
    supertrend_15m_period: int = 10
    supertrend_15m_multiplier: float = 3.0
    long_threshold: int = 5
    short_threshold: int = 5
    take_profit_pct: float = 1.6
    stop_loss_pct: float = 1.6
    leverage: int = 50
    initial_capital_usdt: float = 100.0
    margin_budget: str = "5"
    order_balance_pct: float = 100.0
    order_notional_usdt: float = 250.0
    min_open_notional_usdt: float = 5.0


class BbwRsiCciReversionStrategy(Strategy):
    def __init__(self, config: BbwRsiCciReversionStrategyConfig) -> None:
        super().__init__(config)
        self.cfg = config
        self._instrument: Optional[Instrument] = None
        self._position = "NONE"
        self._entry_price: float | None = None
        self._indicators = IndicatorState(
            {
                "bbw_fast_period": config.bbw_fast_period,
                "bbw_slow_period": config.bbw_slow_period,
                "bbw_stddev": config.bbw_stddev,
                "bollinger_period": config.bollinger_period,
                "bollinger_stddev": config.bollinger_stddev,
                "bollinger_ma_type": config.bollinger_ma_type,
                "rsi_period": config.rsi_period,
                "rsi_oversold": config.rsi_oversold,
                "rsi_overbought": config.rsi_overbought,
                "ema_fast_period": config.ema_fast_period,
                "ema_slow_period": config.ema_slow_period,
                "cci_period": config.cci_period,
                "cci_long_threshold": config.cci_long_threshold,
                "cci_short_threshold": config.cci_short_threshold,
                "supertrend_5m_period": config.supertrend_5m_period,
                "supertrend_5m_multiplier": config.supertrend_5m_multiplier,
                "supertrend_15m_period": config.supertrend_15m_period,
                "supertrend_15m_multiplier": config.supertrend_15m_multiplier,
                "long_threshold": config.long_threshold,
                "short_threshold": config.short_threshold,
                "conflict_resolution": "stronger",
            }
        )

    def on_start(self) -> None:
        bar_type = self.cfg.bar_type or (self.cfg.bar_types[0] if self.cfg.bar_types else None)
        instrument_id = self.cfg.instrument_id or (
            self.cfg.instrument_ids[0] if self.cfg.instrument_ids else None
        )
        if bar_type is None or instrument_id is None:
            raise RuntimeError("bar_type and instrument_id must be set")
        self._instrument = self.cache.instrument(instrument_id)
        if self._instrument is None:
            raise RuntimeError(f"instrument not found: {instrument_id}")
        self.subscribe_bars(bar_type)

    def on_bar(self, bar: Bar) -> None:
        instrument = self._instrument
        if instrument is None:
            return
        decision = self._indicators.update(float(bar.high), float(bar.low), float(bar.close), bar.ts_event)
        if self._protective_exit_triggered(bar):
            self._close_current(instrument.id)
            self._entry_price = None
            return
        action = decision["action"]
        if action == "long":
            if self._position == "SHORT":
                self._close_current(instrument.id)
            if self._position != "LONG":
                quantity = self._quantity(instrument, float(bar.close))
                if quantity is not None:
                    self._submit(instrument.id, OrderSide.BUY, quantity)
                    self._position = "LONG"
                    self._entry_price = float(bar.close)
            return
        if action == "short":
            if self._position == "LONG":
                self._close_current(instrument.id)
            if self._position != "SHORT":
                quantity = self._quantity(instrument, float(bar.close))
                if quantity is not None:
                    self._submit(instrument.id, OrderSide.SELL, quantity)
                    self._position = "SHORT"
                    self._entry_price = float(bar.close)

    def _protective_exit_triggered(self, bar: Bar) -> bool:
        if self._entry_price is None or self._position == "NONE":
            return False
        take_profit = max(0.0, float(self.cfg.take_profit_pct)) / 100.0
        stop_loss = max(0.0, float(self.cfg.stop_loss_pct)) / 100.0
        high = float(bar.high)
        low = float(bar.low)
        entry = self._entry_price
        if self._position == "LONG":
            if stop_loss > 0.0 and low <= entry * (1.0 - stop_loss):
                return True
            return take_profit > 0.0 and high >= entry * (1.0 + take_profit)
        if stop_loss > 0.0 and high >= entry * (1.0 + stop_loss):
            return True
        return take_profit > 0.0 and low <= entry * (1.0 - take_profit)

    def _quantity(self, instrument: Instrument, reference_price: float) -> Quantity | None:
        try:
            sizing = resolve_sizing(
                {
                    "initial_capital_usdt": self.cfg.initial_capital_usdt,
                    "margin_budget": self.cfg.margin_budget,
                    "order_balance_pct": self.cfg.order_balance_pct,
                    "order_notional_usdt": self.cfg.order_notional_usdt,
                    "leverage": self.cfg.leverage,
                    "min_open_notional_usdt": self.cfg.min_open_notional_usdt,
                }
            )
            if not sizing["sizing_ok"]:
                return None
            notional = Decimal(str(sizing["order_notional_usdt"]))
            price = Decimal(str(reference_price))
            minimum_notional = Decimal(str(self.cfg.min_open_notional_usdt))
            if notional <= 0 or price <= 0:
                return None
            step = Decimal("1").scaleb(-instrument.size_precision)
            raw_quantity = notional / price
            quantity = raw_quantity.quantize(step, rounding=ROUND_DOWN)
            if quantity <= 0 or quantity * price < minimum_notional:
                return None
            return Quantity(quantity, instrument.size_precision)
        except (InvalidOperation, ValueError):
            return None

    def _submit(self, instrument_id: InstrumentId, side: OrderSide, quantity: Quantity) -> None:
        order = self.order_factory.market(
            instrument_id=instrument_id,
            order_side=side,
            quantity=quantity,
            time_in_force=TimeInForce.GTC,
        )
        self.submit_order(order)

    def _close_current(self, instrument_id: InstrumentId) -> None:
        if self._position == "LONG":
            close_side = OrderSide.SELL
        elif self._position == "SHORT":
            close_side = OrderSide.BUY
        else:
            return
        for position in self.cache.positions_open(instrument_id=instrument_id):
            self._submit(instrument_id, close_side, position.quantity)
        self._position = "NONE"
        self._entry_price = None

    def on_stop(self) -> None:
        if self._instrument is not None:
            self.cancel_all_orders(self._instrument.id)
            self.close_all_positions(self._instrument.id)
