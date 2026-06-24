import copy
import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pandas as pd
from getagent import backtest, data, runtime

from .indicators import latest_decision_from_frame
from .sizing import resolve_sizing


INTERVAL_MINUTES = {"5m": 5, "15m": 15, "1h": 60, "4h": 240, "1d": 1440}
STRATEGY_CONFIG_KEYS = (
    "bbw_fast_period",
    "bbw_slow_period",
    "bbw_stddev",
    "bollinger_period",
    "bollinger_stddev",
    "bollinger_ma_type",
    "rsi_period",
    "rsi_oversold",
    "rsi_overbought",
    "ema_fast_period",
    "ema_slow_period",
    "cci_period",
    "cci_long_threshold",
    "cci_short_threshold",
    "supertrend_5m_period",
    "supertrend_5m_multiplier",
    "supertrend_15m_period",
    "supertrend_15m_multiplier",
    "long_threshold",
    "short_threshold",
    "take_profit_pct",
    "stop_loss_pct",
    "leverage",
    "initial_capital_usdt",
    "margin_budget",
    "order_balance_pct",
    "order_notional_usdt",
    "min_open_notional_usdt",
)


def _sanitize(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _finite_number(value: Any, default: float = 0.0) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return parsed if math.isfinite(parsed) else default


def _positive_int(value: Any, default: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return min(parsed, maximum) if parsed > 0 else default


def _datetime_or_default(value: Any, default: datetime) -> datetime:
    if value in (None, ""):
        return default
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"invalid backtest datetime: {value!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _fetch_replay_frame(
    symbol: str,
    interval: str,
    days: int,
    start_value: Any = None,
    end_value: Any = None,
) -> tuple[pd.DataFrame, list[dict[str, str]]]:
    interval_minutes = INTERVAL_MINUTES.get(interval)
    if interval_minutes is None:
        raise ValueError(f"unsupported interval: {interval}")
    interval_delta = timedelta(minutes=interval_minutes)
    end_time = _datetime_or_default(end_value, datetime.now(timezone.utc))
    start_time = _datetime_or_default(start_value, end_time - timedelta(days=days))
    if start_time >= end_time:
        raise ValueError("backtest_start must be earlier than backtest_end")
    max_bars = 1000
    chunk_span = interval_delta * (max_bars - 1)
    cursor = start_time
    frames: list[pd.DataFrame] = []
    skipped: list[dict[str, str]] = []

    while cursor < end_time:
        chunk_end = min(cursor + chunk_span, end_time)
        try:
            bars = data.crypto.futures.kline(
                symbol=symbol,
                interval=interval,
                exchange="bitget",
                limit=max_bars,
                start_time=int(cursor.timestamp() * 1000),
                end_time=int(chunk_end.timestamp() * 1000),
            )
            frame = backtest.prepare_frame(bars, datetime_index="date")
        except Exception as exc:
            message = str(exc)
            if "status=204" not in message and "no replayable rows" not in message:
                raise
            skipped.append({"start": cursor.isoformat(), "end": chunk_end.isoformat(), "reason": message})
            cursor = chunk_end + interval_delta
            continue
        if frame.empty:
            skipped.append({"start": cursor.isoformat(), "end": chunk_end.isoformat(), "reason": "empty frame"})
        else:
            frames.append(frame)
        cursor = chunk_end + interval_delta

    if not frames:
        return pd.DataFrame(), skipped
    replay = pd.concat(frames, axis=0)
    replay = replay[~replay.index.duplicated(keep="last")].sort_index()
    price_columns = ["open", "high", "low", "close"]
    for column in price_columns:
        replay[column] = pd.to_numeric(replay[column], errors="coerce")
    replay[price_columns] = replay[price_columns].round(2)
    valid_ohlc = replay[price_columns].notna().all(axis=1)
    valid_ohlc &= replay["high"] >= replay[["open", "close", "low"]].max(axis=1)
    valid_ohlc &= replay["low"] <= replay[["open", "close", "high"]].min(axis=1)
    replay = replay.loc[valid_ohlc].copy()
    return replay, skipped


def _plain(value: Any) -> Any:
    if hasattr(value, "items"):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    return value


def _coverage_metrics(frame: pd.DataFrame, interval: str) -> dict[str, float | int]:
    if frame.empty:
        return {"expected_rows": 0, "missing_rows": 0, "gap_events": 0, "coverage_pct": 0.0}
    interval_seconds = INTERVAL_MINUTES[interval] * 60
    missing_rows = 0
    gap_events = 0
    timestamps = list(frame.index)
    for previous, current in zip(timestamps, timestamps[1:]):
        delta_seconds = max(0.0, (current - previous).total_seconds())
        steps = max(1, int(round(delta_seconds / interval_seconds)))
        if steps > 1:
            gap_events += 1
            missing_rows += steps - 1
    expected_rows = len(frame) + missing_rows
    coverage_pct = (len(frame) / expected_rows * 100.0) if expected_rows else 0.0
    return {
        "expected_rows": expected_rows,
        "missing_rows": missing_rows,
        "gap_events": gap_events,
        "coverage_pct": coverage_pct,
    }


def _resolved_spec(config: dict[str, Any], symbol: str, interval: str) -> dict[str, Any]:
    spec = copy.deepcopy(_plain(runtime.backtest_spec))
    strategy_config = spec.setdefault("strategy", {}).setdefault("config", {})
    for key in STRATEGY_CONFIG_KEYS:
        if key in config:
            strategy_config[key] = config[key]

    initial_capital = max(10.0, _finite_number(config.get("initial_capital_usdt"), 100.0))
    balances = spec.setdefault("venue", {}).setdefault("starting_balances", [{}])
    if not balances:
        balances.append({})
    balances[0]["amount"] = initial_capital
    balances[0]["currency"] = "USDT"

    instrument = spec.setdefault("instrument", {})
    instrument["id"] = f"{symbol}.BITGET"
    instrument["raw_symbol"] = symbol
    instrument["base_currency"] = symbol[:-4] if symbol.endswith("USDT") else symbol
    instrument["quote_currency"] = "USDT"
    instrument["settlement_currency"] = "USDT"
    unit = {"5m": "5-MINUTE", "15m": "15-MINUTE", "1h": "1-HOUR", "4h": "4-HOUR", "1d": "1-DAY"}[interval]
    instrument["bar_type"] = f"{symbol}.BITGET-{unit}-LAST-EXTERNAL"
    return spec


def _curve_records(curve: Any) -> list[dict[str, Any]]:
    if curve is None:
        return []
    if hasattr(curve, "reset_index") and hasattr(curve, "to_dict"):
        try:
            curve = curve.reset_index().to_dict(orient="records")
        except (TypeError, ValueError):
            return []
    if isinstance(curve, dict):
        if curve and all(isinstance(value, list) for value in curve.values()):
            keys = list(curve)
            row_count = min(len(curve[key]) for key in keys)
            curve = [{key: curve[key][index] for key in keys} for index in range(row_count)]
        else:
            curve = [
                {"timestamp": timestamp, "value": value}
                if not isinstance(value, dict)
                else {"timestamp": timestamp, **value}
                for timestamp, value in curve.items()
            ]
    if not isinstance(curve, list):
        return []

    records: list[dict[str, Any]] = []
    for item in curve:
        if not isinstance(item, dict):
            continue
        timestamp = next(
            (item.get(key) for key in ("timestamp", "time", "date", "ts_event", "index") if item.get(key) is not None),
            None,
        )
        value = next(
            (item.get(key) for key in ("value", "equity", "total", "balance", "ending_balance", "net_liquidation", "USDT") if item.get(key) is not None),
            None,
        )
        numeric_value = _finite_number(value, float("nan"))
        if timestamp is not None and math.isfinite(numeric_value):
            records.append({"timestamp": str(timestamp), "value": numeric_value})
    return records


def _money_value(value: Any) -> float:
    if isinstance(value, list):
        return sum(_money_value(item) for item in value)
    if isinstance(value, dict):
        return sum(_money_value(item) for item in value.values())
    if value in (None, ""):
        return 0.0
    token = str(value).strip().split()[0]
    return _finite_number(token, 0.0)


def _write_evidence(
    result: Any,
    account_starting_balance: float,
) -> dict[str, float | int]:
    raw = copy.deepcopy(result.raw or {})
    reports = raw.get("reports")
    fills = reports.get("fills", []) if isinstance(reports, dict) else []
    positions = reports.get("positions", []) if isinstance(reports, dict) else []
    total_fees = sum(
        _money_value(fill.get("commission"))
        for fill in fills
        if isinstance(fill, dict)
    )
    closed_positions = [
        position
        for position in positions
        if isinstance(position, dict) and position.get("ts_closed") not in (None, "")
    ]
    realized_pnls = [_money_value(position.get("realized_pnl")) for position in closed_positions]
    winners = sum(1 for pnl in realized_pnls if pnl > 0.0)
    closed_win_rate = winners / len(realized_pnls) if realized_pnls else 0.0
    curve = reports.pop("equity_curve", None) if isinstance(reports, dict) else None
    records = _curve_records(curve)
    if len(records) < 2:
        raise RuntimeError("backtest engine returned no publishable real equity curve")
    last_value = records[-1]["value"]
    if account_starting_balance <= 0:
        raise RuntimeError("backtest starting balance is invalid")

    net_pnl = last_value - account_starting_balance
    total_return_pct = net_pnl / account_starting_balance * 100.0
    peak = account_starting_balance
    maximum_drawdown_value = 0.0
    for point in records:
        peak = max(peak, point["value"])
        maximum_drawdown_value = max(maximum_drawdown_value, peak - point["value"])
    max_drawdown_pct = maximum_drawdown_value / account_starting_balance * 100.0

    raw["net_pnl"] = round(net_pnl, 8)
    raw["total_return_pct"] = round(total_return_pct, 8)
    raw["max_drawdown_pct"] = round(max_drawdown_pct, 8)
    raw["starting_balance"] = account_starting_balance
    raw["metrics_basis"] = "account"
    raw["period_start"] = records[0]["timestamp"]
    raw["period_end"] = records[-1]["timestamp"]
    raw["estimated_taker_fees"] = round(total_fees, 8)
    raw["gross_pnl_before_fees"] = round(net_pnl + total_fees, 8)
    raw["closed_trades"] = len(closed_positions)
    raw["fill_count"] = len(fills)
    raw["win_rate"] = round(closed_win_rate, 8)
    raw["total_trades"] = len(closed_positions)
    output_dir = Path("/workspace/output")
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "backtest_report.json").write_text(
        json.dumps(raw, default=str, ensure_ascii=False), encoding="utf-8"
    )
    lines = ["timestamp,value,nav"]
    for point in records:
        lines.append(
            f'{point["timestamp"]},{point["value"]},{point["value"] / account_starting_balance}'
        )
    (output_dir / "equity_curve.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {
        "net_pnl": net_pnl,
        "total_return_pct": total_return_pct,
        "max_drawdown_pct": max_drawdown_pct,
        "curve_points": len(records),
        "estimated_taker_fees": total_fees,
        "gross_pnl_before_fees": net_pnl + total_fees,
        "closed_trades": len(closed_positions),
        "fill_count": len(fills),
        "win_rate": closed_win_rate,
    }


def run() -> None:
    if not runtime.is_historical():
        raise RuntimeError("main_backtest can only run in historical mode")
    config = runtime.manifest.get("strategy_config", {}) or {}
    symbols = config.get("trading_symbols") or runtime.manifest.get("trading_symbols", ["ETHUSDT"])
    symbol = str(symbols[0]).upper()
    interval = str(config.get("interval") or "5m")
    days = _positive_int(config.get("backtest_days"), 120, 180)

    replay, skipped = _fetch_replay_frame(
        symbol,
        interval,
        days,
        start_value=config.get("backtest_start"),
        end_value=config.get("backtest_end"),
    )
    if replay.empty:
        runtime.emit_signal(
            action="watch",
            symbol=symbol,
            confidence=0.0,
            metrics={"rows": 0, "backtest_days": days, "skipped_chunks": len(skipped)},
            meta={"reason": "no historical Bitget futures bars returned", "skipped_chunk_sample": skipped[:5]},
        )
        return

    resolved_spec = _resolved_spec(config, symbol, interval)
    account_starting_balance = _finite_number(
        resolved_spec.get("venue", {}).get("starting_balances", [{}])[0].get("amount"),
        0.0,
    )
    result = backtest.run(
        ohlcv_data={f"{symbol}.BITGET": replay},
        spec=resolved_spec,
    )
    evidence = _write_evidence(result, account_starting_balance)
    chart_path = backtest.generate_chart(result)
    latest = latest_decision_from_frame(replay, config)
    sizing = resolve_sizing(config)
    coverage = _coverage_metrics(replay, interval)
    metrics = {
        "total_return_pct": evidence["total_return_pct"],
        "metrics_basis": "account",
        "net_pnl": evidence["net_pnl"],
        "gross_pnl_before_fees": evidence["gross_pnl_before_fees"],
        "estimated_taker_fees": evidence["estimated_taker_fees"],
        "account_return_pct": evidence["total_return_pct"],
        "sharpe_ratio": _sanitize(result.sharpe_ratio) if result.total_trades else None,
        "max_drawdown_pct": evidence["max_drawdown_pct"],
        "win_rate": evidence["win_rate"],
        "total_trades": evidence["closed_trades"],
        "fill_count": evidence["fill_count"],
        "profit_factor": _sanitize(result.profit_factor),
        "rows": len(replay),
        "expected_rows": coverage["expected_rows"],
        "missing_rows": coverage["missing_rows"],
        "gap_events": coverage["gap_events"],
        "coverage_pct": coverage["coverage_pct"],
        "backtest_days": days,
        "curve_points": evidence["curve_points"],
        "skipped_chunks": len(skipped),
        "initial_capital_usdt": sizing["initial_capital_usdt"],
        "margin_budget_usdt": sizing["effective_margin_budget_usdt"],
        "order_balance_pct": sizing["order_balance_pct"],
        "order_margin_usdt": sizing["order_margin_usdt"],
        "order_notional_usdt": sizing["order_notional_usdt"],
        "min_open_notional_usdt": sizing["min_open_notional_usdt"],
        "sizing_ok": sizing["sizing_ok"],
        "take_profit_pct": config.get("take_profit_pct", 1.6),
        "stop_loss_pct": config.get("stop_loss_pct", 1.6),
    }
    runtime.emit_signal(
        action="watch",
        symbol=symbol,
        confidence=_sanitize(result.win_rate) or 0.0,
        metrics=metrics,
        meta={
            "chart_path": chart_path,
            "interval": interval,
            "first_bar": replay.index.min().isoformat(),
            "last_bar": replay.index.max().isoformat(),
            "requested_start": config.get("backtest_start"),
            "requested_end": config.get("backtest_end"),
            "skipped_chunk_sample": skipped[:5],
            "source_position_filters": config.get("source_position_filters"),
            "exit_policy": "symmetric 1.6 percent take profit and stop loss, otherwise reverse on opposite signal",
            "latest_decision": latest,
        },
    )


if __name__ == "__main__":
    run()
