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


def sheet():
    from .sheet import Sheet
    s = Sheet(env("GOOGLE_SERVICE_ACCOUNT_JSON"), env("SHEET_ID"))
    s.log("check", "Connection test OK")
    return "Review and Log tabs ready"


def ai_key():
    from .ai import _call_anthropic, _call_gemini
    cfg = load_config()["ai"]
    if cfg["provider"] == "gemini":
        _call_gemini(env("GEMINI_API_KEY"), cfg["model"], [("text", 'Reply with {"ok": true}')])
    else:
        _call_anthropic(env("ANTHROPIC_API_KEY"), cfg["model"], [("text", "Say OK")])
    return f"{cfg['provider']} key works"


if __name__ == "__main__":
    check("Google Sheet", sheet)
    check("WooCommerce", woocommerce)
    check("AI", ai_key)
    check("AliExpress", aliexpress)
    sys.exit(0 if all(results) else 1)
