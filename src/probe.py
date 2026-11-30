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
    'the same photo' from 'different products' on the real catalogue."""
    import json
    import random
    import time

    from . import photos
    from .catalog import Catalog, term_name
    from .dedupe import POSSIBLE, SAME, index_from_rows, update_store_index, _prints_of
    from .sheet import Sheet
    from .util import load_config

    woo = Woo(env("WC_URL"), env("WC_KEY"), env("WC_SECRET"))
    products = woo.all_products()
    sheet = Sheet(env("GOOGLE_SERVICE_ACCOUNT_JSON"), env("SHEET_ID"))
    started = time.time()
    rows, done = update_store_index(products, sheet.store_index())
    if done:
        sheet.save_store_index(rows)
    with_photos = sum(1 for p in products if p.get("images"))
    print(f"INDEX: {len(rows)} of {len(products)} products indexed ({with_photos} have photos), "
          f"{done} fingerprinted now, {time.time() - started:.0f}s")

    def spread(values):
        values = sorted(values)
        pick = lambda q: values[min(len(values) - 1, int(q * len(values)))]
        return f"n={len(values)} min {values[0]} median {pick(.5)} p90 {pick(.9)} p99 {pick(.99)} max {values[-1]}" if values else "n=0"

    # 1. One photo at two sizes: the store's small copy against its full-size original.
    whole, product = [], []
    pictured = [p for p in products if p.get("images")]
    for p in random.Random(1).sample(pictured, min(70, len(pictured))):
        src = p["images"][0]["src"]
        small, full = photos.download(photos.thumbnail_url(src) or src), photos.download(src)
        if small is None or full is None:
            continue
        d = min((photos.distance(a, b) for a in photos.fingerprints(small) for b in photos.fingerprints(full)))
        whole.append(d[0])
        product.append(d[1])
    print(f"SAME PHOTO, TWO SIZES: whole-photo bits apart: {spread(whole)} | product-only bits apart: {spread(product)} "
          f"| within the 'same' limits {SAME}: {sum(1 for a, b in zip(whole, product) if a <= SAME[0] and b <= SAME[1])} of {len(whole)}")

    # 2. Different products: each photo's nearest photo that belongs to another product.
    entries = [(int(p[:64], 16), int(p[64:], 16), row[0], row[1], row[2]) for row in rows for p in row[4].split()]
    shared = {}
    for w, _, pid, _, _ in entries:
        shared.setdefault(w, set()).add(pid)
    generic = {w for w, pids in shared.items() if len(pids) >= 3}
    entries = [e for e in entries if e[0] not in generic]
    nearest, pairs = [], {}
    for i, (w, pr, pid, name, link) in enumerate(entries):
        best = None
        for j, (w2, pr2, pid2, name2, link2) in enumerate(entries):
            if pid2 == pid:
                continue
            d = (w ^ w2).bit_count()
            if best is None or d < best[0]:
                best = (d, (pr ^ pr2).bit_count(), j)
        if best:
            nearest.append(best[0])
            key = tuple(sorted((pid, entries[best[2]][2])))
            if key not in pairs or best[0] < pairs[key][0]:
                pairs[key] = (best[0], best[1], name, link, entries[best[2]][3], entries[best[2]][4])
    edges = [0, 5, 10, 15, 20, 30, 44, 60, 80, 100, 257]
    print(f"PHOTOS: {len(entries)} fingerprints, {len(generic)} shared by 3+ products left out. "
          "NEAREST PHOTO OF ANOTHER PRODUCT, whole-photo bits apart: "
          + " | ".join(f"{a}-{b - 1}: {sum(1 for d in nearest if a <= d < b)}" for a, b in zip(edges, edges[1:])))
    same = [v for v in pairs.values() if v[0] <= SAME[0] and v[1] <= SAME[1]]
    close = [v for v in pairs.values() if not (v[0] <= SAME[0] and v[1] <= SAME[1]) and v[0] <= POSSIBLE[0] and v[1] <= POSSIBLE[1]]
    whole_only = [v for v in pairs.values() if v[0] <= SAME[0] and v[1] > SAME[1]]
    print(f"PRODUCT PAIRS IN THE STORE: {len(same)} share a photo under the 'same' limits, {len(close)} more under the "
          f"'possible' limits, {len(whole_only)} are close on the whole photo but not on the product")
    for label, group in (("SAME", same), ("POSSIBLE", close), ("WHOLE ONLY", whole_only)):
        for d, d2, name, link, name2, link2 in sorted(group)[:14] + sorted(group)[-8:]:
            print(f"  {label} {d}/{d2}: {name[:48]!r} {link.rsplit('/', 2)[-2][:40]} <> {name2[:48]!r} {link2.rsplit('/', 2)[-2][:40]}")

    # 3. The products waiting in the sheet: is any of them already in the store?
    index = index_from_rows(rows)
    for n, r in sheet.rows():
        try:
            gallery = json.loads(r["Data"]).get("gallery") or []
        except ValueError:
            continue
        hit = index.closest(_prints_of(gallery), (256, 64))
        if hit:
            print(f"SHEET ROW {n} {r['Title'][:40]!r}: nearest store photo {hit[0]}/{hit[1]} bits apart: {hit[2]['name'][:50]!r}")

    # 4. Can the shop itself show "this category + this tag"? (for the 'Similar in store' link)
    catalog = Catalog(woo.categories(), woo.tags(), load_config())
    tag = catalog.tag_terms.get("spiderman")
    cat_id = catalog.all_paths.get("Collectibles > Keychain")
    cat = catalog.category_terms.get(cat_id)
    if tag and cat:
        expected = sum(1 for p in products if any(c["id"] == cat_id for c in p["categories"]) and any(t["id"] == tag["id"] for t in p["tags"]))
        chain, c = [], cat
        while c:
            chain.insert(0, c["slug"])
            c = catalog.category_terms.get(c.get("parent"))
        base = env("WC_URL").rstrip("/")
        for url in (f"{base}/?post_type=product&product_cat={cat['slug']}&product_tag={tag['slug']}",
                    f"{base}/product-category/{'/'.join(chain)}/?product_tag={tag['slug']}",
                    f"{base}/product-tag/{tag['slug']}/?product_cat={cat['slug']}"):
            try:
                r = requests.get(url, timeout=40, headers={"User-Agent": "Mozilla/5.0"})
                count = re.search(r"(?:of|all)\s+(\d+)\s+results", r.text)
                print(f"FILTER LINK: {url} -> {r.status_code} {r.url} | products on page: {len(re.findall(r'type-product', r.text))} "
                      f"| result count text: {count.group(0) if count else 'none'} | expected {expected}")
            except requests.RequestException as e:
                print(f"FILTER LINK: {url} -> failed {e}")
