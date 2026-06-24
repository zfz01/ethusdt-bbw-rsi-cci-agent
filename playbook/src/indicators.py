import math
from typing import Any


def _as_float(value: Any, default: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return parsed if math.isfinite(parsed) else default


def _positive_int(value: Any, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def _required_price(value: Any, name: str) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid {name} value: {value!r}") from exc
    if not math.isfinite(parsed):
        raise ValueError(f"non-finite {name} value")
    return parsed


def _ema(previous: float | None, value: float, period: int) -> float:
    if previous is None:
        return value
    alpha = 2.0 / (period + 1.0)
    return (alpha * value) + ((1.0 - alpha) * previous)


def _rma(previous: float | None, value: float, period: int) -> float:
    if previous is None:
        return value
    return ((previous * (period - 1.0)) + value) / period


def _timestamp_bucket_15m(timestamp: Any, fallback_index: int) -> int:
    if timestamp is None:
        return fallback_index // 3
    if hasattr(timestamp, "value"):
        return int(timestamp.value) // 900_000_000_000
    try:
        numeric = int(timestamp)
    except (TypeError, ValueError):
        return fallback_index // 3
    if numeric > 10_000_000_000_000_000:
        return numeric // 900_000_000_000
    if numeric > 10_000_000_000:
        return numeric // 900_000
    return fallback_index // 3


def _bollinger(values: list[float], period: int, multiplier: float) -> dict[str, float] | None:
    if len(values) < period:
        return None
    window = values[-period:]
    basis = sum(window) / period
    variance = sum((value - basis) ** 2 for value in window) / period
    deviation = math.sqrt(max(0.0, variance))
    upper = basis + (multiplier * deviation)
    lower = basis - (multiplier * deviation)
    width = (upper - lower) / basis if basis != 0.0 else float("nan")
    if not math.isfinite(width):
        return None
    return {"basis": basis, "upper": upper, "lower": lower, "bbw": width}


class SupertrendState:
    def __init__(self, period: int, multiplier: float) -> None:
        self.period = period
        self.multiplier = multiplier
        self.previous_close: float | None = None
        self.atr: float | None = None
        self.final_upper: float | None = None
        self.final_lower: float | None = None
        self.supertrend: float | None = None
        self.direction: int | None = None
        self.bar_count = 0

    def update(self, high: float, low: float, close: float) -> tuple[float | None, int | None]:
        self.bar_count += 1
        if self.previous_close is None:
            true_range = high - low
        else:
            true_range = max(high - low, abs(high - self.previous_close), abs(low - self.previous_close))
        self.atr = _rma(self.atr, true_range, self.period)
        midpoint = (high + low) / 2.0
        basic_upper = midpoint + (self.multiplier * self.atr)
        basic_lower = midpoint - (self.multiplier * self.atr)

        previous_upper = self.final_upper
        previous_lower = self.final_lower
        previous_supertrend = self.supertrend
        if previous_upper is None or previous_lower is None or self.previous_close is None:
            self.final_upper = basic_upper
            self.final_lower = basic_lower
        else:
            self.final_upper = (
                basic_upper
                if basic_upper < previous_upper or self.previous_close > previous_upper
                else previous_upper
            )
            self.final_lower = (
                basic_lower
                if basic_lower > previous_lower or self.previous_close < previous_lower
                else previous_lower
            )

        if self.bar_count < self.period:
            self.direction = None
            self.supertrend = None
        elif previous_supertrend is None or previous_upper is None or previous_lower is None:
            self.direction = 1 if close >= self.final_lower else -1
            self.supertrend = self.final_lower if self.direction > 0 else self.final_upper
        elif previous_supertrend == previous_upper:
            self.direction = 1 if close > self.final_upper else -1
            self.supertrend = self.final_lower if self.direction > 0 else self.final_upper
        else:
            self.direction = -1 if close < self.final_lower else 1
            self.supertrend = self.final_upper if self.direction < 0 else self.final_lower

        self.previous_close = close
        return self.supertrend, self.direction


class IndicatorState:
    def __init__(self, config: dict[str, Any]) -> None:
        self.bbw_fast_period = _positive_int(config.get("bbw_fast_period"), 10)
        self.bbw_slow_period = _positive_int(config.get("bbw_slow_period"), 14)
        self.bbw_stddev = _as_float(config.get("bbw_stddev"), 2.0)
        self.bollinger_period = _positive_int(config.get("bollinger_period"), 14)
        self.bollinger_stddev = _as_float(config.get("bollinger_stddev"), 2.0)
        self.bollinger_ma_type = _positive_int(config.get("bollinger_ma_type"), 2)
        self.rsi_period = _positive_int(config.get("rsi_period"), 14)
        self.rsi_oversold = _as_float(config.get("rsi_oversold"), 30.0)
        self.rsi_overbought = _as_float(config.get("rsi_overbought"), 70.0)
        self.ema_fast_period = _positive_int(config.get("ema_fast_period"), 12)
        self.ema_slow_period = _positive_int(config.get("ema_slow_period"), 48)
        self.cci_period = _positive_int(config.get("cci_period"), 14)
        self.cci_long_threshold = _as_float(config.get("cci_long_threshold"), -90.0)
        self.cci_short_threshold = _as_float(config.get("cci_short_threshold"), 90.0)
        self.supertrend_5m_period = _positive_int(config.get("supertrend_5m_period"), 10)
        self.supertrend_5m_multiplier = _as_float(config.get("supertrend_5m_multiplier"), 3.0)
        self.supertrend_15m_period = _positive_int(config.get("supertrend_15m_period"), 10)
        self.supertrend_15m_multiplier = _as_float(config.get("supertrend_15m_multiplier"), 3.0)
        self.long_threshold = _positive_int(config.get("long_threshold"), 5)
        self.short_threshold = _positive_int(config.get("short_threshold"), 5)
        self.conflict_resolution = str(config.get("conflict_resolution") or "stronger")

        if self.bollinger_ma_type != 2:
            raise ValueError("this Playbook maps bollinger_ma_type=2 to an SMA basis")

        self.closes: list[float] = []
        self.typical_prices: list[float] = []
        self.ema_fast: float | None = None
        self.ema_slow: float | None = None
        self.previous_close: float | None = None
        self.rsi_gain_sum = 0.0
        self.rsi_loss_sum = 0.0
        self.rsi_average_gain: float | None = None
        self.rsi_average_loss: float | None = None
        self.bucket_15m: int | None = None
        self.bucket_15m_high: float | None = None
        self.bucket_15m_low: float | None = None
        self.bucket_15m_close: float | None = None
        self.supertrend_5m_state = SupertrendState(
            self.supertrend_5m_period, self.supertrend_5m_multiplier
        )
        self.supertrend_5m: float | None = None
        self.supertrend_5m_direction: int | None = None
        self.supertrend_15m_state = SupertrendState(
            self.supertrend_15m_period, self.supertrend_15m_multiplier
        )
        self.supertrend_15m: float | None = None
        self.supertrend_15m_direction: int | None = None

    def _rsi(self, close: float) -> float | None:
        if self.previous_close is None:
            self.previous_close = close
            return None

        change = close - self.previous_close
        self.previous_close = close
        gain = max(change, 0.0)
        loss = max(-change, 0.0)
        delta_count = len(self.closes) - 1

        if self.rsi_average_gain is None or self.rsi_average_loss is None:
            self.rsi_gain_sum += gain
            self.rsi_loss_sum += loss
            if delta_count < self.rsi_period:
                return None
            self.rsi_average_gain = self.rsi_gain_sum / self.rsi_period
            self.rsi_average_loss = self.rsi_loss_sum / self.rsi_period
        else:
            period = float(self.rsi_period)
            self.rsi_average_gain = ((self.rsi_average_gain * (period - 1.0)) + gain) / period
            self.rsi_average_loss = ((self.rsi_average_loss * (period - 1.0)) + loss) / period

        if self.rsi_average_loss == 0.0:
            return 100.0 if self.rsi_average_gain > 0.0 else 50.0
        relative_strength = self.rsi_average_gain / self.rsi_average_loss
        return 100.0 - (100.0 / (1.0 + relative_strength))

    def _cci(self) -> float | None:
        if len(self.typical_prices) < self.cci_period:
            return None
        window = self.typical_prices[-self.cci_period:]
        mean = sum(window) / self.cci_period
        mean_deviation = sum(abs(value - mean) for value in window) / self.cci_period
        if mean_deviation == 0.0:
            return 0.0
        return (window[-1] - mean) / (0.015 * mean_deviation)

    def _finalize_15m_bar(self, high: float, low: float, close: float) -> None:
        self.supertrend_15m, self.supertrend_15m_direction = self.supertrend_15m_state.update(
            high, low, close
        )

    def _update_supertrend_15m(self, timestamp: Any, high: float, low: float, close: float) -> None:
        bucket = _timestamp_bucket_15m(timestamp, len(self.closes) - 1)
        if self.bucket_15m is None:
            self.bucket_15m = bucket
            self.bucket_15m_high = high
            self.bucket_15m_low = low
            self.bucket_15m_close = close
            return
        if bucket == self.bucket_15m:
            self.bucket_15m_high = max(
                self.bucket_15m_high if self.bucket_15m_high is not None else high, high
            )
            self.bucket_15m_low = min(
                self.bucket_15m_low if self.bucket_15m_low is not None else low, low
            )
            self.bucket_15m_close = close
            return

        if (
            self.bucket_15m_high is not None
            and self.bucket_15m_low is not None
            and self.bucket_15m_close is not None
        ):
            self._finalize_15m_bar(
                self.bucket_15m_high, self.bucket_15m_low, self.bucket_15m_close
            )
        self.bucket_15m = bucket
        self.bucket_15m_high = high
        self.bucket_15m_low = low
        self.bucket_15m_close = close

    def update(self, high: Any, low: Any, close: Any, timestamp: Any = None) -> dict[str, Any]:
        high_value = _required_price(high, "high")
        low_value = _required_price(low, "low")
        close_value = _required_price(close, "close")
        self.closes.append(close_value)
        self.typical_prices.append((high_value + low_value + close_value) / 3.0)

        self.ema_fast = _ema(self.ema_fast, close_value, self.ema_fast_period)
        self.ema_slow = _ema(self.ema_slow, close_value, self.ema_slow_period)
        rsi_value = self._rsi(close_value)
        cci_value = self._cci()
        bbw_fast = _bollinger(self.closes, self.bbw_fast_period, self.bbw_stddev)
        bbw_slow = _bollinger(self.closes, self.bbw_slow_period, self.bbw_stddev)
        bands = _bollinger(self.closes, self.bollinger_period, self.bollinger_stddev)
        self.supertrend_5m, self.supertrend_5m_direction = self.supertrend_5m_state.update(
            high_value, low_value, close_value
        )
        self._update_supertrend_15m(timestamp, high_value, low_value, close_value)
        ready = all(value is not None for value in (rsi_value, cci_value, bbw_fast, bbw_slow, bands))
        ready = (
            ready
            and len(self.closes) >= self.ema_slow_period
            and self.supertrend_5m_direction is not None
            and self.supertrend_15m_direction is not None
        )
        long_supertrend_pass = bool(
            ready and self.supertrend_15m_direction == 1
        )
        short_supertrend_pass = bool(
            ready and self.supertrend_15m_direction == -1
        )

        long_conditions = [
            bool(ready and bbw_fast and bbw_slow and bbw_fast["bbw"] <= bbw_slow["bbw"]),
            bool(ready and bands and close_value < bands["lower"]),
            bool(ready and rsi_value is not None and rsi_value < self.rsi_oversold),
            bool(ready and self.ema_fast is not None and self.ema_slow is not None and self.ema_fast < self.ema_slow),
            bool(ready and cci_value is not None and cci_value < self.cci_long_threshold),
            bool(ready and self.supertrend_5m_direction == 1),
        ]
        short_conditions = [
            bool(ready and bbw_fast and bbw_slow and bbw_fast["bbw"] <= bbw_slow["bbw"]),
            bool(ready and bands and close_value > bands["upper"]),
            bool(ready and rsi_value is not None and rsi_value > self.rsi_overbought),
            bool(ready and self.ema_fast is not None and self.ema_slow is not None and self.ema_fast > self.ema_slow),
            bool(ready and cci_value is not None and cci_value > self.cci_short_threshold),
            bool(ready and self.supertrend_5m_direction == -1),
        ]
        long_score = sum(1 for passed in long_conditions if passed)
        short_score = sum(1 for passed in short_conditions if passed)
        long_signal = ready and long_supertrend_pass and long_score >= self.long_threshold
        short_signal = ready and short_supertrend_pass and short_score >= self.short_threshold

        if not ready:
            action = "hold"
            reason = "warming up"
        elif long_score >= self.long_threshold and not long_supertrend_pass:
            action = "hold"
            reason = "15m Supertrend filter blocked a long vote"
        elif short_score >= self.short_threshold and not short_supertrend_pass:
            action = "hold"
            reason = "15m Supertrend filter blocked a short vote"
        elif long_signal and short_signal:
            if self.conflict_resolution == "stronger" and long_score > short_score:
                action = "long"
                reason = "long score won conflict resolution"
            elif self.conflict_resolution == "stronger" and short_score > long_score:
                action = "short"
                reason = "short score won conflict resolution"
            else:
                action = "hold"
                reason = "conflicting signals tied"
        elif long_signal:
            action = "long"
            reason = "at least five of six long conditions passed"
        elif short_signal:
            action = "short"
            reason = "at least five of six short conditions passed"
        else:
            action = "hold"
            reason = "six-condition vote threshold not met"

        return {
            "action": action,
            "ready": ready,
            "reason": reason,
            "long_score": long_score,
            "short_score": short_score,
            "long_threshold": self.long_threshold,
            "short_threshold": self.short_threshold,
            "long_conditions": long_conditions,
            "short_conditions": short_conditions,
            "close": close_value,
            "bbw_10": bbw_fast["bbw"] if bbw_fast else None,
            "bbw_14": bbw_slow["bbw"] if bbw_slow else None,
            "bollinger_upper": bands["upper"] if bands else None,
            "bollinger_lower": bands["lower"] if bands else None,
            "supertrend_5m": self.supertrend_5m,
            "supertrend_5m_direction": self.supertrend_5m_direction,
            "supertrend_15m": self.supertrend_15m,
            "supertrend_15m_direction": self.supertrend_15m_direction,
            "long_supertrend_pass": long_supertrend_pass,
            "short_supertrend_pass": short_supertrend_pass,
            "rsi_14": rsi_value,
            "ema_12": self.ema_fast,
            "ema_48": self.ema_slow,
            "cci_14": cci_value,
        }


def compute_decisions(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    config: dict[str, Any],
    timestamps: list[Any] | None = None,
) -> list[dict[str, Any]]:
    if not (len(highs) == len(lows) == len(closes)):
        raise ValueError("high, low, and close series must have equal lengths")
    if timestamps is not None and len(timestamps) != len(closes):
        raise ValueError("timestamps and price series must have equal lengths")
    state = IndicatorState(config)
    resolved_timestamps = timestamps if timestamps is not None else list(range(len(closes)))
    return [
        state.update(high, low, close, timestamp)
        for high, low, close, timestamp in zip(highs, lows, closes, resolved_timestamps)
    ]


def latest_decision_from_frame(frame: Any, config: dict[str, Any]) -> dict[str, Any]:
    if frame is None or len(frame) == 0:
        return {
            "action": "watch",
            "ready": False,
            "reason": "no bars",
            "long_score": 0,
            "short_score": 0,
            "long_threshold": _positive_int(config.get("long_threshold"), 5),
            "short_threshold": _positive_int(config.get("short_threshold"), 5),
            "long_conditions": [False] * 6,
            "short_conditions": [False] * 6,
        }
    highs = frame["high"].tolist()
    lows = frame["low"].tolist()
    closes = frame["close"].tolist()
    decisions = compute_decisions(highs, lows, closes, config, list(frame.index))
    return decisions[-1]
