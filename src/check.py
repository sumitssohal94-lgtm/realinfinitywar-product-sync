"""'Test connections' workflow: checks every key and prints what to fix."""
import os
import sys

import requests

from .util import load_config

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
    ae = AliExpress(os.environ["AE_APP_KEY"], os.environ["AE_APP_SECRET"], ensure_token())
    found = parse_search(ae.text_search("superhero keychain", cfg["ship_to_country"], cfg["currency"], 1, 5))
    return f"search works, {len(found)} results"


def woocommerce():
    from .woo import Woo
    woo = Woo(os.environ["WC_URL"], os.environ["WC_KEY"], os.environ["WC_SECRET"])
    return f"{len(woo.categories())} product categories found"


def sheet():
    from .sheet import Sheet
    s = Sheet(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"], os.environ["SHEET_ID"])
    s.log("check", "Connection test OK")
    return "Review and Log tabs ready"


def anthropic():
    r = requests.post("https://api.anthropic.com/v1/messages", timeout=60, headers={
        "x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }, json={"model": load_config()["ai"]["model"], "max_tokens": 5,
             "messages": [{"role": "user", "content": "Say OK"}]})
    if r.status_code != 200:
        raise RuntimeError(f"{r.status_code}: {r.text[:200]}")
    return "AI key works"


if __name__ == "__main__":
    check("Google Sheet", sheet)
    check("WooCommerce", woocommerce)
    check("AI (Anthropic)", anthropic)
    check("AliExpress", aliexpress)
    sys.exit(0 if all(results) else 1)
