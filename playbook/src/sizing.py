import math
from typing import Any


def _number(value: Any, default: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return parsed if math.isfinite(parsed) else default


def resolve_sizing(config: dict[str, Any]) -> dict[str, Any]:
    initial_capital = max(0.0, _number(config.get("initial_capital_usdt"), 100.0))
    requested_budget = max(0.0, _number(config.get("margin_budget"), 5.0))
    effective_budget = min(requested_budget, initial_capital)
    order_balance_pct = min(100.0, max(0.0, _number(config.get("order_balance_pct"), 100.0)))
    leverage = min(150, max(1, int(_number(config.get("leverage"), 50.0))))
    notional_cap = max(0.0, _number(config.get("order_notional_usdt"), 250.0))
    min_open_notional = max(0.0, _number(config.get("min_open_notional_usdt"), 5.0))

    order_margin = effective_budget * order_balance_pct / 100.0
    uncapped_notional = order_margin * leverage
    order_notional = min(uncapped_notional, notional_cap)
    order_margin = order_notional / leverage if leverage > 0 else 0.0

    return {
        "initial_capital_usdt": initial_capital,
        "requested_margin_budget_usdt": requested_budget,
        "effective_margin_budget_usdt": effective_budget,
        "order_balance_pct": order_balance_pct,
        "leverage": leverage,
        "order_margin_usdt": order_margin,
        "order_notional_usdt": order_notional,
        "min_open_notional_usdt": min_open_notional,
        "sizing_ok": order_notional >= min_open_notional and order_margin > 0.0,
    }
