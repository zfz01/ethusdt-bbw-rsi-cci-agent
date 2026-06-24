import math
from decimal import Decimal
from typing import Any

from getagent import backtest, data, runtime, trade

from .indicators import latest_decision_from_frame
from .sizing import resolve_sizing


def _sanitize(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _number(value: Any, default: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return parsed if math.isfinite(parsed) else default


def _ensure_success(result: Any, label: str) -> None:
    if not trade.is_success(result):
        raise RuntimeError(f"{label} failed: {result}")


def _position(result: Any, symbol: str, hold_side: str) -> Any:
    return trade.helpers.find_contract_position(
        result,
        symbol,
        hold_side=hold_side,
        prefer_first=True,
    )


def _close_side(symbol: str, hold_side: str) -> None:
    close_result = trade.contract.close_position(symbol=symbol, hold_side=hold_side)
    _ensure_success(close_result, f"close {hold_side}")
    check_result = trade.contract.current_position(symbol=symbol)
    _ensure_success(check_result, "position recheck")
    if _position(check_result, symbol, hold_side) is not None:
        raise RuntimeError(f"{hold_side} position still open after close request")


def _trigger_prices(reference: Decimal, side: str, take_pct: float, stop_pct: float) -> tuple[str, str]:
    take = Decimal(str(take_pct)) / Decimal("100")
    stop = Decimal(str(stop_pct)) / Decimal("100")
    if side == "long":
        return str(reference * (Decimal("1") + take)), str(reference * (Decimal("1") - stop))
    return str(reference * (Decimal("1") - take)), str(reference * (Decimal("1") + stop))


def _open_side(symbol: str, side: str, config: dict[str, Any]) -> Any:
    sizing = resolve_sizing(config)
    if not sizing["sizing_ok"]:
        return {"skipped": True, "reason": "configured order is below the supported minimum", **sizing}

    leverage = int(sizing["leverage"])
    reference = trade.helpers.contract_price(symbol)
    qty_plan = trade.helpers.compute_qty(
        symbol=symbol,
        market="contract",
        budget_amount=str(sizing["order_margin_usdt"]),
        leverage=leverage,
        price=str(reference),
    )
    take_pct = max(0.0, _number(config.get("take_profit_pct"), 1.6))
    stop_pct = max(0.0, _number(config.get("stop_loss_pct"), 1.6))
    tp_price, sl_price = _trigger_prices(Decimal(str(reference)), side, take_pct, stop_pct)
    tpsl = trade.helpers.resolve_contract_tpsl(
        symbol=symbol,
        side=side,
        leverage=leverage,
        tp_trigger_price=tp_price,
        sl_trigger_price=sl_price,
        reference_price=str(reference),
    )
    if side == "long":
        result = trade.contract.open_long_market(
            symbol=symbol,
            qty=qty_plan.qty,
            leverage=leverage,
            tp_trigger_price=tpsl.tp_trigger_price,
            sl_trigger_price=tpsl.sl_trigger_price,
        )
    else:
        result = trade.contract.open_short_market(
            symbol=symbol,
            qty=qty_plan.qty,
            leverage=leverage,
            tp_trigger_price=tpsl.tp_trigger_price,
            sl_trigger_price=tpsl.sl_trigger_price,
        )
    _ensure_success(result, f"open {side}")
    return result


def _execute(symbol: str, action: str, config: dict[str, Any]) -> Any:
    positions = trade.contract.current_position(symbol=symbol)
    _ensure_success(positions, "current position query")
    long_position = _position(positions, symbol, "long")
    short_position = _position(positions, symbol, "short")

    if action == "long":
        if short_position is not None:
            _close_side(symbol, "short")
        positions = trade.contract.current_position(symbol=symbol)
        _ensure_success(positions, "position recheck")
        if _position(positions, symbol, "long") is None:
            return _open_side(symbol, "long", config)
        return {"skipped": True, "reason": "long position already open"}

    if action == "short":
        if long_position is not None:
            _close_side(symbol, "long")
        positions = trade.contract.current_position(symbol=symbol)
        _ensure_success(positions, "position recheck")
        if _position(positions, symbol, "short") is None:
            return _open_side(symbol, "short", config)
        return {"skipped": True, "reason": "short position already open"}

    return {"skipped": True, "reason": "no actionable signal"}


def run() -> None:
    if not runtime.is_live():
        raise RuntimeError("main_live can only run in live mode")
    config = runtime.manifest.get("strategy_config", {}) or {}
    symbols = config.get("trading_symbols") or runtime.manifest.get("trading_symbols", ["ETHUSDT"])
    symbol = str(symbols[0]).upper()
    interval = str(config.get("interval") or "5m")

    bars = data.crypto.futures.kline(
        symbol=symbol,
        interval=interval,
        exchange="bitget",
        limit=300,
    )
    frame = backtest.prepare_frame(bars, datetime_index="date")
    if frame.empty:
        runtime.emit_signal(
            action="watch",
            symbol=symbol,
            confidence=0.0,
            metrics={"rows": 0},
            meta={"reason": "no recent Bitget futures bars returned"},
        )
        return

    decision = latest_decision_from_frame(frame, config)
    action = str(decision.get("action") or "hold")
    long_score = _number(decision.get("long_score"), 0.0)
    short_score = _number(decision.get("short_score"), 0.0)
    threshold = max(1.0, _number(config.get("long_threshold"), 5.0))
    confidence = max(0.0, min(1.0, max(long_score, short_score) / threshold))
    sizing = resolve_sizing(config)

    runtime.emit_signal_or_follow(
        action=action,
        symbol=symbol,
        confidence=confidence,
        metrics={
            "rows": len(frame),
            "long_score": long_score,
            "short_score": short_score,
            "bbw_10": _sanitize(decision.get("bbw_10")),
            "bbw_14": _sanitize(decision.get("bbw_14")),
            "bollinger_upper": _sanitize(decision.get("bollinger_upper")),
            "bollinger_lower": _sanitize(decision.get("bollinger_lower")),
            "supertrend_5m": _sanitize(decision.get("supertrend_5m")),
            "supertrend_5m_direction": decision.get("supertrend_5m_direction"),
            "supertrend_15m": _sanitize(decision.get("supertrend_15m")),
            "supertrend_15m_direction": decision.get("supertrend_15m_direction"),
            "rsi_14": _sanitize(decision.get("rsi_14")),
            "ema_12": _sanitize(decision.get("ema_12")),
            "ema_48": _sanitize(decision.get("ema_48")),
            "cci_14": _sanitize(decision.get("cci_14")),
            "initial_capital_usdt": sizing["initial_capital_usdt"],
            "margin_budget_usdt": sizing["effective_margin_budget_usdt"],
            "order_balance_pct": sizing["order_balance_pct"],
            "order_margin_usdt": sizing["order_margin_usdt"],
            "order_notional_usdt": sizing["order_notional_usdt"],
            "sizing_ok": sizing["sizing_ok"],
            "take_profit_pct": config.get("take_profit_pct", 1.6),
            "stop_loss_pct": config.get("stop_loss_pct", 1.6),
        },
        meta={
            "interval": interval,
            "last_bar": frame.index.max().isoformat(),
            "reason": decision.get("reason"),
            "long_conditions": decision.get("long_conditions"),
            "short_conditions": decision.get("short_conditions"),
            "source_position_filters": config.get("source_position_filters"),
            "position_mode": "netting",
            "reverse_on_opposite": True,
        },
        execute_trade=(lambda: _execute(symbol, action, config)) if action in {"long", "short"} else None,
    )


if __name__ == "__main__":
    run()
