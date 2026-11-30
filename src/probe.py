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
    index = index_from_rows(rows)
    shared = sum(1 for _, _, ref in index.entries if ref["shared"])
    print(f"INDEX: {len(rows)} of {len(products)} products, {done} fingerprinted now, {len(index)} fingerprints, "
          f"{shared} of shared pictures, {time.time() - started:.0f}s")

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
    step = max(1, len(found) // 110)
    judged = []
    for d, d2, ref, ref2 in found[::step]:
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
    for n, r in sheet.rows():
        try:
            gallery = json.loads(r["Data"]).get("gallery") or []
        except ValueError:
            continue
        best = None
        for url in gallery[:4]:
            img = photos.download(url)
            if img is None:
                continue
            for d, d2, ref in index.near(photos.fingerprints(img), SHORTLIST, top=2):
                theirs = picture(ref)
                look = photos.closest_look(photos.tiny(img), photos.tiny(theirs)) if theirs is not None else (999, 999)
                if best is None or look < best[2]:
                    best = (d, d2, look, ref)
        print(f"SHEET ROW {n} {r['Title'][:42]!r}: " + (
            f"fingerprint {best[0]}/{best[1]}, closer look {best[2][0]:.1f}/{best[2][1]:.1f}, shared={best[3]['shared']}: "
            f"{best[3]['name'][:50]!r} {best[3]['link']}" if best else "no store picture comes close"))
