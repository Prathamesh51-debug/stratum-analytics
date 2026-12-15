"""Finite, scaled arithmetic for dataset operations at extreme magnitudes."""
import math
import sys
from decimal import Decimal, InvalidOperation
from fractions import Fraction

import numpy as np
import pandas as pd


def parse_numbers(series):
    """Keep native integer precision; use Python's correctly rounded float parser.

    pandas' fast decimal parser can erase subnormals or shift ordinary scientific
    notation by an ulp, which defeats a lossless round-trip check.
    """
    result = pd.to_numeric(series, errors="coerce")
    if not pd.api.types.is_integer_dtype(result):
        def parse(value):
            try:
                return float(value) if not pd.isna(value) else np.nan
            except (ValueError, TypeError, OverflowError):
                return np.nan
        result = pd.Series([parse(value) for value in series], index=series.index, dtype="float64")
    return result


def finite_values(series):
    values = parse_numbers(series)
    return values.replace([np.inf, -np.inf], np.nan).dropna()


def lossless_numeric_mask(original, parsed):
    """Check decimal round trips, including integer identity and underflow."""
    def preserved(source, value):
        if pd.isna(source):
            return True
        try:
            return not pd.isna(value) and math.isfinite(float(value)) and Decimal(str(source).strip()) == Decimal(str(value))
        except (InvalidOperation, ValueError, TypeError, OverflowError):
            return False
    return pd.Series([preserved(a, b) for a, b in zip(original, parsed)], index=original.index)


def stable_quantile(series, probability):
    return _order_quantile(_ordered_values(series), probability)


def stable_std(series):
    values, scale = _centered_scaled(finite_values(series))
    if len(values) < 2:
        return None
    mean = math.fsum(values) / len(values)
    result = math.sqrt(math.fsum((float(value) - mean) ** 2 for value in values) / (len(values) - 1)) * scale
    return result if math.isfinite(result) else None


def _centered_scaled(values):
    """Subtract a nearby anchor before scaling to preserve tiny differences.

    Scaling a large offset first can erase variation by rounding every value to
    the same float. Native integer differences are calculated exactly. A wide
    float range uses a scaled fallback when direct subtraction overflows.
    """
    if values.empty:
        raise ValueError("Choose a column with finite numeric values.")
    raw = [int(value) for value in values] if pd.api.types.is_integer_dtype(values) else [float(value) for value in values]
    anchor = raw[0]
    differences = [value - anchor for value in raw]
    if not all(math.isfinite(value) for value in differences):
        scale = max(abs(value) for value in raw) or 1.0
        differences = [value / scale - anchor / scale for value in raw]
        return differences, scale
    scale = max(abs(value) for value in differences) or 1.0
    return [value / scale for value in differences], scale


def stable_correlation(left, right):
    pairs = pd.concat([parse_numbers(left), parse_numbers(right)], axis=1).replace([np.inf, -np.inf], np.nan).dropna()
    if len(pairs) < 2:
        return None
    centered = []
    for index in range(2):
        values = pairs.iloc[:, index]
        normalized, _ = _centered_scaled(values)
        mean = math.fsum(normalized) / len(normalized)
        differences = [value - mean for value in normalized]
        spread = math.sqrt(math.fsum(value * value for value in differences))
        if not spread:
            return None
        centered.append([value / spread for value in differences])
    return max(-1.0, min(1.0, math.fsum(a * b for a, b in zip(*centered))))


def safe_sum(series):
    values = finite_values(series)
    if values.empty:
        return 0.0
    try:
        result = float(_original_sum(values))
    except OverflowError as exc:
        raise ValueError("The total exceeds the supported finite numeric range.") from exc
    if not math.isfinite(result):
        raise ValueError("The total exceeds the supported finite numeric range.")
    return result


def _original_sum(values):
    if pd.api.types.is_integer_dtype(values):
        return sum(int(value) for value in values)
    try:
        return math.fsum(values)
    except OverflowError:
        # An intermediate float total can overflow before later cancellation.
        # Exact accumulation preserves small residuals as well as large terms.
        return sum((Fraction(float(value)) for value in values), Fraction())


def _scaled(series):
    values = finite_values(series)
    if values.empty:
        raise ValueError("Choose a column with finite numeric values.")
    scale = max(abs(float(values.min())), abs(float(values.max()))) or 1.0
    return values.astype("float64") / scale, scale


def stable_mean(series):
    values = finite_values(series)
    if values.empty:
        raise ValueError("Choose a column with finite numeric values.")
    # Divide an exact fallback total before converting to float: a finite mean
    # can exist even when the total itself exceeds the float range.
    return float(_original_sum(values) / len(values))


def stable_median(series):
    return _order_quantile(_ordered_values(series), .5)


def _ordered_values(series):
    values = finite_values(series)
    if values.empty:
        raise ValueError("Choose a column with finite numeric values.")
    return np.sort(values.to_numpy(dtype="float64"))


def _order_quantile(ordered, probability):
    # Keep original order statistics: normalizing the entire distribution by
    # one extreme value can erase its much smaller median and quartiles.
    position = (len(ordered) - 1) * probability
    index = math.floor(position)
    fraction = position - index
    left = float(ordered[index])
    if not fraction:
        return left
    right = float(ordered[index + 1])
    # Interpolate only these two values exactly before one final float rounding.
    # Halving subnormals first can erase them; adding large endpoints first can
    # overflow even when their interpolated result remains representable.
    weight = Fraction(fraction)
    return float(Fraction(left) * (1 - weight) + Fraction(right) * weight)


def scaled_bounds(series, method):
    if method == "zscore":
        values, scale = _scaled(series)
        mean = math.fsum(values) / len(values)
        deviation = math.sqrt(math.fsum((float(value) - mean) ** 2 for value in values) / len(values))
        low, high = mean - 3 * deviation, mean + 3 * deviation
    else:
        ordered = _ordered_values(series)
        lower, upper = _order_quantile(ordered, .25), _order_quantile(ordered, .75)
        scale = max(abs(lower), abs(upper)) or 1.0
        lower, upper = lower / scale, upper / scale
        low, high = lower - 1.5 * (upper - lower), upper + 1.5 * (upper - lower)
    limit = sys.float_info.max / scale
    return float(max(-limit, min(limit, low))) * scale, float(max(-limit, min(limit, high))) * scale
