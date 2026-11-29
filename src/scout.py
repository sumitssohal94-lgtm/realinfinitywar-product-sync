"""Find AliExpress products worth adding and list them in the Review sheet."""
import json
from collections import Counter
from datetime import datetime, timezone

from . import ai
from .aliexpress import (AliExpress, parse_freight, parse_product, parse_search,
                         pick_shipping, select_skus)
from .auth import ensure_token
from .pricing import margin, price_for
from .sheet import Sheet
from .util import dump_debug, env, load_config, sheet_text
from .woo import Woo


class Skip(Exception):
    pass


def variant_summary(skus):
    names = {}
    for s in skus:
        for p in s["props"]:
            names.setdefault(p["name"], set()).add(p["value"])
    return "; ".join(f"{n}: {', '.join(sorted(v)[:12])}" for n, v in names.items())


def evaluate(ae, cfg, candidate, categories, api_key, debug_count):
    f, store = cfg["filters"], cfg["store"]
    pid = candidate["product_id"]
    raw = ae.product_get(pid, store["ship_to_country"], store["currency"], store["language"])
    if debug_count < 3:
        dump_debug(f"product_{pid}", raw)
    p = parse_product(raw)
    p["product_id"] = p["product_id"] or pid

    title_lower = (p["title"] or candidate["title"]).lower()
    if any(w.lower() in title_lower for w in f["title_blocklist"]):
        raise Skip("blocked word in title")
    if f["store_whitelist"] and p["store_id"] not in {str(s) for s in f["store_whitelist"]}:
        raise Skip("store not on whitelist")
    if p["store_id"] in {str(s) for s in f["store_blacklist"]}:
        raise Skip("store blacklisted")
    rating = p["rating"] if p["rating"] is not None else candidate["rating"]
    if rating is not None and rating < f["min_rating"]:
        raise Skip("rating too low")
    orders = p["orders"] if p["orders"] is not None else candidate["orders"]
    if orders is not None and orders < f["min_orders"]:
        raise Skip("too few orders")

    skus = select_skus(p["skus"], cfg)
    if not skus:
        raise Skip("out of stock")
    cheapest = min(skus, key=lambda s: s["price"])
    if not f["cost_min"] <= cheapest["price"] <= f["cost_max"]:
        raise Skip("cost outside range")

    try:
        freight_raw = ae.freight(pid, cheapest["sku_id"], store["ship_to_country"], store["currency"])
        if debug_count < 3:
            dump_debug(f"freight_{pid}", freight_raw)
        ship = pick_shipping(parse_freight(freight_raw), f["max_delivery_days"])
    except Exception as e:
        print(f"  freight lookup failed for {pid}: {e}")
        ship = None
    if not ship:
        raise Skip("no shipping within delivery limit")

    price, _ = price_for(cheapest["price"], ship["fee"], cfg["pricing"])
    base = cheapest["price"] + ship["fee"]

    variant_images = []
    for s in skus:
        for prop in s["props"]:
            if prop["image"] and prop["image"] not in variant_images:
                variant_images.append(prop["image"])
    to_check = list(dict.fromkeys(p["images"] + variant_images))[: cfg["ai"]["max_images_per_product"]]

    review = ai.review(cfg["ai"]["provider"], api_key, cfg["ai"]["model"], store["description"], p["title"],
                       variant_summary(skus), price, categories, to_check)
    if review["fit_score"] < f["min_fit_score"]:
        raise Skip("low fit score")
    clean = review["clean_images"]
    gallery = [u for u in clean if u in p["images"]][: cfg["images"]["max_gallery"]]
    clean_variants = [u for u in clean if u in variant_images]
    if len(set(gallery + clean_variants)) < f["min_clean_images"]:
        raise Skip("not enough clean photos")
    if not gallery:
        gallery = clean_variants[:1]

    data = {
        "product_id": pid, "shipping": ship["fee"], "ship_method": ship["method"], "ship_days": ship["days"],
        "suggested_price": price, "cost_snapshot": cheapest["price"], "title": review.get("title") or p["title"],
        "description_html": review.get("description_html", ""), "category": review.get("category", ""),
        "gallery": gallery, "variant_images": clean_variants,
    }
    link = f"https://www.aliexpress.com/item/{pid}.html"
    return {
        "Approve": "FALSE",
        "Status": "NEW",
        "Image": f'=IMAGE("{gallery[0]}")',
        "Title": sheet_text(data["title"]),
        "Price": price,
        "Cost+Ship": round(base, 2),
        "Margin": f"{margin(price, base):.0%}",
        "Fit": review["fit_score"],
        "Orders": orders if orders is not None else "",
        "Rating": rating if rating is not None else "",
        "Store": sheet_text(p["store_name"] or p["store_id"]),
        "Clean photos": f"{len(set(gallery + clean_variants))}/{review['photos_checked']}",
        "Brand risk": review.get("brand_risk", ""),
        "AI note": sheet_text(review.get("fit_reason", "")),
        "AliExpress": f'=HYPERLINK("{link}","Open")',
        "Product ID": "'" + pid,
        "Category": data["category"],
        "Store link": "",
        "Found": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "Data": json.dumps(data, separators=(",", ":")),
    }


def main():
    cfg = load_config()
    sheet = Sheet(env("GOOGLE_SERVICE_ACCOUNT_JSON"), env("SHEET_ID"))
    try:
        run(cfg, sheet)
    except Exception as e:
        sheet.log("find", f"FAILED: {e}")
        raise


def run(cfg, sheet):
    store, search = cfg["store"], cfg["search"]
    ae = AliExpress(env("AE_APP_KEY"), env("AE_APP_SECRET"), ensure_token())
    woo = Woo(env("WC_URL"), env("WC_KEY"), env("WC_SECRET"))
    categories = sorted({c["name"] for c in woo.categories() if c["name"] != "Uncategorized"})
    api_key = env("GEMINI_API_KEY" if cfg["ai"]["provider"] == "gemini" else "ANTHROPIC_API_KEY")

    known = sheet.product_ids()
    pool = {}
    for qi, query in enumerate(search["queries"]):
        for page in range(1, search["pages_per_query"] + 1):
            raw = ae.text_search(query, store["ship_to_country"], store["currency"], page,
                                 search["page_size"], search.get("sort_by"))
            if qi == 0 and page == 1:
                dump_debug("search_first_query", raw)
            for item in parse_search(raw):
                if item["product_id"] in known or item["product_id"] in pool:
                    continue
                if item["orders"] is not None and item["orders"] < cfg["filters"]["min_orders"]:
                    continue
                pool[item["product_id"]] = item

    candidates = sorted(pool.values(), key=lambda c: c["orders"] or 0, reverse=True)
    candidates = candidates[: search["candidates_per_run"]]
    reasons, rows = Counter(), []
    for n, cand in enumerate(candidates):
        print(f"Checking {cand['product_id']} {cand['title'][:60]}")
        try:
            rows.append(evaluate(ae, cfg, cand, categories, api_key, n))
        except Skip as s:
            reasons[str(s)] += 1
        except Exception as e:
            reasons["error"] += 1
            print(f"  error: {e}")

    rows.sort(key=lambda r: r["Fit"], reverse=True)
    rows = rows[: search["max_new_rows_per_run"]]
    sheet.add_rows(rows)
    skipped = ", ".join(f"{k}: {v}" for k, v in reasons.most_common()) or "none"
    sheet.log("find", f"{len(pool)} new search results, {len(candidates)} checked, "
                      f"{len(rows)} added to Review. Skipped - {skipped}")


if __name__ == "__main__":
    main()
