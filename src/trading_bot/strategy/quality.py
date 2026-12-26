"""Deterministic signal-quality scoring.

A generated signal is a *context-free* event: the strategy rates every
signal ``strength=1.0`` regardless of supporting evidence. This module
measures how much independent,
non-redundant evidence supports the signaled direction, producing a score in
``[0, 1]`` plus a per-factor breakdown:

* **Trend alignment** — close above (long) / below (short) a long EMA.
* **Trend slope** — that EMA rising (long) / falling (short) over a recent
  window, normalized by ATR so the same slope means the same thing at
  different price levels.
* **Directional strength** — Wilder ADX with a +DI/−DI agreement check:
  strength without direction scores nothing.
* **Momentum position** — RSI inside a momentum band, penalized when
  overextended (an entry after an exhausted move is a late entry).
* **Volatility sanity** — ATR as a fraction of price must be neither
  negligible (no room to move) nor extreme (news-driven conditions).

The score is *evidence*, not a forecast. Recording it on every signal makes
strategy quality auditable in backtests; an optional minimum-quality entry
filter (off by default, ``SIGNAL_QUALITY_FILTER_ENABLED`` /
``MIN_SIGNAL_QUALITY``) can refuse weak entries while still letting the
signal close opposite positions. Enable the filter only after out-of-sample
validation via the research harness.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from trading_bot.strategy.indicators import atr, ema

# Factor weights — they sum to 1.0 and are documented in the module docstring.
_WEIGHT_ALIGNMENT = 0.30
_WEIGHT_SLOPE = 0.20
_WEIGHT_ADX = 0.25
_WEIGHT_RSI = 0.15
_WEIGHT_VOLATILITY = 0.10

# ADX scaling: below WEAK there is no trend worth following; above STRONG the
# trend is established. In between the score scales linearly.
_ADX_WEAK = 15.0
_ADX_STRONG = 35.0

# RSI momentum band: the score ramps to full within 5 RSI points of the
# neutral line and decays once RSI passes OVEREXTENDED (a late entry after
# an exhausted move).
_RSI_OVEREXTENDED = 80.0
# ATR as a fraction of price: below MIN there is no room; above MAX the
# market is unstable.
_ATR_PCT_MIN = 0.0005
_ATR_PCT_MAX = 0.05


def _close(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _adx_di(
    highs: Sequence[Optional[float]],
    lows: Sequence[Optional[float]],
    closes: Sequence[Optional[float]],
    period: int,
) -> List[Optional[tuple[float, float, float]]]:
    """Wilder ADX with +DI and −DI, one ``(adx, plus_di, minus_di)`` per bar.

    ``None`` until enough smoothed values exist (roughly ``2 * period``).
    """
    if period < 1:
        raise ValueError(f"period must be >= 1, got {period!r}")
    n = len(closes)
    plus_dm: List[float] = []
    minus_dm: List[float] = []
    trs: List[float] = []
    prev_high: Optional[float] = None
    prev_low: Optional[float] = None
    prev_close: Optional[float] = None
    for i in range(n):
        high, low, close = highs[i], lows[i], closes[i]
        if high is None or low is None or close is None:
            prev_high = prev_low = prev_close = None
            plus_dm.append(0.0)
            minus_dm.append(0.0)
            trs.append(0.0)
            continue
        h, lo, c = float(high), float(low), float(close)
        if prev_close is None:
            tr = h - lo
            plus_dm.append(0.0)
            minus_dm.append(0.0)
        else:
            tr = max(h - lo, abs(h - prev_close), abs(lo - prev_close))
            up = h - prev_high if prev_high is not None else 0.0
            down = prev_low - lo if prev_low is not None else 0.0
            plus_dm.append(up if up > down and up > 0 else 0.0)
            minus_dm.append(down if down > up and down > 0 else 0.0)
        prev_high, prev_low, prev_close = h, lo, c
        trs.append(tr)

    def _wilder(values: List[float]) -> List[Optional[float]]:
        out: List[Optional[float]] = []
        smoothed: Optional[float] = None
        for i, value in enumerate(values):
            if i + 1 < period:
                out.append(None)
                continue
            if smoothed is None:
                smoothed = sum(values[: period]) / period
            else:
                smoothed = smoothed - smoothed / period + value / period
            out.append(smoothed)
        return out

    sm_tr = _wilder(trs)
    sm_plus = _wilder(plus_dm)
    sm_minus = _wilder(minus_dm)
    # DX per bar where the DI smoothing is ready, then Wilder-smooth DX over
    # that subseries; the offset maps ADX back to bar indices.
    dx_sub: List[float] = []
    dx_bar: List[int] = []
    for i in range(n):
        tr_value = sm_tr[i]
        plus_value = sm_plus[i]
        minus_value = sm_minus[i]
        if (
            tr_value is None or plus_value is None or minus_value is None
            or tr_value <= 0
        ):
            continue
        pdi = 100.0 * plus_value / tr_value
        mdi = 100.0 * minus_value / tr_value
        total = pdi + mdi
        dx_sub.append(100.0 * abs(pdi - mdi) / total if total > 0 else 0.0)
        dx_bar.append(i)
    adx_smoothed = _wilder(dx_sub)

    result: List[Optional[tuple[float, float, float]]] = [None] * n
    for j, adx_value in enumerate(adx_smoothed):
        if adx_value is None:
            continue
        bar_index = dx_bar[j]
        tr_value = sm_tr[bar_index]
        plus_value = sm_plus[bar_index]
        minus_value = sm_minus[bar_index]
        if (
            tr_value is None or tr_value <= 0
            or plus_value is None or minus_value is None
        ):
            continue
        # Store the DI percentages, not the raw smoothed DMs.
        result[bar_index] = (
            float(adx_value),
            100.0 * plus_value / tr_value,
            100.0 * minus_value / tr_value,
        )
    return result


def _rsi(closes: Sequence[Optional[float]], period: int) -> List[Optional[float]]:
    """Wilder RSI; ``None`` until ``period`` changes exist."""
    if period < 1:
        raise ValueError(f"period must be >= 1, got {period!r}")
    result: List[Optional[float]] = []
    avg_gain: Optional[float] = None
    avg_loss: Optional[float] = None
    gains: List[float] = []
    losses: List[float] = []
    prev: Optional[float] = None
    for close in closes:
        if close is None:
            result.append(None)
            continue
        value = float(close)
        if prev is None:
            result.append(None)
            prev = value
            continue
        change = value - prev
        gain = max(change, 0.0)
        loss = max(-change, 0.0)
        gains.append(gain)
        losses.append(loss)
        if avg_gain is None or avg_loss is None:
            if len(gains) < period:
                result.append(None)
                prev = value
                continue
            avg_gain = sum(gains) / period
            avg_loss = sum(losses) / period
        else:
            avg_gain = (avg_gain * (period - 1) + gain) / period
            avg_loss = (avg_loss * (period - 1) + loss) / period
        if avg_loss <= 0:
            # No losing changes: all-gain (RSI 100) or a flat series (50).
            result.append(100.0 if avg_gain > 0 else 50.0)
        else:
            rs = avg_gain / avg_loss
            result.append(100.0 - 100.0 / (1.0 + rs))
        prev = value
    return result


def signal_quality(
    bars: Sequence[Dict[str, Any]],
    side: str,
    *,
    ema_period: int = 200,
    ema_slope_lookback: int = 5,
    adx_period: int = 14,
    rsi_period: int = 14,
    atr_period: int = 14,
) -> Optional[Dict[str, Any]]:
    """Score the last closed bar's support for ``side`` ("buy"/"sell").

    Returns ``None`` when there is insufficient or invalid history (the
    caller should treat that as *no evidence*, i.e. a low-quality entry,
    rather than inventing a score). The returned dict carries ``score`` in
    ``[0, 1]`` and a ``factors`` breakdown for auditability.
    """
    normalized = str(side or "").strip().lower()
    if normalized not in {"buy", "sell"}:
        return None
    highs: List[Optional[float]] = []
    lows: List[Optional[float]] = []
    closes: List[Optional[float]] = []
    for bar in bars:
        try:
            highs.append(float(bar["high"]))
            lows.append(float(bar["low"]))
            closes.append(float(bar["close"]))
        except (KeyError, TypeError, ValueError):
            return None
    if len(closes) < max(ema_period + ema_slope_lookback + 1, 2 * adx_period + 2):
        return None

    ema_values = ema(closes, ema_period)
    ema_now = ema_values[-1]
    ema_past = ema_values[-1 - ema_slope_lookback]
    close_now = closes[-1]
    atr_values = atr(highs, lows, closes, atr_period)
    atr_now = atr_values[-1]
    adx_rows = _adx_di(highs, lows, closes, adx_period)
    adx_row = adx_rows[-1]
    rsi_values = _rsi(closes, rsi_period)
    rsi_now = rsi_values[-1]
    if (
        ema_now is None or ema_past is None or close_now is None
        or atr_now is None or atr_now <= 0 or adx_row is None or rsi_now is None
    ):
        return None

    sign = 1.0 if normalized == "buy" else -1.0
    breakdown: Dict[str, float] = {}

    # 1. Trend alignment: close beyond the long EMA in the trade direction.
    # Negative values mean the trade disagrees with the long trend, which is
    # zero support (not a negative factor) — the breakdown and the weighted
    # score must use the same clamped factor.
    distance_atr = sign * (close_now - ema_now) / atr_now
    alignment = max(_close(distance_atr / 2.0, -1.0, 1.0), 0.0)
    breakdown["alignment"] = round(alignment, 6)

    # 2. Trend slope: EMA moving with the trade, ATR-normalized.
    slope_atr = sign * (ema_now - ema_past) / (atr_now * ema_slope_lookback)
    slope = max(_close(slope_atr / 0.10, -1.0, 1.0), 0.0)
    breakdown["slope"] = round(slope, 6)

    # 3. Directional strength: ADX level with +DI/−DI agreement.
    adx_value, plus_di, minus_di = adx_row
    directional = sign * (plus_di - minus_di)
    level = _close((adx_value - _ADX_WEAK) / (_ADX_STRONG - _ADX_WEAK), 0.0, 1.0)
    adx_score = level if directional > 0 else 0.0
    breakdown["adx"] = round(adx_score, 6)

    # 4. Momentum position: RSI inside the momentum band, penalized late.
    rsi_position = (rsi_now - 50.0) * sign  # > 0 agrees with the trade
    if rsi_position <= 0:
        rsi_score = 0.0
    else:
        ramp = _close(rsi_position / 5.0, 0.0, 1.0)
        # Symmetric overextension: longs are late above 80, shorts are late
        # below 20 (100 - 80).
        overextended_at = _RSI_OVEREXTENDED if sign > 0 else 100.0 - _RSI_OVEREXTENDED
        excess = max(0.0, (rsi_now - overextended_at) * sign)
        decay = _close(1.0 - excess / 20.0, 0.0, 1.0) if excess > 0 else 1.0
        rsi_score = ramp * decay
    breakdown["rsi"] = round(rsi_score, 6)

    # 5. Volatility sanity: ATR% neither negligible nor extreme.
    atr_pct = atr_now / close_now
    if atr_pct < _ATR_PCT_MIN:
        volatility = 0.0
    elif atr_pct > _ATR_PCT_MAX:
        volatility = 0.0
    else:
        room = _close(atr_pct / 0.005, 0.0, 1.0)  # full credit at 0.5% ATR
        instability = _close((atr_pct - 0.02) / 0.03, 0.0, 1.0)
        volatility = room * (1.0 - 0.5 * instability)
    breakdown["volatility"] = round(volatility, 6)

    score = (
        _WEIGHT_ALIGNMENT * alignment
        + _WEIGHT_SLOPE * slope
        + _WEIGHT_ADX * adx_score
        + _WEIGHT_RSI * rsi_score
        + _WEIGHT_VOLATILITY * volatility
    )
    return {
        "score": round(_close(score, 0.0, 1.0), 6),
        "factors": breakdown,
        "context": {
            "adx": round(adx_value, 4),
            "plus_di": round(plus_di, 4),
            "minus_di": round(minus_di, 4),
            "rsi": round(rsi_now, 4),
            "atr_pct": round(atr_pct, 8),
        },
    }


def mean_reversion_quality(
    bars, side, *, rsi_period=14, bb_period=20, bb_stddev=2.0, atr_period=14,
):
    normalized = str(side or "").strip().lower()
    if normalized not in {"buy", "sell"}:
        return None
    closes=[]; highs=[]; lows=[]
    for bar in bars:
        try:
            closes.append(float(bar["close"]))
            highs.append(float(bar["high"]))
            lows.append(float(bar["low"]))
        except (KeyError, TypeError, ValueError):
            return None
    if len(closes) < max(bb_period, rsi_period + 1, atr_period + 1):
        return None
    from trading_bot.strategy.indicators import bollinger_bands, rsi, atr
    mid, upper, lower = bollinger_bands(closes, bb_period, bb_stddev)
    rsi_values = rsi(closes, rsi_period)
    atr_values = atr(highs, lows, closes, atr_period)
    if mid[-1] is None or upper[-1] is None or lower[-1] is None:
        return None
    if rsi_values[-1] is None or atr_values[-1] is None or atr_values[-1] <= 0:
        return None
    price = closes[-1]
    band_width = max(upper[-1] - lower[-1], 1e-12)
    if normalized == "buy":
        depth = max(0.0, (lower[-1] - price) / band_width + 0.5)
        rsi_ext = max(0.0, (30.0 - rsi_values[-1]) / 30.0)
    else:
        depth = max(0.0, (price - upper[-1]) / band_width + 0.5)
        rsi_ext = max(0.0, (rsi_values[-1] - 70.0) / 30.0)
    depth = min(1.0, depth)
    rsi_ext = min(1.0, rsi_ext)
    atr_pct = atr_values[-1] / price if price else 0.0
    vol = 1.0 if 0.0005 <= atr_pct <= 0.05 else 0.0
    score = (depth + rsi_ext + vol) / 3.0
    return {"score": round(max(0.0, min(1.0, score)), 6), "factors": {"depth": round(depth,6), "rsi_extreme": round(rsi_ext,6), "volatility": round(vol,6)}, "context": {"rsi": round(rsi_values[-1],4), "atr_pct": round(atr_pct,8)}}
