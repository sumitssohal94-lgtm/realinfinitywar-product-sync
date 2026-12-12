"""Upload the rows you ticked in the Review sheet to WooCommerce, with SEO fields."""
import json
import re

import requests

from . import ai, variants
from .aliexpress import AliExpress, parse_product, select_skus
from .auth import ensure_token
from .catalog import (Catalog, canonical_tags, match_categories, restrict_tags, show_tags_only, split_categories,
                      split_tags, tag_key)
from .dedupe import history_line, row_code, PER_FIND, Memory, note_review
from .ids import google_fields, google_meta, product_code, variant_code
from .pricing import price_for, scaled
from .sheet import Sheet
from .util import env, load_config, to_float
from .woo import Woo

READY = {"NEW", "RETRY", ""}
ALICDN = re.compile(r"^(https?://[a-z0-9.-]+\.(?:alicdn|aliexpress-media)\.com/kf/)([A-Za-z0-9_-]+)\.(jpe?g|png|webp)$", re.I)
# Where each SEO plugin keeps: (SEO title, meta description, focus keyword)
SEO_KEYS = {
    "yoast": ("_yoast_wpseo_title", "_yoast_wpseo_metadesc", "_yoast_wpseo_focuskw"),
    "rankmath": ("rank_math_title", "rank_math_description", "rank_math_focus_keyword"),
    "seopress": ("_seopress_titles_title", "_seopress_titles_desc", "_seopress_analysis_target_kw"),
    "aioseo": ("_aioseo_title", "_aioseo_description", "_aioseo_keywords"),
}


def seo_image_url(url, slug, n):
    """Same photo, but with a readable file name (the supplier's image host ignores the name)."""
    m = ALICDN.match(url)
    if not m or not slug:
        return url
    return f"{m.group(1)}{m.group(2)}/{slug}-{n}.{m.group(3).lower()}"


def image_ok(url):
    try:
        r = requests.get(url, timeout=20, stream=True, headers={"User-Agent": "Mozilla/5.0"})
        ok = r.status_code == 200 and r.headers.get("content-type", "").startswith("image/")
        r.close()
        return ok
    except requests.RequestException:
        return False


def seo_meta(plugin, seo):
    meta = [{"key": "_ae_focus_keyword", "value": seo["focus_keyword"]}]
    keys = SEO_KEYS.get(plugin)
    if keys:
        meta += [
            {"key": keys[0], "value": seo["seo_title"]},
            {"key": keys[1], "value": seo["meta_description"]},
            {"key": keys[2], "value": seo["focus_keyword"]},
        ]
    return meta


def apply_edits(seo, row):
    """Anything you changed in the sheet wins over what the AI wrote."""
    seo = dict(seo)
    for column, field in (("Title", "title"), ("SEO title", "seo_title"),
                          ("Meta description", "meta_description"), ("Keyword", "focus_keyword")):
        value = (row.get(column) or "").strip()
        if value:
            seo[field] = value
    return seo


def row_tags(cfg, data, row, catalog, paths=(), title=""):
    """Tags for this row, in the store's spelling. The sheet's Tags cell is what counts;
    rows made before that column existed fall back to what was saved with them."""
    rules = cfg.get("tags") or {}
    names = split_tags(row.get("Tags"))
    if not names and data.get("v", 1) < 2:
        known = {tag_key(t) for t in catalog.tags}       # old rows carried free-form search tags:
        names = [t for t in data.get("seo", {}).get("tags", []) if tag_key(t) in known]   # keep only real store tags
    names = show_tags_only(cfg, restrict_tags(cfg, names, list(paths), title), data.get("theme"), catalog.tags)
    return canonical_tags(names, catalog.tags, rules.get("max", 10), rules.get("never") or [])


def row_category_paths(cfg, data, row, catalog):
    """Category paths for this row: the sheet's Category cell, plus any 'always_add' categories."""
    rules = cfg.get("categories") or {}
    names = split_categories(row.get("Category")) or data.get("categories") or [data.get("category")]
    chosen = match_categories(names, catalog.all_paths, 10)
    chosen += [p for p in match_categories(rules.get("always_add") or [], catalog.all_paths, 10) if p not in chosen]
    return chosen


def row_category_ids(cfg, data, row, catalog):
    return [catalog.all_paths[p] for p in row_category_paths(cfg, data, row, catalog)]


def design_skus(skus, design):
    """Only the options of this design. When the design is a single option value, that option
    is dropped altogether, so the product doesn't offer a one-choice 'Color'."""
    if not design:
        return skus
    keep = [s for s in skus if any(p["name"] == design["attribute"] and p["value"] in design["values"]
                                   for p in s["props"])]
    if len(design["values"]) == 1:
        keep = [{**s, "props": [p for p in s["props"] if p["name"] != design["attribute"]]} for s in keep]
    return keep


# Another company's branded goods (Funko, POP MART...) stay in the store but out of the Google feed:
# Google suspends whole accounts for counterfeit branded products. Owner, Dec 6.
OTHER_BRAND = re.compile(r"another company's brand|funko|pocket pop|bitty pop|pop ?mart", re.I)
FEED_FLAG = "_riw_google_feed"


def build_product(cfg, data, skus, seo, user_price, category_ids=(), tag_ids=(), seo_plugin="none", rename_images=False,
                  google=None):
    rules = cfg["pricing"]
    pid = data["product_id"]
    code = data.get("mpn") or product_code(cfg, pid, (data.get("design") or {}).get("values") or ())
    google = google if google is not None else google_fields(cfg, [])
    cheapest = min(skus, key=lambda s: s["price"])
    suggested, _ = price_for(cheapest["price"], data["shipping"], rules)
    ratio = (user_price / suggested) if user_price else 1.0

    def prices(cost):
        price, compare = price_for(cost, data["shipping"], rules)
        price = scaled(price, ratio, rules)
        if compare and compare > price:
            return {"regular_price": f"{compare:.2f}", "sale_price": f"{price:.2f}"}
        return {"regular_price": f"{price:.2f}"}

    # every colour keeps its own photo: those come right after the main gallery
    own = [next((p["image"] for p in s["props"] if p.get("image")), "") for s in skus] if len(skus) > 1 else []
    gallery = data["gallery"][: cfg["images"]["max_gallery"]]
    images = list(dict.fromkeys(gallery + [u for u in own if u] + data["variant_images"]))
    images = images[: max(cfg["images"]["max_total"], len(dict.fromkeys(gallery + [u for u in own if u])))]
    payload = {
        "name": seo["title"],
        "slug": seo["slug"],
        "sku": code,                     # your own code: shown in the shop, means nothing on AliExpress
        "status": cfg["upload"]["status"],
        "short_description": seo["short_description"],
        "description": seo["description_html"],
        "images": [{
            "src": seo_image_url(url, seo["slug"], i) if rename_images else url,
            "name": f'{seo["slug"]}-{i}',            # how each variant finds its photo afterwards
            "alt": data["alts"].get(url) or seo["title"],
        } for i, url in enumerate(images, start=1)],
        "tags": [{"id": t} for t in tag_ids],
        "meta_data": [
            {"key": "_ae_product_id", "value": pid},
            {"key": "_ae_source_url", "value": f"https://www.aliexpress.com/item/{pid}.html"},
            {"key": "_ae_shipping_method", "value": data.get("ship_method", "")},
            {"key": "_ae_design", "value": (data.get("design") or {}).get("name", "")},
        ] + seo_meta(seo_plugin, seo) + google_meta(google, code),
    }
    if category_ids:
        payload["categories"] = [{"id": c} for c in category_ids]

    options = {k: v for k, v in variants.option_values(skus).items() if v}
    group_cost = variants.group_costs(skus)          # every size of a colour sells at one price
    variable = len(skus) > 1 and bool(options)

    attributes = [{"name": n, "options": v, "variation": True, "visible": True} for n, v in options.items()] if variable else []
    taken = {a["name"].lower() for a in attributes}
    for spec in variants.clean_specs(seo.get("specs", []), list(options) if variable else []):
        if spec["name"].lower() not in taken:
            taken.add(spec["name"].lower())
            attributes.append({"name": spec["name"], "options": [spec["value"]], "variation": False, "visible": True})
    if attributes:
        payload["attributes"] = attributes

    if not variable:
        payload.update(type="simple", **prices(cheapest["price"]))
        payload["meta_data"].append({"key": "_ae_sku_id", "value": cheapest["sku_id"]})
        return payload, [], images

    payload["type"] = "variable"
    variations = []
    for i, s in enumerate(skus, start=1):
        v = {
            "sku": variant_code(code, i),
            "attributes": [{"name": p["name"], "option": p["value"]} for p in s["props"]],
            "stock_status": "instock",
            "meta_data": [{"key": "_ae_sku_id", "value": s["sku_id"]}, {"key": "_ae_sku_attr", "value": s["sku_attr"]},
                          {"key": "_riw_mpn", "value": variant_code(code, i)}],
            **prices(group_cost.get(variants.group_key(s["props"]), s["price"])),
        }
        img = next((p["image"] for p in s["props"] if p.get("image") and p["image"] in images), None)
        if img:
            v["_image_url"] = img
        variations.append(v)
    return payload, variations, images


def sibling_design(woo, product_id, data):
    """Is this store product another design of the same AliExpress listing? Designs of one listing
    share the listing's photos, so the photo check alone would call them duplicates."""
    try:
        meta = {m.get("key"): str(m.get("value") or "") for m in woo._req("GET", f"products/{product_id}").get("meta_data") or []}
    except Exception:
        return False
    return (meta.get("_ae_product_id") == str(data["product_id"])
            and meta.get("_ae_design", "") != (data.get("design") or {}).get("name", ""))


def upload_row(cfg, ae, woo, catalog, row, memory=None):
    data = json.loads(row["Data"])
    # Nothing goes up into a category or with tags you haven't agreed to.
    extra = {}
    if row["Status"].strip().upper().startswith("NEEDS CATEGORY"):
        # Once the category it waited for exists, it goes up into it.
        wanted = row["Status"].strip().split(" (")[0].split(":", 1)[-1].strip()
        found = {p.lower(): p for p in catalog.all_paths}.get(wanted.lower())
        if not found:
            return {"Status": row["Status"].strip().split(" (")[0] + " (create it, then refresh)"}
        row = {**row, "Category": found}
        extra = {"Category": found}
    approved = {tag_key(t) for t in (cfg.get("tags") or {}).get("approved_new") or []}
    store_tags = {tag_key(t) for t in catalog.tags}
    blocked = {tag_key(t) for t in (cfg.get("tags") or {}).get("never") or []}
    # Only tags that will really go on the product need an OK: the show-tag-only themes (Minions,
    # Stranger Things...) and the category limits drop character and other tags before upload.
    names = split_tags(row.get("Tags")) or list(data.get("new_tags") or [])
    paths = row_category_paths(cfg, data, row, catalog)
    used = {tag_key(t) for t in show_tags_only(cfg, restrict_tags(cfg, names, paths, row.get("Title", "")), data.get("theme"), catalog.tags)}
    pending = [t for t in data.get("new_tags") or []
               if tag_key(t) in used and tag_key(t) not in store_tags | approved | blocked]
    if pending:
        return {"Status": "NEW (new tags: " + ", ".join(pending) + ") - waiting for your OK on these tags"}
    store = cfg["store"]
    p = parse_product(ae.product_get(data["product_id"], store["ship_to_country"], store["currency"], store["language"]))
    skus = design_skus(select_skus(p["skus"], cfg), data.get("design"))
    if not skus:
        return {"Status": "OUT OF STOCK", "remove": True}
    cheapest = min(s["price"] for s in skus)
    # A cost change only needs you when your price would no longer keep the minimum margin.
    try:
        price = float(str(row.get("Price", "")).replace("$", "").replace(",", "").strip() or data.get("suggested_price") or 0)
    except ValueError:
        price = float(data.get("suggested_price") or 0)
    base = cheapest + float(data.get("shipping") or 0)
    if price and (price - base) / price < cfg["pricing"]["min_margin"]:
        return {"Status": f"CHECK: AliExpress price rose from {data['cost_snapshot']:.2f} to {cheapest:.2f}. "
                          f"Adjust Price if needed, then set Status to RETRY."}

    code = data.get("mpn") or product_code(cfg, data["product_id"], (data.get("design") or {}).get("values") or ())
    existing = woo.find_by_sku(code)
    if existing:
        return {"Status": "ALREADY IN STORE", "Store link": woo.admin_link(existing["id"])}
    # Last check before anything is created: does the store already show one of these pictures?
    # (It may have been approved before that was known, or the store may have changed since.)
    if memory and data.get("replaces"):
        memory.ignore_ids |= {str(i) for i in data["replaces"]}
    loaded = ai.load_photos((data["gallery"] + data["variant_images"])[:PER_FIND]) if memory else []
    twin = memory.in_store(loaded) if memory else None
    passed = set()
    while twin and data.get("design") and sibling_design(woo, twin["id"], data):
        passed.add(str(twin["id"]))          # another design of the same listing shares its photos: not a twin
        memory.ignore_ids.add(str(twin["id"]))
        twin = memory.in_store(loaded)
    if memory:
        memory.ignore_ids -= passed
    if twin:
        return {"Status": f"ALREADY IN STORE: same picture as {twin['name'][:90]!r}. Nothing was uploaded.",
                "Similar in store": f'=HYPERLINK("{twin["link"]}","Already in your store")'}

    seo = apply_edits(data["seo"], row)
    first_image = (data["gallery"] + data["variant_images"])[0]
    renamed = seo_image_url(first_image, seo["slug"], 1)
    paths = row_category_paths(cfg, data, row, catalog)

    # Options shoppers understand: colour names, readable sizes, a photo per colour.
    api_key = env("ANTHROPIC_API_KEY", required=False)
    plan = data.get("variant_plan")
    if plan is None and len(skus) > 1 and api_key:
        plan = variants.name_options(api_key, cfg, seo["title"], skus, hints=split_tags(row.get("Tags")))
    skus = variants.apply_plan(skus, plan)
    if variants.needs_chart(paths, skus, seo["title"]):
        chart, why = variants.build_chart(api_key, cfg, p.get("detail_images") or [], skus, paths, seo["title"])
        if chart:
            seo = {**seo, "description_html": variants.with_chart(seo["description_html"], chart)}
        elif not row["Status"].strip().upper().startswith("UPLOAD WITHOUT CHART"):
            return {"Status": "NEEDS SIZE CHART: the supplier gives none. To upload anyway, set Status to "
                              "UPLOAD WITHOUT CHART."}
    payload, variations, images = build_product(
        cfg, data, skus, seo, to_float(row["Price"]), [catalog.all_paths[c] for c in paths],
        tag_ids=woo.tag_ids(row_tags(cfg, data, row, catalog, paths, seo["title"])), seo_plugin=woo.seo_plugin(),
        rename_images=renamed != first_image and image_ok(renamed), google=google_fields(cfg, paths),
    )
    themes = {t["name"].lower(): t for t in (cfg.get("themes") or {}).values()}
    store_only = themes.get(str(data.get("theme") or "").lower(), {}).get("google_feed") is False
    if store_only or OTHER_BRAND.search(f'{row.get("Why", "")} {row.get("Title", "")}'):
        payload["meta_data"].append({"key": FEED_FLAG, "value": "no"})   # sold in the store, not sent to Google
    product = woo.create_product(payload)
    if variations:
        uploaded = {img.get("name"): img["id"] for img in product.get("images", [])}
        names = {url: f'{seo["slug"]}-{i}' for i, url in enumerate(images, start=1)}
        for v in variations:
            url = v.pop("_image_url", None)
            if url and uploaded.get(names.get(url)):
                v["image"] = {"id": uploaded[names[url]]}
        try:
            woo.create_variations(product["id"], variations)
        except Exception:
            woo.delete_product(product["id"])  # don't leave a half-made product behind
            raise
    if memory:
        memory.add_to_store(product["id"], seo["title"], product.get("permalink", ""), loaded)
    for old in data.get("replaces") or []:        # the product this one replaces: taken off the shop
        try:
            woo._req("PUT", f"products/{old}", json_body={"status": "draft"})
        except Exception as e:
            print(f"  could not hide replaced product {old}: {e}")
    status = "UPLOADED (draft)" if cfg["upload"]["status"] == "draft" else "UPLOADED (live)"
    return {"Status": status, "Store link": f'=HYPERLINK("{woo.admin_link(product["id"])}","Edit")', **extra}


def main():
    cfg = load_config()
    sheet = Sheet(env("GOOGLE_SERVICE_ACCOUNT_JSON"), env("SHEET_ID"))
    from .review import settle
    only = set((env("UPLOAD_ONLY", required=False) or "").replace(",", " ").split()) or None
    if only:
        print(f"[upload] only the {len(only)} products you reviewed; newer rows wait for your review")
    status_only = (env("UPLOAD_ONLY_STATUS", required=False) or "").strip().upper()
    if status_only:
        ids = {r["Product ID"].strip().lstrip("'") for _, r in sheet.rows() if r["Status"].strip().upper().startswith(status_only)}
        only = (only & ids) if only else ids
        print(f"[upload] only the {len(ids)} products whose status starts with {status_only}")
    # "All your call approved": the owner can approve every row with a given call in one go.
    calls = {c.strip().lower() for c in (env("UPLOAD_APPROVE_CALLS", required=False) or "").split(",") if c.strip()}
    if calls:
        ticks = {n: {"Approve": "TRUE"} for n, r in sheet.rows()
                 if (only is None or r["Product ID"].strip().lstrip("'") in only)
                 and r.get("Claude's call", "").strip().lower() in calls and r["Reject"].upper() != "TRUE"}
        sheet.set_many(ticks)
        print(f"[upload] approved {len(ticks)} rows marked {', '.join(sorted(calls))}, as you asked")
    settle(sheet, only)                 # your decisions vs Claude's calls; Claude's rejects you left alone are confirmed
    note_review(sheet)                  # rows ticked Reject leave Review and are remembered
    todo = [(n, r) for n, r in sheet.rows()
            if (only is None or r["Product ID"].strip().lstrip("'") in only)
            and r["Approve"].upper() == "TRUE" and r["Reject"].upper() != "TRUE"
            and (r["Status"].strip().upper() in READY or r["Status"].strip().upper().startswith(("NEW", "NEEDS CATEGORY", "NEEDS SIZE CHART", "UPLOAD WITHOUT CHART")))
            and r["Data"]]
    if not todo:
        print("Nothing approved to upload.")
        return

    ae = AliExpress(env("AE_APP_KEY"), env("AE_APP_SECRET"), ensure_token())
    woo = Woo(env("WC_URL"), env("WC_KEY"), env("WC_SECRET"))
    catalog = Catalog(woo.categories(), woo.tags(), cfg)
    memory = Memory(env("WC_URL"), woo.all_products(), catalog)
    memory.load_store(sheet)
    done = failed = 0
    gone, uploaded = [], []
    for n, row in todo:
        sheet.set(n, {"Status": "UPLOADING"})
        try:
            result = upload_row(cfg, ae, woo, catalog, row, memory)
            if result.pop("remove", False):           # out of stock: off the list, noted in History
                gone.append((n, row))
                print(f"Row {n}: out of stock on AliExpress, removed from the sheet")
                continue
            done += result["Status"].startswith("UPLOADED")
            m = re.search(r"post=(\d+)", str(result.get("Store link", "")))
            if m and result["Status"].startswith("UPLOADED"):
                uploaded.append(int(m.group(1)))
        except Exception as e:
            failed += 1
            result = {"Status": f"ERROR: {str(e)[:250]}. Set Status to RETRY to try again."}
        sheet.set(n, result)
        print(f"Row {n}: {result['Status']}")
    if gone:
        sheet.add_history([history_line("OUT OF STOCK", r["Product ID"].lstrip("'"), r["Title"], code=row_code(r)) for _, r in gone])
        sheet.remove_review_rows([n for n, _ in gone])
    plugin = woo.seo_plugin()
    seo_note = f"SEO fields written for {plugin}" if plugin in SEO_KEYS else "no SEO plugin found, so only titles, descriptions and alt text were set"
    sheet.log("upload", f"{len(todo)} approved rows: {done} uploaded, {failed} errors ({seo_note})")
    moved, gone_now = sheet.move_finished()   # Review keeps only rows that need a decision
    print(f"[tidy] {moved} finished rows moved to the Done tab, {gone_now} out-of-stock rows removed")
    if uploaded:                        # a look at the new products as shoppers see them
        from .postcheck import check
        lines, bad = check(woo, uploaded)
        summary = f"Checked {len(uploaded)} new products: " + ("all fine" if not bad else f"{bad} need a look: " + " | ".join(lines))
        print("[check] " + summary)
        sheet.log("check", summary[:45000])


if __name__ == "__main__":
    main()
