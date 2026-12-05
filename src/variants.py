"""Variant clean-up: real colour names, a photo per colour, readable sizes, one price per colour
and a size chart. Used by the upload for new products and by the repair tool for products
already in the store (VARIANT_ACTION=raw|dry|fix, VARIANT_PRODUCTS=ids or 'since:YYYY-MM-DD')."""
import json
import re

from .aliexpress import AliExpress
from .auth import ensure_token
from .util import env, find_key, load_config
from .woo import Woo


IMG = re.compile(r"https?://[^\"' >]+?\\.(?:jpg|jpeg|png|webp)")


def raw(ae, woo, cfg, store_id):
    p = woo._req("GET", f"products/{store_id}")
    pid = next((m["value"] for m in p["meta_data"] if m["key"] == "_ae_product_id"), None)
    store = cfg["store"]
    r = ae.product_get(pid, store["ship_to_country"], store["currency"], store["language"])
    base = find_key(r, "ae_item_base_info_dto") or {}
    print(f"Store {store_id} -> AliExpress {pid}")
    print("base keys:", sorted(base.keys()))
    for k in ("detail", "mobile_detail"):
        v = str(base.get(k) or "")
        imgs = IMG.findall(v)[:20]
        print(f"{k}: {len(v)} chars; images: {imgs}")
        print(f"{k} text: {re.sub(r'<[^>]+>', ' ', v)[:1500]}")
    sku_block = find_key(r, "ae_item_sku_info_dtos")
    print("first skus:", json.dumps(sku_block, ensure_ascii=False)[:3000])
    print("top keys:", sorted((find_key(r, "result") or {}).keys()))


def main():
    cfg = load_config()
    ae = AliExpress(env("AE_APP_KEY"), env("AE_APP_SECRET"), ensure_token())
    woo = Woo(env("WC_URL"), env("WC_KEY"), env("WC_SECRET"))
    action = env("VARIANT_ACTION", required=False) or "dry"
    ids = [i.strip() for i in (env("VARIANT_PRODUCTS", required=False) or "").split(",") if i.strip()]
    if action == "raw":
        for i in ids:
            raw(ae, woo, cfg, i)
        return


if __name__ == "__main__":
    main()
