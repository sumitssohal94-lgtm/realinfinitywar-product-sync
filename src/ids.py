"""Your own product codes and the Google Merchant Center fields that go with every upload.

A product's code is made from its AliExpress listing (and design), so the same item always gets
the same code, but the code itself means nothing outside your store: nobody can look it up on
AliExpress. It is used as the product's SKU (which the shop shows) and as its MPN for Google."""
import hashlib

_LETTERS = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"     # no 0/O or 1/I, so codes are easy to read


def product_code(cfg, product_id, design_values=()):
    """For example 'RIW-7KQ2M9XA'. Stable: the same listing and design always gives the same code."""
    prefix = (cfg.get("google") or {}).get("mpn_prefix", "RIW")
    key = str(product_id) + "|" + "|".join(sorted(str(v) for v in design_values))
    number = int.from_bytes(hashlib.sha1(key.encode()).digest()[:5], "big")
    code = ""
    for _ in range(8):
        number, rest = divmod(number, 32)
        code = _LETTERS[rest] + code
    return f"{prefix}-{code}"


def variant_code(code, n):
    return f"{code}-{n:02d}"


def google_fields(cfg, category_paths):
    """Brand, condition, and for clothing the gender and age group Google asks for, read from
    the store categories the product is filed under (Men / Women / Kids)."""
    rules = cfg.get("google") or {}
    fields = {"brand": rules.get("brand", ""), "condition": rules.get("condition", "new")}
    tops = {p.split(" > ")[0] for p in category_paths}
    if "Kids" in tops:
        fields["age_group"] = "kids"
        boys = any(p.startswith("Kids > Boys") for p in category_paths)
        girls = any(p.startswith("Kids > Girls") for p in category_paths)
        fields["gender"] = "male" if boys and not girls else "female" if girls and not boys else "unisex"
    elif tops & {"Men", "Women"}:
        fields["age_group"] = "adult"
        fields["gender"] = "unisex" if {"Men", "Women"} <= tops else "male" if "Men" in tops else "female"
    return fields


def google_meta(fields, mpn):
    """The fields as product data, where the feed plugin can pick them up."""
    meta = [{"key": "_riw_mpn", "value": mpn}]
    meta += [{"key": f"_riw_{name}", "value": value} for name, value in fields.items() if value]
    return meta
