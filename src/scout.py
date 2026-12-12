"""Find AliExpress products worth adding and list them in the Review sheet."""
import json
import math
import re
import time
from collections import Counter
from datetime import datetime, timezone
from itertools import zip_longest

from . import ai
from . import variants as options_
from .aliexpress import (AliExpress, parse_freight, parse_product, parse_search,
                         pick_shipping, select_skus)
from .auth import ensure_token
from .catalog import restrict_tags, show_tags_only, tag_key, Catalog, term_name, shows_on
from .dedupe import PER_FIND, Memory, history_line, row_code
from .ids import product_code
from .pricing import margin, price_for
from .sheet import DrySheet, Sheet
from .util import dump_debug, env, load_config, shape, sheet_text, to_float, capped, run_cap
from .woo import Woo


def current_theme(cfg):
    """The theme this search is for (THEME env, a key of themes: in config.yaml), or None."""
    name = (env("THEME", required=False) or "").strip()
    if not name:
        return None
    themes = cfg.get("themes") or {}
    theme = themes.get(name) or next((t for k, t in themes.items() if k.lower() == name.lower()), None)
    if not theme:
        raise SystemExit(f"Unknown theme {name!r}; known: {', '.join(themes) or 'none'}")
    return theme


def status_for(vision, new_tags):
    """NEW when the product can go up as it is; otherwise what has to be decided first."""
    if vision["category_fit"] == "none" or not vision["categories"]:
        return f"NEEDS CATEGORY: {vision['suggested_category'] or '?'}"
    if new_tags:
        return "NEW (new tags: " + ", ".join(new_tags) + ")"
    return "NEW"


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


def other_characters(theme, characters):
    """Characters on the product from outside the theme: for themes that must show nothing else."""
    allowed = [k.lower() for k in theme.get("keywords", []) + theme.get("also_allowed", [])]
    return [c for c in characters if c and not any(a in c.lower() for a in allowed)]


MIN_SIDE = 500          # Google's minimum photo size from January 31, 2027

# What shoppers type for each of the store's categories, for theme searches ("spiderman t-shirt").
CATEGORY_WORDS = {
    "tshirts": "t-shirt", "tshirts & tops": "t-shirt", "t-shirts": "t-shirt", "hoodies & sweatshirts": "hoodie",
    "jackets, hoodies & sweatshirts": "hoodie", "jackets": "jacket", "caps, hats & beanies": "hat", "caps": "cap",
    "beanies": "beanie", "cups & mugs": "mug", "posters & wall arts": "poster", "innerwear & swimwear": "underwear",
    "cosplay & costumes": "costume", "bags & school supplies": "backpack", "jewellery": "necklace",
    "necklaces & pendants": "necklace", "neckchains & pendants": "pendant", "bands & bracelets": "bracelet",
    "slippers & sandals": "slippers", "pins & badges": "pin", "hair accessories": "hair clip",
    "party decorations": "party decorations", "car ornaments": "car ornament", "shoe charms": "shoe charm",
    "phone cases": "phone case", "plush toys": "plush", "action figures": "action figure", "keychain": "keychain",
    "keychains": "keychain", "stickers": "stickers", "lamps": "lamp", "watches": "watch", "blankets": "blanket",
    "wigs": "wig", "masks": "mask", "socks": "socks", "sunglasses": "sunglasses", "toys": "toy", "headgear": "helmet",
    "sports & gym": "water bottle", "wallets": "wallet", "pajamas": "pajamas", "shorts": "shorts", "dresses": "dress",
}
NOT_A_PRODUCT = {"fresh arrivals", "accessories", "clothing", "topwear", "bottomwear", "footwear", "home", "collectibles",
                 "kids", "men", "women", "boys", "girls", "uncategorized", "gadgets", "sale", "new arrivals", "gifts"}


def category_words(catalog):
    """One search word per kind of product the store sells, from its own categories."""
    out = []
    for path in catalog.paths:
        leaf = path.split(" > ")[-1].strip().lower()
        if leaf in NOT_A_PRODUCT:
            continue
        word = CATEGORY_WORDS.get(leaf)
        if not word:
            first = re.split(r"\s*[&,]\s*", leaf)[0]
            word = first[:-1] if first.endswith("s") and not first.endswith("ss") and len(first) > 4 else first
        if word and word not in out:
            out.append(word)
    return out


def theme_queries(theme, catalog):
    """'spiderman t-shirt', 'spiderman keychain'...: the theme with every kind of product the store sells."""
    names = [theme.get("search") or theme["keywords"][0]] + list(theme.get("also_search") or [])
    return [f"{n} {w}" for n in names for w in category_words(catalog)]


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
    return {"queries": queries, "rows": capped(cfg, rows), "candidates": candidates, "pages": pages}


def evaluate(ae, cfg, candidate, catalog, memory, api_key, debug_count, seen_listings, only_design=None, skipped=None):
    """The rows a listing gives: one, or one per design when it holds several prints.
    only_design: the option values of the one design to re-check.
    skipped: a list that receives (design values, reason) for each design that didn't pass."""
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
    rating = p["rating"] if p["rating"] else candidate["rating"]
    if rating and rating < f["min_rating"]:          # 0 or none = no reviews yet: allowed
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

    # One listing may hold several designs (prints); each becomes its own product.
    split = cfg.get("designs") or {}
    attribute, groups = (None, [])
    forced = env("SPLIT_BY", required=False)
    if forced:                                   # you asked for this listing to be split by this option
        values = list(dict.fromkeys(q["value"] for s in skus for q in s["props"] if q["name"] == forced))
        attribute, groups = (forced, [{"name": v, "values": [v]} for v in values]) if len(values) >= 2 else (None, [])
        if not attribute:
            raise Skip(f"no option {forced!r} with two or more values")
    elif split.get("split", True):
        attribute, groups = ai.find_designs(api_key, cfg, p["title"], skus)
    if attribute:
        groups = groups[: split.get("max_per_listing", 12)]
        print(f"  {len(groups)} designs in this listing ({attribute}): " + "; ".join(g["name"] for g in groups))
    designs = [None] if not attribute else [dict(g, attribute=attribute) for g in groups]
    if only_design is not None:
        designs = [d for d in designs if (d["values"] if d else []) == list(only_design)] or \
                  [d for d in designs if d and set(d["values"]) & set(only_design)]
        if not designs:
            raise Skip("design no longer offered")

    rows, failed = [], []
    for design in designs:
        dskus = [s for s in skus if not design or any(
            q["name"] == design["attribute"] and q["value"] in design["values"] for q in s["props"])]
        if not dskus:
            continue
        try:
            rows.append(_evaluate_design(cfg, p, pid, design, dskus, ship, rating, orders, whitelisted,
                                         catalog, memory, api_key))
        except Skip as s:
            if not design:
                raise
            failed.append(s)
            if skipped is not None:
                skipped.append((design["values"], s))
            print(f"  design {design['name']!r} skipped: {s}" + (f" ({s.detail})" if s.detail else ""))
    if not rows:
        raise failed[0] if failed else Skip("out of stock")
    seen_listings.update(fingerprints)
    return rows


def _evaluate_design(cfg, p, pid, design, skus, ship, rating, orders, whitelisted, catalog, memory, api_key):
    """One product: the whole listing, or one design of it."""
    f = cfg["filters"]
    cheapest = min(skus, key=lambda s: s["price"])
    price, _ = price_for(cheapest["price"], ship["fee"], cfg["pricing"])
    base = cheapest["price"] + ship["fee"]

    variant_images, design_images = [], []
    for s in skus:
        for prop in s["props"]:
            if prop["image"] and prop["image"] not in variant_images:
                variant_images.append(prop["image"])
            if design and prop["name"] == design["attribute"] and prop["image"] and prop["image"] not in design_images:
                design_images.append(prop["image"])
    first = design_images if design else []
    to_check = list(dict.fromkeys(first + p["images"] + variant_images))[: cfg["ai"]["max_images_per_product"]]
    # Few photos? The seller's description photos may add more views; the AI throws out any
    # that carry the seller's name, logo, text or a size chart.
    few = len(design_images) < 3 if design else len(p["images"]) < 4
    extra = [u for u in (p.get("detail_images") or []) if u not in to_check][:4] if few else []
    to_check += extra
    variants = variant_summary(skus)

    # Is it something the store already sells, or that you were shown before? Judged on the
    # photos alone, before any AI is paid for.
    loaded = ai.load_photos(to_check)
    # A split design is judged by its own option photos: the listing's shared photos may show every design.
    own = set(design_images[:PER_FIND]) if design_images else set(p["images"][:PER_FIND])
    main_photos = [photo for photo in loaded if photo["url"] in own]
    verdict, match = memory.check(main_photos, own_id=pid)
    if verdict == "store":
        raise Skip("already in your store", f"same picture as {match['name'][:70]!r}", link=match["link"])
    if verdict == "seen":
        raise Skip("shown to you before", f"same picture as {match['name'][:60]!r}")

    # Step 1 (cheap): photos, fit, categories and tags.
    theme = current_theme(cfg)
    vision = ai.inspect_photos(api_key, cfg, p["title"], variants, price, catalog, loaded, design, theme)
    vision = {"category_fit": "good", "suggested_category": "", "on_theme": True, "theme_reason": "", **vision}
    if theme and vision["on_theme"] and theme.get("keywords"):
        where = " ".join([p["title"], vision.get("theme_evidence", ""), " ".join(vision.get("raw_characters") or [])]).lower()
        if not any(k.lower() in where for k in theme["keywords"]):
            vision["on_theme"] = False
            vision["theme_reason"] = f"nothing on it names {', '.join(theme['keywords'])}"
    if theme and vision["on_theme"] and theme.get("exclusive"):
        others = other_characters(theme, vision.get("raw_characters") or [])
        if others:
            vision["on_theme"] = False
            vision["theme_reason"] = f"also shows {', '.join(others[:3])}"
    if theme and not vision["on_theme"]:
        raise Skip("off theme", vision["theme_reason"] or f"not {theme['name']}")
    if vision["fit_score"] < f["min_fit_score"]:
        raise Skip("low fit score", f"fit {vision['fit_score']}: {vision['fit_reason']}")
    if theme:
        # The theme's character tag (Doctor Doom) only when that character is on the product itself.
        char = theme.get("character_tag")
        shown = " ".join(vision.get("raw_characters") or vision.get("characters") or []).lower()
        extra = [char] if char and char.split()[-1].lower() in shown else []
        if theme.get("shows"):
            extra += shows_on(theme, " ".join([p["title"], vision.get("theme_evidence", ""), shown]))
        vision["tags"] = show_tags_only(cfg, list(dict.fromkeys(vision["tags"] + [theme["tag"]] + extra)), theme["name"], catalog.tags)
    vision["tags"] = restrict_tags(cfg, vision["tags"], vision["categories"], p["title"])
    known_tags = {tag_key(t) for t in catalog.tags}
    new_tags = [t for t in vision["tags"] if tag_key(t) not in known_tags]
    small = {ph["url"] for ph in loaded if min(ph.get("size") or (999, 999)) < MIN_SIDE}
    clean = [u for u in vision["clean_images"] if u not in small]     # Google needs 500x500 or more
    gallery = [u for u in clean if u in design_images] + [u for u in clean if u in p["images"]] + \
              [u for u in clean if u in extra]
    gallery = list(dict.fromkeys(gallery))[: cfg["images"]["max_gallery"]]
    clean_variants = [u for u in clean if u in variant_images and u not in gallery]
    needed = (cfg.get("designs") or {}).get("min_photos", 1) if design else f["min_clean_images"]
    if len(gallery) + len(clean_variants) < needed:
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
    if theme and theme.get("keywords") and not any(k.lower() in seo["title"].lower() for k in theme["keywords"]):
        raise Skip("off theme", f"its title names no {theme['name']} character: {seo['title'][:80]}")
    alts = seo.pop("alts")
    seo["tags"] = vision["tags"]
    # The options as shoppers will see them: colour names from the photos, readable sizes.
    plan = options_.name_options(api_key, cfg, seo["title"], skus, hints=vision["tags"]) if len(skus) > 1 else None
    named = options_.apply_plan(skus, plan)

    data = {
        "v": 3, "product_id": pid,
        "design": {k: design[k] for k in ("name", "attribute", "values")} if design else None,
        "mpn": product_code(cfg, pid, design["values"] if design else ()),
        "replaces": memory.ignore_ids and sorted(memory.ignore_ids) or None, "shipping": ship["fee"], "ship_method": ship["method"], "ship_days": ship["days"],
        "suggested_price": price, "cost_snapshot": cheapest["price"], "categories": vision["categories"],
        "theme": theme["name"] if theme else None, "new_tags": new_tags,
        "needs_category": vision["suggested_category"] if vision["category_fit"] == "none" else None,
        "gallery": gallery, "variant_images": clean_variants, "alts": alts, "seo": seo, "variant_plan": plan,
        "photos": [[photo["url"], " ".join(photo["prints"])] for photo in main_photos],
    }
    memory.remember(pid, seo["title"], main_photos)
    review = cfg["review"]
    auto = review["auto_approve"] and (whitelisted or not review["auto_approve_whitelist_only"])
    link = f"https://www.aliexpress.com/item/{pid}.html"
    return {
        "Approve": "TRUE" if auto else "FALSE",
        "Reject": "FALSE",
        "Status": status_for(vision, new_tags),
        "Image": f'=IMAGE("{gallery[0]}")',
        "Title": sheet_text(seo["title"]),
        "Design": sheet_text(design["name"]) if design else "",
        "Variants": sheet_text(options_.summary(named)) if len(named) > 1 else "",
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


def set_aside_off_theme(sheet, extra=()):
    """Rows dropped only for missing the theme leave Review for the Set aside tab, where you can
    bring them back later. They are not rejected."""
    moved, items = [], list(extra)
    for n, r in sheet.rows():
        if r["Status"].strip().upper().startswith("DROPPED: OFF THEME") and r["Product ID"]:
            data = json.loads(r["Data"]) if r["Data"] else {}
            items.append({"Image": (data.get("gallery") or [""])[0], "Title": r["Title"].lstrip("'"),
                          "Reason": r["Status"].split(":", 1)[1].strip()[:200], "Product ID": r["Product ID"].lstrip("'"),
                          "Code": row_code(r)})
            moved.append(n)
    if not items:
        return
    sheet.add_set_aside(items)
    sheet.add_history([history_line("SET ASIDE", i["Product ID"], i["Title"], code=i["Code"]) for i in items])
    sheet.remove_review_rows(moved)
    print(f"Set aside {len(items)} off-theme products (Set aside tab)")


def gap_report(sheet):
    """What has to be decided before the waiting rows can go up: categories to create, new tags
    to approve, and products dropped as off theme. Written to the Gaps tab and printed."""
    cats, tags, off = {}, {}, []
    for n, r in sheet.rows():
        status = r["Status"].strip()
        if status.upper().startswith("DROPPED: OFF THEME"):
            off.append((n, r["Title"], status))
            continue
        if not waiting(r) or not r["Data"]:
            continue
        data = json.loads(r["Data"])
        if data.get("needs_category"):
            cats.setdefault(data["needs_category"], []).append(n)
        for t in data.get("new_tags") or []:
            tags.setdefault(t, []).append(n)
    rows = [["What", "Name", "Products", "Rows", "Your decision"]]
    rows += [["New category", c, len(v), ", ".join(map(str, v[:25])), ""] for c, v in sorted(cats.items(), key=lambda x: -len(x[1]))]
    rows += [["New tag", t, len(v), ", ".join(map(str, v[:25])), ""] for t, v in sorted(tags.items(), key=lambda x: -len(x[1]))]
    rows += [["Dropped: off theme", title[:80], 1, str(n), ""] for n, title, _ in off]
    sheet.replace_tab("Gaps", rows)
    print(f"GAPS: {len(cats)} new categories, {len(tags)} new tags, {len(off)} off-theme rows")
    for c, v in cats.items():
        print(f"  category {c}: {len(v)} products")
    for t, v in tags.items():
        print(f"  tag {t}: {len(v)} products")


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
    return bool(row["Product ID"]) and (status.startswith(("NEW", "NEEDS CATEGORY", "DROPPED"))) \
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
    theme = current_theme(cfg)
    if theme and not (env("RUN_QUERIES", required=False) or "").strip():
        settings["queries"] = theme_queries(theme, catalog)      # the theme with every kind of product
        if int(env("RUN_COUNT", required=False) or 0) == 0:
            settings["rows"], settings["candidates"] = capped(cfg, 150), 300
        settings["pages"] = 1
        print(f"Theme search: {len(settings['queries'])} searches, e.g. {', '.join(settings['queries'][:6])}")
    refreshing = bool(env("REFRESH", required=False))
    memory = Memory(env("WC_URL"), products, catalog)
    memory.load_history(sheet, recheck=waiting if refreshing else None)   # also clears rows ticked Reject
    memory.load_store(sheet)
    warn_about_approved(sheet, memory)
    api_key = env("ANTHROPIC_API_KEY")
    aside_action = env("ASIDE_ACTION", required=False)
    if aside_action:
        from . import aside
        if aside_action == "migrate":
            return aside.migrate(sheet, env("ASIDE_SINCE"))
        return aside.bring_back(cfg, sheet, ae, catalog, memory, api_key)
    if refreshing:
        refresh(cfg, sheet, ae, catalog, memory, api_key)
        set_aside_off_theme(sheet)
        return gap_report(sheet)
    listing = env("LISTING", required=False)
    if listing and listing.startswith("file:"):
        return listed(cfg, sheet, ae, catalog, memory, api_key, listing[5:], settings["rows"])
    if listing:
        return one_listing(cfg, sheet, ae, catalog, memory, api_key, listing)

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
    reasons, rows, seen_listings, off_theme = Counter(), [], set(), []
    for n, cand in enumerate(candidates):
        if len(rows) >= settings["rows"]:
            break
        print(f"Checking {cand['product_id']} {cand['title'][:60]}")
        try:
            rows.extend(evaluate(ae, cfg, cand, catalog, memory, api_key, n, seen_listings))
        except Skip as s:
            reasons[str(s)] += 1
            if str(s) == "off theme":
                off_theme.append({"Image": cand.get("image", ""), "Title": cand["title"],
                                  "Reason": f"Not {current_theme(cfg)['name']}: {s.detail}"[:200],
                                  "Product ID": cand["product_id"], "Code": ""})
            print(f"  skipped: {s} ({s.detail}) {s.link}".rstrip() if s.detail else f"  skipped: {s}")
        except Exception as e:
            reasons["error"] += 1
            print(f"  error: {e}")

    sheet.add_rows(rows)
    if off_theme:
        set_aside_off_theme(sheet, off_theme)
    sheet.add_history([history_line("SUGGESTED", r["Product ID"].lstrip("'"), r["Title"], json.loads(r["Data"])["photos"],
                                    row_code(r)) for r in rows])
    skipped = ", ".join(f"{k}: {v}" for k, v in reasons.most_common()) or "none"
    checks = sum(u["calls"] for u in ai.USAGE.values())
    usage = "; ".join(f"{m}: {u['input']} in, {u['output']} out" for m, u in ai.USAGE.items())
    sheet.log("find", f"Searched: {'; '.join(settings['queries'])}. {len(seen)} new search results, "
                      f"{len(rows)} added to Review. Skipped - {skipped}. "
                      f"AI calls: {checks}, about ${ai.cost_usd():.2f} ({usage})")


def listed(cfg, sheet, ae, catalog, memory, api_key, path, limit):
    """Check the AliExpress product IDs in a file (for example copied from an AliExpress search page
    you picked), skipping any suggested, set aside or rejected before."""
    ids = [l.strip() for l in open(path) if l.strip().isdigit()]
    fresh = [i for i in dict.fromkeys(ids) if i not in memory.known_ids]
    print(f"{len(ids)} listings in {path}; {len(fresh)} not seen before")
    if capped(cfg, limit) < limit:
        print(f"[find] at most {run_cap(cfg)} rows go to the sheet this run (your limit); the rest of the file waits")
    limit = capped(cfg, limit)
    rows, off_theme, reasons, seen_listings = [], [], Counter(), set()
    saved = 0

    def save():
        # Written as it goes, so a run that hits the time limit keeps what it found.
        nonlocal saved
        new = rows[saved:]
        if new:
            sheet.add_rows(new)
            sheet.add_history([history_line("SUGGESTED", r["Product ID"].lstrip("'"), r["Title"],
                                            json.loads(r["Data"])["photos"], row_code(r)) for r in new])
        saved = len(rows)

    for n, pid in enumerate(fresh):
        if len(rows) >= limit:
            break
        if n and n % 20 == 0:
            save()
        print(f"Checking {pid}")
        try:
            rows.extend(evaluate(ae, cfg, {"product_id": pid, "title": "", "rating": None, "orders": None},
                                 catalog, memory, api_key, n, seen_listings))
        except Skip as s:
            reasons[str(s)] += 1
            print(f"  skipped: {s} ({s.detail})" if s.detail else f"  skipped: {s}")
            if str(s) == "off theme":
                off_theme.append({"Image": "", "Title": s.detail[:120] or pid, "Reason": f"Off theme: {s.detail}"[:200],
                                  "Product ID": pid, "Code": ""})
        except Exception as e:
            reasons["error"] += 1
            print(f"  error: {e}")
    save()
    if off_theme:
        set_aside_off_theme(sheet, off_theme)
    summary = ", ".join(f"{k}: {v}" for k, v in reasons.most_common())
    print(f"[find] Listings file: {len(fresh)} checked, {len(rows)} added to Review. Skipped - {summary}. AI cost about ${ai.cost_usd():.2f}")
    sheet.log("find", f"Listings from {path}: {len(rows)} rows added to Review. Skipped - {summary}. AI cost about ${ai.cost_usd():.2f}")
    gap_report(sheet)


def one_listing(cfg, sheet, ae, catalog, memory, api_key, listing):
    """Check one AliExpress listing you named, even one suggested before (for example to split an
    uploaded product into one product per design). REPLACES names store products it replaces:
    their photos don't count as duplicates, and they are hidden once the new products are uploaded."""
    print(f"Checking listing {listing} on its own" + (f", split by {env('SPLIT_BY', required=False)!r}" if env("SPLIT_BY", required=False) else ""))
    rows = evaluate(ae, cfg, {"product_id": listing, "title": "", "rating": None, "orders": None},
                    catalog, memory, api_key, 0, set())
    sheet.add_rows(rows)
    sheet.add_history([history_line("SUGGESTED", r["Product ID"].lstrip("'"), r["Title"], json.loads(r["Data"])["photos"],
                                    row_code(r)) for r in rows])
    sheet.log("find", f"Listing {listing}: {len(rows)} rows added to Review. AI cost about ${ai.cost_usd():.2f}")


def refresh(cfg, sheet, ae, catalog, memory, api_key):
    """Re-check the products still waiting in the sheet with today's rules (price, photos,
    categories, tags, SEO copy). Rows you already ticked or uploaded are left alone.
    A row dropped by an earlier refresh is checked again too, and comes back if it passes now.

    Each listing is checked once. A row keeps its own design; designs of the listing that aren't
    in the sheet yet are added as new rows, unless you rejected them before."""
    everything = sheet.rows()
    present = {row_code(r) for _, r in everything if row_code(r)}
    rejected = {h.get("Code") for h in sheet.history() if h["Event"] == "REJECTED" and h.get("Code")}
    listings = {}
    for n, r in everything:
        if waiting(r):
            listings.setdefault(r["Product ID"].lstrip("'"), []).append((n, r))
    reasons, updated, unsure, added, seen_listings = Counter(), 0, 0, [], set()
    for i, (pid, group) in enumerate(listings.items()):
        first = group[0][1]
        print(f"Re-checking {pid} ({len(group)} row{'s' if len(group) > 1 else ''}): {first['Title'][:60]}")
        cand = {"product_id": pid, "title": first["Title"],
                "rating": to_float(first["Rating"]), "orders": to_float(first["Orders"])}
        skipped = []
        try:
            found = evaluate(ae, cfg, cand, catalog, memory, api_key, i, seen_listings, skipped=skipped)
        except Skip as s:
            if s.temporary:              # couldn't tell this time: leave the rows exactly as they are
                unsure += len(group)
                print(f"  left as it is: {s} ({s.detail})")
                continue
            for n, _ in group:
                reasons[str(s)] += 1
                sheet.set(n, _dropped(s))
            print(f"  no longer passes: {s} ({s.detail})" if s.detail else f"  no longer passes: {s}")
            continue
        except Exception as e:
            unsure += len(group)
            print(f"  left as it is, error: {e}")
            continue

        def values(row_or_data):
            design = row_or_data.get("design") if "design" in row_or_data else json.loads(row_or_data["Data"]).get("design")
            return set((design or {}).get("values") or [])

        used = set()
        for n, old in group:
            try:
                mine = set(((json.loads(old["Data"] or "{}").get("design")) or {}).get("values") or [])
            except ValueError:
                mine = set()
            if mine:      # this row is one design: find it again
                match = next((r for r in found if values(r) == mine), None) or \
                        next((r for r in found if values(r) & mine and row_code(r) not in used), None)
            else:         # an older row, made before listings were split: it takes the first design
                match = next((r for r in found if row_code(r) not in used and row_code(r) not in present), None) \
                        or (found[0] if found and not values(found[0]) else None)
            if match is None:
                why = next((s for v, s in skipped if set(v) & mine), None) or Skip("design no longer offered")
                reasons[str(why)] += 1
                sheet.set(n, _dropped(why))
                continue
            used.add(row_code(match))
            row = dict(match)
            row.pop("Approve")
            row.pop("Reject", None)
            row["Found"] = old["Found"] or row["Found"]
            sheet.set(n, row)
            updated += 1
        for r in found:          # designs of this listing that the sheet doesn't have yet
            code = row_code(r)
            if code not in used and code not in present and code not in rejected:
                added.append(r)
                present.add(code)
    if added:
        sheet.add_rows(added)
        sheet.add_history([history_line("SUGGESTED", r["Product ID"].lstrip("'"), r["Title"],
                                        json.loads(r["Data"])["photos"], row_code(r)) for r in added])
    dropped = ", ".join(f"{k}: {v}" for k, v in reasons.most_common()) or "none"
    sheet.log("refresh", f"{sum(len(g) for g in listings.values())} waiting rows re-checked: {updated} updated, "
                         f"{len(added)} designs added as new rows, {unsure} left as they were (a lookup failed). "
                         f"Dropped - {dropped}. AI cost about ${ai.cost_usd():.2f}")


def _dropped(s):
    fields = {"Status": f"DROPPED: {s}" + (f" ({s.detail[:110]})" if s.detail else "")}
    if s.link:
        fields["Similar in store"] = f'=HYPERLINK("{s.link}","Already in your store")'
    return fields


if __name__ == "__main__":
    main()
