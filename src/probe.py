"""Facts about the store's existing products, printed to the job log (run with the 'probe' option).

Answers: how many products there are, whether they remember which AliExpress listing
they came from, and where their photos live."""
import re
from collections import Counter

import requests

from .util import env
from .woo import Woo

AE_ID = re.compile(r"^(?:1005\d{12}|3256\d{12}|4000\d{9,12}|32\d{9}|33\d{9})$")


def shape(text):
    """'AE-1005001234' -> 'AA-9{10}': the pattern of a SKU without its value."""
    out = re.sub(r"[A-Za-z]", "A", re.sub(r"\d", "9", str(text)))
    return re.sub(r"(9+)", lambda m: f"9{{{len(m.group(1))}}}", re.sub(r"A+", "A", out))


def main():
    woo = Woo(env("WC_URL"), env("WC_KEY"), env("WC_SECRET"))

    light, page = [], 1
    while page <= 60:
        batch = woo._req("GET", "products", params={"per_page": 100, "page": page, "_fields": "id,status,type,sku"})
        light.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    print(f"PRODUCTS: {len(light)} | by status: {dict(Counter(p['status'] for p in light))} "
          f"| by type: {dict(Counter(p['type'] for p in light))}")
    skus = [p.get("sku") or "" for p in light]
    print(f"SKUS: {sum(1 for s in skus if s)} of {len(skus)} filled | patterns: "
          + " | ".join(f"{k} x{v}" for k, v in Counter(shape(s) for s in skus if s).most_common(12)))
    print("SKU SAMPLES: " + " | ".join([s for s in skus if s][:6] + [s for s in skus if s][-6:]))
    print(f"SKUS THAT LOOK LIKE ALIEXPRESS IDS: {sum(1 for s in skus if AE_ID.match(re.sub(r'[^0-9]', '', s)))}")

    full = []
    for order in ("asc", "desc"):                      # the 100 oldest and the 100 newest products
        full += woo._req("GET", "products", params={"per_page": 100, "page": 1, "orderby": "id", "order": order})
    keys, hits, hosts, per_product = Counter(), {}, Counter(), []
    for p in full:
        per_product.append(len(p.get("images") or []))
        for img in p.get("images") or []:
            hosts[re.sub(r"^https?://([^/]+)/.*$", r"\1", img.get("src", ""))] += 1
        for m in p.get("meta_data") or []:
            key, value = str(m.get("key")), m.get("value")
            keys[key] += 1
            text = value if isinstance(value, str) else str(value)
            if "aliexpress" in text.lower() or AE_ID.match(text.strip()):
                hits.setdefault(key, [0, text[:90]])[0] += 1
        if p.get("external_url"):
            hits.setdefault("external_url", [0, p["external_url"][:90]])[0] += 1
        for field in ("description", "short_description", "purchase_note"):
            if "aliexpress" in (p.get(field) or "").lower():
                hits.setdefault(f"text:{field}", [0, ""])[0] += 1
    if full:
        newest = full[min(100, len(full) - 1)]
        print(f"SAMPLE: {len(full)} products (oldest and newest), created {full[0]['date_created'][:10]} to {newest['date_created'][:10]}")
    print("META KEYS: " + " | ".join(f"{k} x{v}" for k, v in keys.most_common(60)))
    print("ALIEXPRESS TRACES: " + (" | ".join(f"{k} x{n} e.g. {sample!r}" for k, (n, sample) in hits.items()) or "none"))
    per_product.sort()
    print(f"PHOTOS PER PRODUCT: min {per_product[0]} median {per_product[len(per_product) // 2]} max {per_product[-1]} "
          f"| hosted on: {dict(hosts.most_common(4))}")

    tried = 0
    for p in full:
        images = p.get("images") or []
        if not images or tried >= 6:
            continue
        tried += 1
        src = images[0]["src"]
        small = re.sub(r"\.(jpe?g|png|webp)$", r"-300x300.\1", src, flags=re.I)
        sizes = []
        for label, url in (("full", src), ("300px", small)):
            try:
                r = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
                sizes.append(f"{label} {r.status_code} {len(r.content) // 1024}KB {r.headers.get('content-type', '')}")
            except requests.RequestException as e:
                sizes.append(f"{label} failed {type(e).__name__}")
        print(f"PHOTO CHECK: {src[-70:]} -> " + "; ".join(sizes))


if __name__ == "__main__":
    main()


def photos_report():
    """Build the store's photo index and print how well photo matching separates
    'the same picture' from 'different products' on the real catalogue."""
    import json
    import random
    import time

    from . import photos
    from .dedupe import SAME_PICTURE, SHORTLIST, index_from_rows, update_store_index
    from .sheet import Sheet

    woo = Woo(env("WC_URL"), env("WC_KEY"), env("WC_SECRET"))
    products = woo.all_products()
    by_id = {str(p["id"]): p for p in products}
    sheet = Sheet(env("GOOGLE_SERVICE_ACCOUNT_JSON"), env("SHEET_ID"))
    started = time.time()
    rows, done = update_store_index(products, sheet.store_index())
    if done:
        sheet.save_store_index(rows)
    index, left_out = index_from_rows(rows)
    print(f"INDEX: {len(rows)} of {len(products)} products, {done} fingerprinted now, {len(index)} fingerprints in use, "
          f"{left_out} pictures left out as shared, {time.time() - started:.0f}s")

    def spread(values):
        values = sorted(values)
        pick = lambda q: values[min(len(values) - 1, int(q * len(values)))]
        return (f"n={len(values)} min {values[0]:.0f} median {pick(.5):.0f} p90 {pick(.9):.0f} p99 {pick(.99):.0f} "
                f"max {values[-1]:.0f}") if values else "n=0"

    def picture(ref):
        images = (by_id.get(ref["id"]) or {}).get("images") or []
        return photos.store_photo(images[ref["photo"]]["src"]) if ref["photo"] < len(images) else None

    # 1. One picture at two sizes: the store's small copy against its full-size original.
    whole, product, worst, average = [], [], [], []
    pictured = [p for p in products if p.get("images")]
    for p in random.Random(1).sample(pictured, min(70, len(pictured))):
        src = p["images"][0]["src"]
        small, full = photos.download(photos.thumbnail_url(src) or src), photos.download(src)
        if small is None or full is None:
            continue
        d = min(photos.distance(a, b) for a in photos.fingerprints(small) for b in photos.fingerprints(full))
        look = photos.closest_look(photos.tiny(small), photos.tiny(full))
        whole.append(d[0]); product.append(d[1]); worst.append(look[0]); average.append(look[1])
    print(f"SAME PICTURE, TWO SIZES: fingerprint whole {spread(whole)} | product {spread(product)} "
          f"| closer look: worst block {spread(worst)} | average {spread(average)} "
          f"| pass shortlist {SHORTLIST}: {sum(1 for a, b in zip(whole, product) if a <= SHORTLIST[0] and b <= SHORTLIST[1])} "
          f"| pass closer look {SAME_PICTURE}: {sum(1 for a, b in zip(worst, average) if a <= SAME_PICTURE[0] and b <= SAME_PICTURE[1])} of {len(whole)}")

    # 2. Pictures of DIFFERENT store products whose fingerprints are close: what does the closer look say?
    entries = index.entries
    pairs = {}
    for i, (w, pr, ref) in enumerate(entries):
        for w2, pr2, ref2 in entries[i + 1:]:
            if ref2["id"] == ref["id"]:
                continue
            d = (w ^ w2).bit_count()
            if d > SHORTLIST[0]:
                continue
            d2 = (pr ^ pr2).bit_count()
            if d2 > SHORTLIST[1]:
                continue
            key = (ref["id"], ref["photo"], ref2["id"], ref2["photo"])
            if key not in pairs or (d, d2) < pairs[key][:2]:
                pairs[key] = (d, d2, ref, ref2)
    found = sorted(pairs.values(), key=lambda v: v[:2])
    print(f"STORE: {len(found)} pairs of pictures from different products pass the shortlist "
          f"({sum(1 for v in found if v[0] <= 6)} at 0-6 bits, {sum(1 for v in found if 6 < v[0] <= 20)} at 7-20, "
          f"{sum(1 for v in found if v[0] > 20)} at 21-{SHORTLIST[0]})")
    judged = []
    for d, d2, ref, ref2 in found[:160]:
        a, b = picture(ref), picture(ref2)
        if a is None or b is None:
            continue
        look = photos.closest_look(photos.tiny(a), photos.tiny(b))
        judged.append((d, d2, look, ref, ref2))
        print(f"  PAIR {d:3}/{d2:2} look {look[0]:5.1f}/{look[1]:4.1f} {'SAME' if look[0] <= SAME_PICTURE[0] and look[1] <= SAME_PICTURE[1] else 'diff'} "
              f"photo {ref['photo']}/{ref2['photo']}: {ref['name'][:44]!r} <> {ref2['name'][:44]!r}")
    for low, high in ((0, 6), (7, 20), (21, SHORTLIST[0])):
        group = [j for j in judged if low <= j[0] <= high]
        print(f"STORE PAIRS {low}-{high} bits: {len(group)} looked at, worst block {spread([j[2][0] for j in group])}, "
              f"judged the same picture: {sum(1 for j in group if j[2][0] <= SAME_PICTURE[0] and j[2][1] <= SAME_PICTURE[1])}")

    # 3. The products waiting in the sheet: is any of them already in the store?
    from . import ai
    from .dedupe import Memory
    memory = Memory(env("WC_URL"), products, None)
    memory.store = index
    for n, r in sheet.rows():
        try:
            gallery = json.loads(r["Data"]).get("gallery") or []
        except ValueError:
            continue
        loaded = ai.load_photos(gallery[:4])
        verdict, match = memory.check(loaded)
        near = [(d, d2, ref["name"][:40]) for photo in loaded for d, d2, ref in index.near(photo["prints"], SHORTLIST, top=1)]
        print(f"SHEET ROW {n} {r['Title'][:42]!r}: " + (f"ALREADY IN STORE: {match['name'][:50]!r} {match['link']}" if verdict == "store"
                                                        else f"new (pictures that came close: {near or 'none'})"))


def sheet_report():
    """Print what the review sheet holds right now: the Review rows, History and the store index."""
    from .sheet import HEADERS, Sheet
    sheet = Sheet(env("GOOGLE_SERVICE_ACCOUNT_JSON"), env("SHEET_ID"))
    header = sheet.review.row_values(1)
    print(f"REVIEW COLUMNS ({len(header)}): {' | '.join(header)}" + ("" if header == HEADERS else "  <-- differs from the expected layout"))
    for n, r in sheet.rows():
        if r["Product ID"]:
            print(f"ROW {n}: approve={r['Approve'] or '-'} reject={r['Reject'] or '-'} status={r['Status'][:70]!r} price={r['Price']} "
                  f"title={r['Title'][:46]!r} category={r['Category'].replace(chr(10), ' + ')[:60]!r} tags={r['Tags'][:70]!r} "
                  f"similar={r['Similar in store']!r}")
    history = sheet.history()
    print(f"HISTORY: {len(history)} lines: " + " | ".join(
        f"{h['Event']} {h['Product ID']} {h['Title'][:28]!r} photos={len(h['Photos'].split())} prints={len(h['Photo fingerprints'].replace('|', ' ').split())}"
        for h in history[-12:]))
    index = sheet.store_index()
    print(f"STORE INDEX: {len(index)} products" + (f", e.g. {next(iter(index.items()))[1]['key']}" if index else ""))
    print("TABS: " + " | ".join(f"{ws.title}{' (hidden)' if getattr(ws, 'isSheetHidden', False) else ''}" for ws in sheet.book.worksheets()))


def pricing_report():
    """How the store's own price points have sold, to ground a pricing rule in what works here.
    Only totals are read and printed: units sold per product, and store-wide order totals."""
    from collections import defaultdict
    from datetime import date, datetime, timedelta

    from .catalog import Catalog
    from .util import load_config

    woo = Woo(env("WC_URL"), env("WC_KEY"), env("WC_SECRET"))
    catalog = Catalog(woo.categories(), woo.tags(), load_config())
    paths = {i: p for p, i in catalog.all_paths.items()}

    products, page = [], 1
    while page <= 60:
        batch = woo._req("GET", "products", params={
            "per_page": 100, "page": page, "status": "publish",
            "_fields": "id,price,regular_price,sale_price,total_sales,categories,date_created,type"})
        products.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    today = datetime.now()
    rows = []
    for p in products:
        try:
            price = float(p.get("price") or 0)
        except ValueError:
            continue
        if price <= 0:
            continue
        try:
            years = max((today - datetime.fromisoformat(p["date_created"])).days / 365.0, 0.25)
        except (KeyError, ValueError):
            years = 1.0
        rows.append({"price": price, "sold": int(p.get("total_sales") or 0), "years": years,
                     "sale": bool(p.get("sale_price")), "cats": [c["id"] for c in p.get("categories") or []]})
    sold = sum(r["sold"] for r in rows)
    print(f"PRODUCTS: {len(rows)} priced, {sold} units sold in all, {sum(1 for r in rows if r['sold'] == 0)} never sold, "
          f"{sum(1 for r in rows if r['sale'])} with a sale price, typical age {sorted(r['years'] for r in rows)[len(rows) // 2]:.1f} years")

    def line(group):
        units, years = sum(r["sold"] for r in group), sum(r["years"] for r in group)
        return (f"{len(group)} products, {units} sold, {units / years:.2f} per product-year, "
                f"{100 * sum(1 for r in group if r['sold']) // len(group)}% ever sold")

    edges = [(0, 10), (10, 13), (13, 16), (16, 20), (20, 25), (25, 30), (30, 40), (40, 60), (60, 100), (100, 10000)]
    print("BY PRICE, WHOLE STORE: " + " | ".join(
        f"${a}-{b - 0.01:.2f}: {line(g)}" for a, b in edges if (g := [r for r in rows if a <= r["price"] < b])))

    by_cat = defaultdict(list)
    for r in rows:
        for c in r["cats"]:
            by_cat[c].append(r)
    leaves = [(c, g) for c, g in by_cat.items() if c in paths and len(g) >= 12]
    for c, group in sorted(leaves, key=lambda kv: paths[kv[0]]):
        points = defaultdict(list)
        for r in group:
            points[r["price"]].append(r)
        top = sorted(points.items(), key=lambda kv: -len(kv[1]))[:6]
        print(f"CATEGORY {paths[c]}: {line(group)} || " + " | ".join(f"${price:.2f}: {line(g)}" for price, g in sorted(top)))

    end = date.today()
    for label, days in (("LAST 12 MONTHS", 365), ("LAST 90 DAYS", 90)):
        try:
            report = woo._req("GET", "reports/sales", params={"date_min": str(end - timedelta(days=days)), "date_max": str(end)})
            r = report[0] if isinstance(report, list) and report else {}
            orders, items = int(r.get("total_orders") or 0), int(r.get("total_items") or 0)
            total = float(r.get("total_sales") or 0)
            print(f"ORDERS {label}: orders={orders} items={items} sales={total:.0f} shipping charged={float(r.get('total_shipping') or 0):.0f} "
                  f"refunds={float(r.get('total_refunds') or 0):.0f} discounts={float(r.get('total_discount') or 0):.0f}"
                  + (f" | average order ${total / orders:.2f}, {items / orders:.2f} items per order" if orders else ""))
        except Exception as e:
            print(f"ORDERS {label}: not available ({e})")
    try:
        for zone in woo._req("GET", "shipping/zones"):
            methods = woo._req("GET", f"shipping/zones/{zone['id']}/methods")
            shown = []
            for m in methods:
                if not m.get("enabled"):
                    continue
                s = m.get("settings") or {}
                cost = (s.get("cost") or {}).get("value", "")
                free_over = (s.get("min_amount") or {}).get("value", "")
                shown.append(f"{m.get('method_id')}" + (f" cost {cost}" if cost else "") + (f" free over {free_over}" if free_over else ""))
            print(f"SHIPPING ZONE {zone.get('name')!r}: " + ("; ".join(shown) or "no methods"))
    except Exception as e:
        print(f"SHIPPING: not available ({e})")


def links_report():
    """Which existing products still record the AliExpress listing they came from, and where."""
    from collections import Counter
    woo = Woo(env("WC_URL"), env("WC_KEY"), env("WC_SECRET"))
    found, keys, samples, with_id, statuses, variable = [], Counter(), {}, 0, Counter(), 0
    page = 1
    while page <= 60:
        batch = woo._req("GET", "products", params={"per_page": 100, "page": page, "_fields": "id,status,type,meta_data,variations"})
        found.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    ids = Counter()
    for p in found:
        statuses[p["status"]] += 1
        variable += p["type"] == "variable"
        hit = None
        for m in p.get("meta_data") or []:
            key, text = str(m.get("key")), str(m.get("value"))
            if re.search(r"ali|adsw|external|source|supplier|vendor", key, re.I) or "aliexpress" in text.lower():
                keys[key] += 1
                samples.setdefault(key, text[:110])
                ident = re.search(r"(1005\d{12}|3256\d{12}|\b\d{11}\b)", text)
                if ident and not hit:
                    hit = ident.group(1)
        if hit:
            with_id += 1
            ids[hit] += 1
    print(f"LINKS: {len(found)} products ({dict(statuses)}), {variable} variable; {with_id} carry an AliExpress-looking ID; "
          f"{len(ids)} distinct IDs; {sum(1 for n in ids.values() if n > 1)} IDs shared by several products")
    print("LINK KEYS: " + " | ".join(f"{k} x{n} e.g. {samples[k]!r}" for k, n in keys.most_common(25)))
    print("ID SAMPLES: " + ", ".join(list(ids)[:8]))
    sample = next((p for p in found if p["type"] == "variable" and p.get("variations")), None)
    if sample:
        v = woo._req("GET", f"products/{sample['id']}/variations/{sample['variations'][0]}")
        print("VARIATION META: " + " | ".join(f"{m['key']}={str(m['value'])[:70]!r}" for m in v.get("meta_data") or [])
              + f" | attributes={v.get('attributes')}")
    r = requests.get(env("WC_URL").rstrip("/") + "/wp-json/", timeout=40, headers={"User-Agent": "Mozilla/5.0"})
    spaces = r.json().get("namespaces", []) if r.ok else []
    print("PLUGIN APIS: " + ", ".join(s for s in spaces if not s.startswith(("wp/", "oembed", "wp-site-health", "wp-block-editor"))))
