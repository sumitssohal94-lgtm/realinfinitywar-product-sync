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
