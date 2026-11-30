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
    seen = {}
    for (a, b), n in pairs.items():      # for judging the rule: the strongest pairings, whatever their direction
        if totals[a] >= 5 and totals[b] > totals[a]:
            seen.setdefault(a, []).append(f"{b} {n * 100 // totals[a]}%")
    print("TAG PAIRS: " + " | ".join(f"{a} ({totals[a]}): {', '.join(sorted(v, key=lambda x: -int(x.rsplit(' ', 1)[1][:-1]))[:4])}"
                                     for a, v in sorted(seen.items(), key=lambda kv: -totals[kv[0]])))
    counts = {c["id"]: c["count"] for c in cats}
    print("CATEGORIES THE AI MAY USE: " + " | ".join(f"{p} ({counts[i]})" for p, i in catalog.paths.items()))
    print("CATEGORIES LEFT OUT: " + " | ".join(sorted(set(catalog_all(cats)) - set(catalog.paths))))
    print(f"TAGS ({len(tags)}): " + " | ".join(f"{t['name']} ({t['count']})" for t in tags[:150]))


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
    check("Google Sheet", sheet)
    check("WooCommerce", woocommerce)
    check("SEO plugin", seo_plugin)
    check("AI", ai_key)
    check("AliExpress", aliexpress)
    sys.exit(0 if all(results) else 1)
