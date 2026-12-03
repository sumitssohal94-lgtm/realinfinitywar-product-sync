import math


def _ending(price, ending):
    if not ending:
        return round(price, 2)
    whole = math.floor(price)
    candidate = round(whole + ending, 2)
    if candidate < round(price, 2):
        candidate = round(whole + 1 + ending, 2)
    return candidate


def price_for(cost, shipping, rules):
    """Returns (price, compare_at or None) for one variant."""
    base = float(cost) + float(shipping or 0)
    band = next(b for b in rules["bands"] if base <= b["max_base"])
    price = base * band["multiplier"] + band.get("add", 0)
    price = max(price, base / (1 - rules["min_margin"]), rules.get("min_price", 0), band.get("min_price", 0))
    price = _ending(price, rules.get("ending"))
    mult = rules.get("compare_at_multiplier") or 0
    compare = _ending(price * mult, rules.get("ending")) if mult > 1 else None
    return price, compare


def scaled(price, ratio, rules):
    """Apply your manual price change in the sheet to every variant."""
    if abs(ratio - 1) < 0.005:
        return price
    return _ending(price * ratio, rules.get("ending"))


def margin(price, base):
    return round((price - base) / price, 3) if price else 0
