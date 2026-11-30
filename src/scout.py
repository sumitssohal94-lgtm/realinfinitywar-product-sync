"""Find AliExpress products worth adding and list them in the Review sheet."""
import json
import math
import time
from collections import Counter
from datetime import datetime, timezone
from itertools import zip_longest

from . import ai
from .aliexpress import (AliExpress, parse_freight, parse_product, parse_search,
                         pick_shipping, select_skus)
from .auth import ensure_token
from .catalog import Catalog, term_name
from .dedupe import PER_FIND, Memory, history_line
from .pricing import margin, price_for
from .sheet import DrySheet, Sheet
from .util import dump_debug, env, load_config, shape, sheet_text, to_float
from .woo import Woo


class Skip(Exception):
    """This product isn't suggested. temporary=True means we couldn't tell (a lookup
    failed), so it may be tried again later and must not count against the product."""

    def __init__(self, reason, detail="", temporary=False, link=""):
        super().__init__(reason)
        self.detail = detail
        self.temporary = temporary
        self.link = link            # the store product it duplicates, when that is the reason


def variant_summary(skus):
    names = {}
    for s in skus:
        for p in s["props"]:
            names.setdefault(p["name"], set()).add(p["value"])
    return "; ".join(f"{n}: {', '.join(sorted(v)[:12])}" for n, v in names.items())


def run_settings(cfg):
    """Settings for this run: what you asked for in chat wins over config.yaml."""
    search = cfg["search"]
    asked = [q.strip() for q in (env("RUN_QUERIES", required=False) or "").split(";") if q.strip()]
    count = int(env("RUN_COUNT", required=False) or 0)
    queries = asked or search["queries"]
    rows = count or search["max_new_rows_per_run"]
    candidates = min(max(rows * 3, 10), 300) if count else search["candidates_per_run"]
    pages = search["pages_per_query"]
    if count:
        pages = min(max(math.ceil(candidates * 1.5 / (len(queries) * search["page_size"])), 1), 10)
    return {"queries": queries, "rows": rows, "candidates": candidates, "pages": pages}


def evaluate(ae, cfg, candidate, catalog, memory, api_key, debug_count, seen_listings):
    f, store = cfg["filters"], cfg["store"]
    pid = candidate["product_id"]
    raw = ae.product_get(pid, store["ship_to_country"], store["currency"], store["language"])
    if debug_count < 3:
        dump_debug(f"product_{pid}", raw)
    if debug_count == 0 and env("DRY_RUN", required=False):
        print("--- outline of the first product reply ---\n" + shape(raw))
    p = parse_product(raw)
    p["product_id"] = p["product_id"] or pid

    title_lower = (p["title"] or candidate["title"]).lower()
    if any(w.lower() in title_lower for w in f["title_blocklist"]):
        raise Skip("blocked word in title")
    whitelisted = p["store_id"] in {str(s) for s in f["store_whitelist"]}
    if f["store_whitelist"] and not whitelisted:
        raise Skip("store not on whitelist")
    if p["store_id"] in {str(s) for s in f["store_blacklist"]}:
        raise Skip("store blacklisted")
    rating = p["rating"] if p["rating"] is not None else candidate["rating"]
    if rating is not None and rating < f["min_rating"]:
        raise Skip("rating too low", f"rating {rating}")
    orders = p["orders"] if p["orders"] is not None else candidate["orders"]
    if orders is not None and orders < f["min_orders"]:
        raise Skip("too few orders", f"orders {orders}")

    # The same item is often listed by several sellers with the same title or photo.
    fingerprints = {" ".join(title_lower.split())} | set(p["images"][:1])
    if fingerprints & seen_listings:
        raise Skip("same product as another listing")

    skus = select_skus(p["skus"], cfg)
    if not skus:
        raise Skip("out of stock")
    cheapest = min(skus, key=lambda s: s["price"])
    if not f["cost_min"] <= cheapest["price"] <= f["cost_max"]:
        raise Skip("cost outside range", f"cost {cheapest['price']}")

    options, problem, freight_raw = [], "", None
    try:
        for attempt in range(3):     # an empty reply is usually a hiccup: ask again before believing it
            freight_raw = ae.freight(pid, cheapest["sku_id"], store["ship_to_country"], store["currency"])
            options = parse_freight(freight_raw)
            if options or attempt == 2:
                break
            time.sleep(4 * (attempt + 1))
        if debug_count < 3:
            dump_debug(f"freight_{pid}", freight_raw)
    except Exception as e:
        problem = str(e)
    if env("DRY_RUN", required=False):
        print(f"  shipping options: {options[:4]}")
    if not options:
        if freight_raw is not None:
            print("  shipping reply had no options:\n" + shape(freight_raw, 2, 5))
        raise Skip("shipping lookup gave no answer", problem or "empty reply", temporary=True)
    ship = pick_shipping(options, f["max_delivery_days"])
    if not ship:
        fastest = min((o["days"] for o in options if o["days"]), default=None)
        raise Skip("no shipping within delivery limit", f"fastest takes {fastest:.0f} days" if fastest else "")

    price, _ = price_for(cheapest["price"], ship["fee"], cfg["pricing"])
    base = cheapest["price"] + ship["fee"]

    variant_images = []
    for s in skus:
        for prop in s["props"]:
            if prop["image"] and prop["image"] not in variant_images:
                variant_images.append(prop["image"])
    to_check = list(dict.fromkeys(p["images"] + variant_images))[: cfg["ai"]["max_images_per_product"]]
    variants = variant_summary(skus)

    # Is it something the store already sells, or that you were shown before? Judged on the
    # photos alone, before any AI is paid for.
    loaded = ai.load_photos(to_check)
    main_photos = [photo for photo in loaded if photo["url"] in set(p["images"][:PER_FIND])]
    verdict, match = memory.check(main_photos, own_id=pid)
    if verdict == "store":
        raise Skip("already in your store", f"same picture as {match['name'][:70]!r}", link=match["link"])
    if verdict == "seen":
        raise Skip("shown to you before", f"same picture as {match['name'][:60]!r}")

    # Step 1 (cheap): photos, fit, categories and tags.
    vision = ai.inspect_photos(api_key, cfg, p["title"], variants, price, catalog, loaded)
    if vision["fit_score"] < f["min_fit_score"]:
        raise Skip("low fit score", f"fit {vision['fit_score']}: {vision['fit_reason']}")
    clean = vision["clean_images"]
    gallery = [u for u in clean if u in p["images"]][: cfg["images"]["max_gallery"]]
    clean_variants = [u for u in clean if u in variant_images and u not in gallery]
    if len(gallery) + len(clean_variants) < f["min_clean_images"]:
        raise Skip("not enough clean photos", f"{len(clean)} clean of {vision['photos_checked']}")
    if not gallery:
        gallery, clean_variants = clean_variants[:1], clean_variants[1:]

    # Same item as one the store has, but photographed differently? The AI compares it with
    # the store's products that have the same character in the same category.
    similar = ""
    if vision["categories"]:
        character = (vision["characters"] or [""])[0]
        count, page, pictured = memory.lookalikes(vision["categories"], character,
                                                  [ph for ph in loaded if ph["url"] in clean] or loaded,
                                                  f'{p["title"]} {" ".join(vision["tags"])}',
                                                  (cfg.get("duplicates") or {}).get("compare_with", 12))
        if character:
            similar = f'=HYPERLINK("{page}","{count} similar")' if count else "none yet"
        if pictured:
            which, sure, why = ai.same_item(api_key, cfg, p["title"], [ph for ph in loaded if ph["url"] in clean] or loaded,
                                            [(term_name(product), picture) for product, picture in pictured])
            if which is not None and sure:
                have = pictured[which][0]
                if (cfg.get("duplicates") or {}).get("lookalikes", "flag") == "skip":
                    raise Skip("looks like one you already have", f"{term_name(have)[:70]!r}: {why}",
                               link=have.get("permalink", ""))
                similar = f'=HYPERLINK("{have.get("permalink", "")}","Looks like one you have")'

    # Step 2 (only for products that passed): SEO copy.
    seo = ai.write_seo(api_key, cfg, p["title"], variants, p["specs"], vision, gallery + clean_variants)
    alts = seo.pop("alts")
    seo["tags"] = vision["tags"]

    data = {
        "v": 2, "product_id": pid, "shipping": ship["fee"], "ship_method": ship["method"], "ship_days": ship["days"],
        "suggested_price": price, "cost_snapshot": cheapest["price"], "categories": vision["categories"],
        "gallery": gallery, "variant_images": clean_variants, "alts": alts, "seo": seo,
        "photos": [[photo["url"], " ".join(photo["prints"])] for photo in main_photos],
    }
    seen_listings.update(fingerprints)
    memory.remember(pid, seo["title"], main_photos)
    review = cfg["review"]
    auto = review["auto_approve"] and (whitelisted or not review["auto_approve_whitelist_only"])
    link = f"https://www.aliexpress.com/item/{pid}.html"
    return {
        "Approve": "TRUE" if auto else "FALSE",
        "Reject": "FALSE",
        "Status": "NEW",
        "Image": f'=IMAGE("{gallery[0]}")',
        "Title": sheet_text(seo["title"]),
        "Price": price,
        "Cost+Ship": round(base, 2),
        "Margin": f"{margin(price, base):.0%}",
        "Fit": vision["fit_score"],
        "Orders": orders if orders is not None else "",
        "Rating": rating if rating is not None else "",
        "Store": sheet_text(p["store_name"] or p["store_id"]),
        "Clean photos": f"{len(gallery) + len(clean_variants)}/{vision['photos_checked']}",
        "Brand risk": vision["brand_risk"],
        "AI note": sheet_text(vision["fit_reason"]),
        "SEO title": sheet_text(seo["seo_title"]),
        "Meta description": sheet_text(seo["meta_description"]),
        "Keyword": sheet_text(seo["focus_keyword"]),
        "AliExpress": f'=HYPERLINK("{link}","Open")',
        "Product ID": "'" + pid,
        "Category": "\n".join(vision["categories"]),
        "Tags": sheet_text(", ".join(vision["tags"])),
        "Similar in store": similar,
        "Store link": "",
        "Found": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "Data": json.dumps(data, separators=(",", ":")),
    }


def warn_about_approved(sheet, memory):
    """Rows you ticked Approve on aren't re-done, but if the store already shows the same picture
    the row says so, before you ask for the upload. (The upload would refuse it as well.)"""
    for n, r in sheet.rows():
        if r["Approve"].upper() != "TRUE" or r["Status"].strip().upper() not in ("NEW", "RETRY", "") or not r["Data"]:
            continue
        try:
            data = json.loads(r["Data"])
        except ValueError:
            continue
        twin = memory.in_store(ai.load_photos((data.get("gallery") or [])[:PER_FIND]))
        if twin:
            print(f"Row {n} is approved, but the store already has it: {twin['name']} {twin['link']}")
            sheet.set(n, {"Similar in store": f'=HYPERLINK("{twin["link"]}","Already in your store")'})


def waiting(row):
    """A Review row that is still yours to decide: not ticked, not uploaded."""
    status = row["Status"].strip().upper()
    return bool(row["Product ID"]) and (status == "NEW" or status.startswith("DROPPED")) \
        and row["Approve"].upper() != "TRUE" and row.get("Reject", "").upper() != "TRUE"


def main():
    cfg = load_config()
    dry = bool(env("DRY_RUN", required=False))
    sheet = Sheet(env("GOOGLE_SERVICE_ACCOUNT_JSON"), env("SHEET_ID"))
    if dry:
        sheet = DrySheet(sheet)
    try:
        run(cfg, sheet)
    except Exception as e:
        sheet.log("find", f"FAILED: {e}")
        raise


def run(cfg, sheet):
    store, search = cfg["store"], cfg["search"]
    settings = run_settings(cfg)
    ae = AliExpress(env("AE_APP_KEY"), env("AE_APP_SECRET"), ensure_token())
    woo = Woo(env("WC_URL"), env("WC_KEY"), env("WC_SECRET"))
    products = woo.all_products()
    catalog = Catalog(woo.categories(), woo.tags(), cfg, woo.tag_habits())
    print(f"Store: {len(products)} products, {len(catalog.paths)} categories to choose from, "
          f"{len(catalog.tags_in_use)} tags in use, {len(catalog.companions)} tags with a learned universe or team")
    refreshing = bool(env("REFRESH", required=False))
    memory = Memory(env("WC_URL"), products, catalog)
    memory.load_history(sheet, recheck=waiting if refreshing else None)   # also clears rows ticked Reject
    memory.load_store(sheet)
    warn_about_approved(sheet, memory)
    api_key = env("ANTHROPIC_API_KEY")
    if refreshing:
        return refresh(cfg, sheet, ae, catalog, memory, api_key)

    known = memory.known_ids
    seen, per_query = set(), []
    for qi, query in enumerate(settings["queries"]):
        found = []
        for page in range(1, settings["pages"] + 1):
            raw = ae.text_search(query, store["ship_to_country"], store["currency"], page,
                                 search["page_size"], search.get("sort_by") or None)
            if qi == 0 and page == 1:
                dump_debug("search_first_query", raw)
            items = parse_search(raw)
            if not items:
                break
            for item in items:
                if item["product_id"] in known or item["product_id"] in seen:
                    continue
                if item["orders"] is not None and item["orders"] < cfg["filters"]["min_orders"]:
                    continue
                seen.add(item["product_id"])
                found.append(item)
        per_query.append(found)

    # Take turns between the search phrases, so each one gets a fair share.
    candidates = [c for group in zip_longest(*per_query) for c in group if c][: settings["candidates"]]
    reasons, rows, seen_listings = Counter(), [], set()
    for n, cand in enumerate(candidates):
        if len(rows) >= settings["rows"]:
            break
        print(f"Checking {cand['product_id']} {cand['title'][:60]}")
        try:
            rows.append(evaluate(ae, cfg, cand, catalog, memory, api_key, n, seen_listings))
        except Skip as s:
            reasons[str(s)] += 1
            print(f"  skipped: {s} ({s.detail}) {s.link}".rstrip() if s.detail else f"  skipped: {s}")
        except Exception as e:
            reasons["error"] += 1
            print(f"  error: {e}")

    sheet.add_rows(rows)
    sheet.add_history([history_line("SUGGESTED", r["Product ID"].lstrip("'"), r["Title"], json.loads(r["Data"])["photos"])
                       for r in rows])
    skipped = ", ".join(f"{k}: {v}" for k, v in reasons.most_common()) or "none"
    checks = sum(u["calls"] for u in ai.USAGE.values())
    usage = "; ".join(f"{m}: {u['input']} in, {u['output']} out" for m, u in ai.USAGE.items())
    sheet.log("find", f"Searched: {'; '.join(settings['queries'])}. {len(seen)} new search results, "
                      f"{len(rows)} added to Review. Skipped - {skipped}. "
                      f"AI calls: {checks}, about ${ai.cost_usd():.2f} ({usage})")


def refresh(cfg, sheet, ae, catalog, memory, api_key):
    """Re-check the products still waiting in the sheet with today's rules (price, photos,
    categories, tags, SEO copy). Rows you already ticked or uploaded are left alone.
    A row dropped by an earlier refresh is checked again too, and comes back if it passes now."""
    rows = [(n, r) for n, r in sheet.rows() if waiting(r)]
    reasons, updated, unsure, seen_listings = Counter(), 0, 0, set()
    for i, (n, old) in enumerate(rows):
        pid = old["Product ID"].lstrip("'")
        print(f"Re-checking row {n}: {pid} {old['Title'][:60]}")
        cand = {"product_id": pid, "title": old["Title"],
                "rating": to_float(old["Rating"]), "orders": to_float(old["Orders"])}
        try:
            row = evaluate(ae, cfg, cand, catalog, memory, api_key, i, seen_listings)
        except Skip as s:
            if s.temporary:              # couldn't tell this time: leave the row exactly as it is
                unsure += 1
                print(f"  left as it is: {s} ({s.detail})")
                continue
            reasons[str(s)] += 1
            print(f"  no longer passes: {s} ({s.detail})" if s.detail else f"  no longer passes: {s}")
            fields = {"Status": f"DROPPED: {s}" + (f" ({s.detail[:110]})" if s.detail else "")}
            if s.link:
                fields["Similar in store"] = f'=HYPERLINK("{s.link}","Already in your store")'
            sheet.set(n, fields)
            continue
        except Exception as e:
            unsure += 1
            print(f"  left as it is, error: {e}")
            continue
        row.pop("Approve")
        row.pop("Reject", None)
        row["Found"] = old["Found"] or row["Found"]
        sheet.set(n, row)
        updated += 1
    dropped = ", ".join(f"{k}: {v}" for k, v in reasons.most_common()) or "none"
    sheet.log("refresh", f"{len(rows)} waiting rows re-checked: {updated} updated, {unsure} left as they were "
                         f"(a lookup failed). Dropped - {dropped}. AI cost about ${ai.cost_usd():.2f}")


if __name__ == "__main__":
    main()
