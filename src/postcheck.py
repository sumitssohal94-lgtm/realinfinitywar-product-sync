"""After an upload: a look at the new products as shoppers will see them.

For each product just uploaded: it is live, has a price and photos, its options have real names and
each colour its own photo, clothing with sizes has a size chart, and its page opens."""
import html
import re

import requests

from . import variants

CODE = re.compile(r"^([a-z]{0,3}\d{2,}|[A-Z]|\d{1,3}|[a-z]{1,4}\d+[a-z]?)$", re.I)


def check_product(woo, product_id, paths):
    p = woo._req("GET", f"products/{product_id}")
    name = html.unescape(p.get("name", ""))
    problems = []
    if p.get("status") != "publish":
        problems.append(f"status {p.get('status')}")
    if not p.get("images"):
        problems.append("no photo")
    if p.get("type") == "variable":
        vars_ = woo._req("GET", f"products/{product_id}/variations", params={"per_page": 100})
        if not any(float(v.get("price") or 0) > 0 for v in vars_):
            problems.append("no price on any option")
        names = [a["option"] for v in vars_ for a in v.get("attributes") or []
                 if not variants.is_size_attr(a.get("name", ""))]
        codes = sorted({n for n in names if CODE.match(n.strip())})
        if codes:
            problems.append(f"option names that look like codes: {', '.join(codes[:5])}")
        colour = [v for v in vars_ if any(re.search(r"colou?r|design|character|style", a.get("name", ""), re.I)
                                          for a in v.get("attributes") or [])]
        if colour and any(not (v.get("image") or {}).get("id") for v in colour):
            problems.append("some colours have no photo of their own")
        skus = [{"props": [{"name": a["name"], "value": a["option"]} for a in v.get("attributes") or []]} for v in vars_]
        cat_paths = [paths.get(c["id"], c.get("name", "")) for c in p.get("categories") or []]
        if variants.needs_chart(cat_paths, skus, name) and variants.MARK_START not in (p.get("description") or ""):
            problems.append("clothing without a size chart")
    elif not float(p.get("price") or 0):
        problems.append("no price")
    try:
        r = requests.get(p.get("permalink", ""), timeout=30, headers={"User-Agent": "Mozilla/5.0 (riw-check)"})
        if r.status_code != 200:
            problems.append(f"page answered {r.status_code}")
    except Exception as e:
        problems.append(f"page didn't open ({str(e)[:60]})")
    return name, p.get("permalink", ""), problems


def check(woo, product_ids):
    """(lines for the log, number with problems)."""
    from .merchant import category_paths
    paths = category_paths(woo.categories())
    lines, bad = [], 0
    for pid in product_ids:
        try:
            name, link, problems = check_product(woo, pid, paths)
        except Exception as e:
            lines.append(f"{pid}: couldn't check ({str(e)[:80]})")
            bad += 1
            continue
        if problems:
            bad += 1
            lines.append(f"{name[:60]} ({link}): " + "; ".join(problems))
    return lines, bad


def main():
    """CHECK_PRODUCTS: store product IDs separated by commas, or since:YYYY-MM-DD."""
    from .repair import store_products
    from .util import env
    from .woo import Woo
    woo = Woo(env("WC_URL"), env("WC_KEY"), env("WC_SECRET"))
    ids = [p["id"] for p in store_products(woo, env("CHECK_PRODUCTS"))]
    lines, bad = check(woo, ids)
    for line in lines:
        print("  " + line)
    print(f"[check] {len(ids)} products checked: " + ("all fine" if not bad else f"{bad} need a look"))


if __name__ == "__main__":
    main()
