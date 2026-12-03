"""'Test connections' workflow: checks every key and prints what to fix."""
import json
import sys

from .util import env, load_config

results = []


def check(name, fn):
    try:
        detail = fn()
        results.append(True)
        print(f"OK    {name}: {detail}")
    except Exception as e:
        results.append(False)
        print(f"FAIL  {name}: {e}")


def aliexpress():
    from .aliexpress import AliExpress, parse_search
    from .auth import ensure_token
    cfg = load_config()["store"]
    ae = AliExpress(env("AE_APP_KEY"), env("AE_APP_SECRET"), ensure_token())
    raw = ae.text_search("superhero keychain", cfg["ship_to_country"], cfg["currency"], 1, 5)
    found = parse_search(raw)
    if not found:
        return "search answered but 0 products parsed; reply starts: " + json.dumps(raw)[:400]
    return f"search works, {len(found)} results, e.g. {found[0]['title'][:60]!r}"


def woocommerce():
    from .woo import Woo
    woo = Woo(env("WC_URL"), env("WC_KEY"), env("WC_SECRET"))
    return f"{len(woo.categories())} product categories found"


def seo_plugin():
    from .woo import Woo
    plugin = Woo(env("WC_URL"), env("WC_KEY"), env("WC_SECRET")).seo_plugin()
    if plugin == "none":
        raise RuntimeError("no SEO plugin detected on the store (Yoast, Rank Math, SEOPress or All in One SEO)")
    return f"{plugin} detected"


def sheet():
    from .sheet import Sheet
    s = Sheet(env("GOOGLE_SERVICE_ACCOUNT_JSON"), env("SHEET_ID"))
    s.log("check", "Connection test OK")
    return "Review and Log tabs ready"


def ai_key():
    from .ai import _call
    cfg = load_config()["ai"]
    for model in dict.fromkeys((cfg["vision_model"], cfg["copy_model"])):
        _call(env("ANTHROPIC_API_KEY"), model, [{"type": "text", "text": 'Reply with exactly this JSON: {"ok": true}'}], max_tokens=2000)
    return f"Claude key works ({cfg['vision_model']} for photos, {cfg['copy_model']} for SEO copy)"


def catalog():
    """Print the store's categories and most-used tags (run with the 'catalog' option)."""
    from .woo import Woo
    woo = Woo(env("WC_URL"), env("WC_KEY"), env("WC_SECRET"))
    from .catalog import Catalog, tag_key, term_name
    from .util import load_config
    cats, tags = woo.categories(), woo.tags()
    totals, pairs = woo.tag_habits()
    catalog = Catalog(cats, tags, load_config(), (totals, pairs))
    names = {}
    for t in tags:
        names.setdefault(tag_key(t["name"]), term_name(t))
    print("TAG HABITS: " + " | ".join(
        f"{names.get(k, k)} ({totals.get(names.get(k, k), 0)}) -> {', '.join(v)}" for k, v in catalog.companions.items()))
    counts = {c["id"]: c["count"] for c in cats}
    print("CATEGORIES THE AI MAY USE: " + " | ".join(f"{p} ({counts[i]})" for p, i in catalog.paths.items()))
    print("CATEGORIES LEFT OUT: " + " | ".join(sorted(set(catalog_all(cats)) - set(catalog.paths))))
    print(f"TAGS ({len(tags)}): " + " | ".join(f"{t['name']} ({t['count']})" for t in tags[:150]))
    points = woo.price_points()
    paths = {i: p for p, i in catalog.all_paths.items()}

    def spread(prices):
        prices = sorted(prices)
        pick = lambda q: prices[min(len(prices) - 1, int(q * len(prices)))]
        return f"n={len(prices)} low={prices[0]:.2f} q1={pick(0.25):.2f} median={pick(0.5):.2f} q3={pick(0.75):.2f} high={prices[-1]:.2f}"

    print(f"CURRENCY: {woo.currency()}")
    print("PRICES TODAY: " + " | ".join(f"{paths[i]}: {spread(v)}" for i, v in sorted(points.items(), key=lambda kv: paths.get(kv[0], "~"))
                                        if i in paths and len(v) >= 8))


def catalog_all(cats):
    """Every category path, including the ones the AI is told not to use."""
    from .catalog import SEP, term_name
    by_id = {c["id"]: c for c in cats}

    def path(c):
        parent = by_id.get(c["parent"])
        return (path(parent) + SEP if parent else "") + term_name(c)

    return [path(c) for c in cats]


if __name__ == "__main__":
    if env("SHOW_CATALOG", required=False):
        catalog()
        sys.exit(0)
    if env("SHOW_PROBE", required=False):
        from . import probe
        {"photos": probe.photos_report, "sheet": probe.sheet_report, "pricing": probe.pricing_report, "links": probe.links_report}.get(env("SHOW_PROBE"), probe.main)()
        sys.exit(0)
    check("Google Sheet", sheet)
    check("WooCommerce", woocommerce)
    check("SEO plugin", seo_plugin)
    check("AI", ai_key)
    check("AliExpress", aliexpress)
    sys.exit(0 if all(results) else 1)
