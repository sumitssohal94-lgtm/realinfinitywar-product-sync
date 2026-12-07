"""Fix the variants of products already in the store: real colour names, a photo per colour,
readable sizes in order, one price per colour, and a size chart for clothing.

REPAIR_ACTION:
  dump   print what AliExpress returns for the listings in REPAIR_PRODUCTS (AliExpress IDs)
  plan   work out the fixes and print them; nothing changes
  apply  make the fixes in the store
REPAIR_PRODUCTS: store product IDs separated by commas, or since:YYYY-MM-DD for every product
the system uploaded since that day.

Only the options, their photos, their prices and the size chart change. Titles, descriptions
(apart from the chart), SEO, links and product codes stay as they are."""
import html
import json

from . import ai, photos, variants
from .aliexpress import parse_product
from .dedupe import SAME_PICTURE
from .upload import image_ok, seo_image_url
from .util import env, load_config


def meta(obj, key):
    return next((m.get("value") for m in obj.get("meta_data") or [] if m.get("key") == key), None)


def dump(ae, cfg, pids):
    store = cfg["store"]
    for pid in pids:
        raw = ae.product_get(pid, store["ship_to_country"], store["currency"], store["language"])
        print(f"===== {pid}: {len(json.dumps(raw))} characters")

        def walk(o, path=""):
            if isinstance(o, dict):
                for k, v in o.items():
                    walk(v, f"{path}.{k}")
            elif isinstance(o, list):
                for i, v in enumerate(o[:3]):
                    walk(v, f"{path}[{i}]")
            else:
                s = str(o)
                print(f"  {path} = {s[:300]}{'...(' + str(len(s)) + ')' if len(s) > 300 else ''}")
        walk(raw)


def store_products(woo, spec):
    if spec.startswith("since:"):
        day, out, page = spec.split(":", 1)[1].strip(), [], 1
        while page <= 30:
            after = day if "T" in day else f"{day}T00:00:00"          # since:2026-12-06 or since:2026-12-06T18:00:00
            batch = woo._req("GET", "products", params={"after": after, "per_page": 100, "page": page,
                                                        "status": "publish"})
            out += batch
            if len(batch) < 100:
                break
            page += 1
        return [p for p in out if meta(p, "_ae_product_id")]
    return [woo._req("GET", f"products/{i.strip()}") for i in spec.split(",") if i.strip()]


def all_variations(woo, product_id):
    out, page = [], 1
    while page <= 10:
        batch = woo._req("GET", f"products/{product_id}/variations", params={"per_page": 100, "page": page})
        out += batch
        if len(batch) < 100:
            break
        page += 1
    return out


def money(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


class Photos:
    """Matches supplier photos to photos already in a product's gallery, so nothing is uploaded twice."""

    def __init__(self, gallery):
        self.gallery = []
        for img in gallery:
            pic = photos.store_photo(img["src"])
            if pic is not None:
                self.gallery.append((img["id"], photos.tiny(pic)))

    def find(self, url):
        pic = photos.download(url)
        if pic is None:
            return None, False
        mine = photos.tiny(pic)
        for media_id, theirs in self.gallery:
            worst, average = photos.closest_look(mine, theirs)
            if worst <= SAME_PICTURE[0] and average <= SAME_PICTURE[1]:
                return media_id, True
        return None, True


def plan_product(ae, cfg, api_key, woo, product, paths):
    """What would change for one product, or None when it has no options."""
    if product.get("type") != "variable":
        return None
    store = cfg["store"]
    pid = meta(product, "_ae_product_id")
    vars_ = all_variations(woo, product["id"])
    ap = parse_product(ae.product_get(pid, store["ship_to_country"], store["currency"], store["language"]))
    by_sku = {s["sku_id"]: s for s in ap["skus"]}
    drop = {a.lower() for a in cfg["variants"]["drop_attributes"]}
    rows = [(v, by_sku.get(str(meta(v, "_ae_sku_id") or ""))) for v in vars_]
    matched = [s for _, s in rows if s]
    if not matched:
        return {"product": product, "skip": "its AliExpress options no longer match"}
    # The options this product offers: the supplier's, without hidden ones (Ships From) and without
    # one that has the same value on every variant (the design this product was split into).
    values = {}
    for s in matched:
        for p in s["props"]:
            values.setdefault(p["name"], set()).add(p["value"])
    keep = {n for n, vals in values.items() if n.lower() not in drop and len(vals) > 1}
    rows = [(v, {**s, "props": [p for p in s["props"] if p["name"] in keep]} if s else None) for v, s in rows]
    matched = [s for _, s in rows if s]
    if len(vars_) > 1 and any(not s["props"] for s in matched):
        return {"product": product, "skip": "some variants would be left without options"}
    plan = variants.name_options(api_key, cfg, html.unescape(product["name"]), matched,
                                 hints=[html.unescape(t["name"]) for t in product.get("tags") or []])
    opts = plan["options"]

    changes, seen = [], {}
    for v, s in rows:
        if not s:
            changes.append({"id": v["id"], "keep": True})
            continue
        attrs, image = [], ""
        for p in s["props"]:
            o = opts.get(p["name"])
            if o and o["kind"] == "junk":
                continue
            attrs.append({"name": o["name"] if o else p["name"],
                          "option": o["labels"].get(p["value"], p["value"]) if o else p["value"]})
            if p.get("image") and not image and (not o or o.get("photo_ok", {}).get(p["value"], True)):
                image = p["image"]
        key = tuple((a["name"], a["option"].lower()) for a in attrs)
        change = {"id": v["id"], "attributes": attrs, "image_url": image, "old": v.get("attributes"),
                  "regular": money(v.get("regular_price")), "sale": money(v.get("sale_price")),
                  "group": tuple((a["name"], a["option"]) for a in attrs if not variants.is_size_attr(a["name"]))}
        if key in seen:                       # two supplier values that mean the same thing: keep the cheaper
            other = seen[key]
            loser = change if change["regular"] >= other["regular"] else other
            loser["hide"] = True
            if loser is other:
                seen[key] = change
        else:
            seen[key] = change
        changes.append(change)
    live = [c for c in changes if not c.get("keep") and not c.get("hide")]

    # one price per colour: every size sells at the dearest size's price
    best = {}
    for c in live:
        if c["group"] not in best or c["regular"] > best[c["group"]]["regular"]:
            best[c["group"]] = c
    for c in live:
        c["new_regular"], c["new_sale"] = best[c["group"]]["regular"], best[c["group"]]["sale"]

    order = {}
    for c in live:
        for a in c["attributes"]:
            vals = order.setdefault(a["name"], [])
            if a["option"] not in vals:
                vals.append(a["option"])
    order = {n: variants._ordered(n, v) for n, v in order.items()}

    cat_paths = [paths.get(c["id"], html.unescape(c.get("name", ""))) for c in product.get("categories") or []]
    named = [{"props": [{"name": a["name"], "value": a["option"]} for a in c["attributes"]]} for c in live]
    chart, why = None, ""
    if variants.needs_chart(cat_paths, named, product["name"]):
        chart, why = variants.build_chart(api_key, cfg, ap.get("detail_images") or [], named, cat_paths, product["name"])
    return {"product": product, "plan": plan, "changes": changes, "order": order, "chart": chart, "chart_why": why}


def describe(r):
    p = r["product"]
    lines = [f"--- {p['id']} {html.unescape(p['name'])[:70]}  {p.get('permalink', '')}"]
    if r.get("skip"):
        return lines + [f"  skipped: {r['skip']}"]
    for raw, o in r["plan"]["options"].items():
        pairs = ", ".join(f"{k} -> {v}" for k, v in list(o["labels"].items())[:12])
        lines.append(f"  {raw} -> {o['name']} [{o['kind']}]: {pairs}")
    ch = r["changes"]
    live = [c for c in ch if not c.get("keep") and not c.get("hide")]
    lines.append("  options: " + " | ".join(f"{n}: {', '.join(v)}" for n, v in r["order"].items()))
    lines.append(f"  variants: {len(ch)}; with own photo: {sum(1 for c in live if c.get('image_url'))}; "
                 f"price changes: {sum(1 for c in live if c['new_regular'] != c['regular'])}; "
                 f"duplicates hidden: {sum(1 for c in ch if c.get('hide'))}; untouched: {sum(1 for c in ch if c.get('keep'))}")
    if r["chart"] is not None:
        lines.append(f"  size chart ({r['chart_why']}): {r['chart']['columns']} x {len(r['chart']['rows'])} rows")
    elif r["chart_why"]:
        lines.append(f"  size chart: none ({r['chart_why']})")
    return lines


def apply(woo, r):
    """Make the changes for one product. Returns the store's error messages, if any."""
    p = r["product"]
    changes = [c for c in r["changes"] if not c.get("keep")]
    # photos: use the gallery's copy when it has one; add the others to the gallery
    gallery = p.get("images") or []
    finder = Photos(gallery)
    ids = {}
    for c in changes:
        url = c.get("image_url")
        if url and url not in ids:
            ids[url], _ = finder.find(url)
    new = [u for u, m in ids.items() if m is None]
    if new:
        slug = p.get("slug") or "product"
        def src(u, i):                      # a readable file name, as new uploads get
            named = seo_image_url(u, f"{slug}-option", i)
            return named if named != u and image_ok(named) else u
        images = [{"id": img["id"]} for img in gallery] + [
            {"src": src(u, i), "name": f"{slug}-option-{i}", "alt": html.unescape(p["name"])[:120]} for i, u in enumerate(new, 1)]
        updated = woo._req("PUT", f"products/{p['id']}", json_body={"images": images}, timeout=300, retry=False)
        by_name = {img.get("name"): img["id"] for img in updated.get("images") or []}
        for i, u in enumerate(new, 1):
            ids[u] = by_name.get(f"{slug}-option-{i}")

    names = {n.lower() for n in r["order"]}
    specs = variants.clean_specs([a for a in p.get("attributes") or [] if not a.get("variation")
                                  and a["name"].lower() not in names], list(r["order"]))
    attributes = [{"name": n, "options": v, "variation": True, "visible": True, "position": i}
                  for i, (n, v) in enumerate(r["order"].items())]
    attributes += [{"name": a["name"], "options": a["options"], "variation": False, "visible": a.get("visible", True),
                    "position": len(r["order"]) + i} for i, a in enumerate(specs)]
    body = {"attributes": attributes}
    if r["chart"] is not None:
        body["description"] = variants.with_chart(p.get("description") or "", r["chart"])
    woo._req("PUT", f"products/{p['id']}", json_body=body, timeout=300, retry=False)

    updates = []
    for c in changes:
        u = {"id": c["id"], "attributes": c["attributes"]}
        if c.get("hide"):
            u["status"] = "private"
        else:
            if c["new_regular"]:
                u["regular_price"] = f"{c['new_regular']:.2f}"
            u["sale_price"] = f"{c['new_sale']:.2f}" if c["new_sale"] else ""
        if c.get("image_url") and ids.get(c["image_url"]):
            u["image"] = {"id": ids[c["image_url"]]}
        updates.append(u)
    errors = []
    for i in range(0, len(updates), 50):
        res = woo._req("POST", f"products/{p['id']}/variations/batch", json_body={"update": updates[i:i + 50]},
                       timeout=300, retry=False)
        errors += [x["error"]["message"] for x in res.get("update", []) if x.get("error")]
    return errors


def main():
    from .aliexpress import AliExpress
    from .auth import ensure_token
    from .merchant import category_paths
    from .woo import Woo
    cfg = load_config()
    action = env("REPAIR_ACTION", required=False, default="plan") or "plan"
    ae = AliExpress(env("AE_APP_KEY"), env("AE_APP_SECRET"), ensure_token())
    spec = env("REPAIR_PRODUCTS")
    if action == "dump":
        dump(ae, cfg, [p.strip() for p in spec.split(",") if p.strip()])
        return
    woo = Woo(env("WC_URL"), env("WC_KEY"), env("WC_SECRET"))
    api_key = env("ANTHROPIC_API_KEY")
    paths = category_paths(woo.categories())
    limit = int(env("REPAIR_LIMIT", required=False, default="0") or 0)
    products = [p for p in store_products(woo, spec) if p.get("type") == "variable"]
    if limit:
        products = products[:limit]
    print(f"{len(products)} products with options to check")
    done = fixed = 0
    no_chart = []
    for p in products:
        try:
            r = plan_product(ae, cfg, api_key, woo, p, paths)
        except Exception as e:
            print(f"--- {p['id']} error while planning: {e}")
            continue
        if not r:
            continue
        print("\n".join(describe(r)))
        done += 1
        if r.get("chart_why", "").startswith("no size chart"):
            no_chart.append(f"{p['id']} {html.unescape(p['name'])[:60]}")
        if action == "apply" and not r.get("skip"):
            try:
                errors = apply(woo, r)
                fixed += 1
                print("  applied" + (" with errors: " + "; ".join(errors[:3]) if errors else ""))
            except Exception as e:
                print(f"  could not apply: {e}")
    print(f"[repair] {done} products checked, {fixed} fixed. Clothing with no size chart: {len(no_chart)}"
          + (" - " + " | ".join(no_chart[:40]) if no_chart else "") + f". AI cost about ${ai.cost_usd():.2f}")


if __name__ == "__main__":
    main()
