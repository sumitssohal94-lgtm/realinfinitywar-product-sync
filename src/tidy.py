"""One-off clean-up of products already uploaded, to the rules agreed on Dec 4, 2026:
- Cosplay tag only on costumes, masks, wigs and props
- Doctor Doom tag only on products that show Doctor Doom
- one Huntrix tag (HUNTR/X merged into it)
- no supplier safety age ("14+", "18+") and no detail line that repeats an option
- products with fewer than 3 photos get extra views from the supplier's own photos, only ones
  that show this exact product and carry nothing from the supplier (no logo, name, text, QR code)

TIDY_ACTION: plan (print only) or apply. TIDY_PRODUCTS: since:YYYY-MM-DD or store IDs."""
import html
import re

from . import ai, photos, variants
from .aliexpress import parse_product
from .catalog import restrict_tags, tag_key
from .repair import Photos, meta, store_products
from .upload import image_ok, seo_image_url
from .util import env, load_config

DOOM = re.compile(r"\bdoom\b", re.I)          # 'Doctor Doom', not 'Doomsday'
PHOTO_TARGET = 4

PHOTO_PROMPT = """An online store wants more photos for this product. The FIRST photo is the store's
current photo of the product. Judge each CANDIDATE photo after it.

PRODUCT: {title}

A candidate is usable only if ALL of these hold:
- it shows this exact product and design as in the first photo (another angle, the back, a detail,
  or it being worn or used); not a different design, colour set or a different product
- nothing on it points to the seller: no shop name, logo, watermark, URL, QR code, contact details,
  or seller brand on packaging, tags or labels
- no added text, badges, arrows, prices, size charts, measurement drawings or collages
- it is a clear, real photo (not blurry, not a tiny thumbnail)

Reply with JSON only:
{{"photos": [{{"n": 1, "usable": true, "why": "at most 8 words"}}]}}"""


def check_photos(api_key, cfg, title, current, candidates):
    """The candidates that are safe to add, best first."""
    loaded = ai.load_photos([current] + candidates, max_side=700)
    if not loaded or loaded[0]["url"] != current:
        return []
    usable_size = {ph["url"] for ph in loaded[1:] if min(ph.get("size") or (0, 0)) >= 500}
    content = [{"type": "text", "text": PHOTO_PROMPT.format(title=title)}]
    for i, ph in enumerate(loaded):
        content.append({"type": "text", "text": "Current photo" if i == 0 else f"Candidate {i}"})
        content.append({"type": "image", "source": {"type": "base64", "media_type": ph["media"], "data": ph["data"]}})
    try:
        raw = ai._ask_json(api_key, cfg["ai"]["copy_model"], content, max_tokens=1500, think=False)
    except Exception as e:
        print(f"  photo check failed: {e}")
        return []
    ok = {int(x.get("n", 0)) for x in raw.get("photos") or [] if isinstance(x, dict) and x.get("usable") is True}
    return [ph["url"] for i, ph in enumerate(loaded) if i in ok and ph["url"] in usable_size]


def plan_one(ae, cfg, api_key, woo, p, paths, huntrix_id):
    name = html.unescape(p["name"])
    cat_paths = [paths.get(c["id"], html.unescape(c.get("name", ""))) for c in p.get("categories") or []]
    out = {"id": p["id"], "name": name, "changes": []}

    # tags
    tags = [html.unescape(t["name"]) for t in p.get("tags") or []]
    new = restrict_tags(cfg, tags, cat_paths, name)
    new = [t for t in new if not (tag_key(t) == tag_key("Doctor Doom") and not DOOM.search(name))]
    new = ["Huntrix" if tag_key(t) == "huntrix" else t for t in new]
    new = list(dict.fromkeys(new))
    if new != tags:
        out["tags"] = new
        out["changes"].append(f"tags {sorted(set(tags) - set(new))} -> {sorted(set(new) - set(tags))}")

    # product details
    attrs = p.get("attributes") or []
    options = [a["name"] for a in attrs if a.get("variation")]
    specs = [a for a in attrs if not a.get("variation")]
    kept = variants.clean_specs(specs, options)
    if len(kept) != len(specs):
        gone = [a["name"] for a in specs if a not in kept]
        out["attributes"] = [a for a in attrs if a.get("variation") or a in kept]
        out["changes"].append(f"details removed: {gone}")

    # photos
    images = p.get("images") or []
    if 0 < len(images) < 3:
        store = cfg["store"]
        pid = meta(p, "_ae_product_id")
        ap = parse_product(ae.product_get(pid, store["ship_to_country"], store["currency"], store["language"]))
        finder = Photos(images)
        fresh = []
        for u in list(dict.fromkeys(ap["images"] + (ap.get("detail_images") or [])))[:12]:
            media_id, ok = finder.find(u)
            if ok and media_id is None:
                fresh.append(u)
        current = images[0]["src"]
        picked = check_photos(api_key, cfg, name, current, fresh[:9])[: PHOTO_TARGET - len(images)]
        if picked:
            out["add_photos"] = picked
            out["changes"].append(f"photos {len(images)} -> {len(images) + len(picked)}")
    return out


def apply_one(woo, p, plan, huntrix_id):
    body = {}
    if "tags" in plan:
        body["tags"] = [{"id": i} for i in woo.tag_ids(plan["tags"])]
    if "attributes" in plan:
        body["attributes"] = [{k: a[k] for k in ("id", "name", "options", "variation", "visible", "position") if k in a}
                              for a in plan["attributes"]]
    if plan.get("add_photos"):
        slug = p.get("slug") or "product"
        start = len(p.get("images") or []) + 1

        def src(u, i):
            named = seo_image_url(u, slug, i)
            return named if named != u and image_ok(named) else u
        body["images"] = [{"id": img["id"]} for img in p.get("images") or []] + [
            {"src": src(u, start + i), "name": f"{slug}-{start + i}", "alt": plan["name"][:120]}
            for i, u in enumerate(plan["add_photos"])]
    if body:
        woo._req("PUT", f"products/{p['id']}", json_body=body, timeout=300, retry=False)


def main():
    from .aliexpress import AliExpress
    from .auth import ensure_token
    from .merchant import category_paths
    from .woo import Woo
    cfg = load_config()
    action = env("TIDY_ACTION", required=False, default="plan") or "plan"
    ae = AliExpress(env("AE_APP_KEY"), env("AE_APP_SECRET"), ensure_token())
    woo = Woo(env("WC_URL"), env("WC_KEY"), env("WC_SECRET"))
    api_key = env("ANTHROPIC_API_KEY")
    paths = category_paths(woo.categories())
    products = store_products(woo, env("TIDY_PRODUCTS"))
    huntrix_id = (woo.tag_ids(["Huntrix"]) or [None])[0]
    print(f"{len(products)} products to check")
    counts = {"tags": 0, "details": 0, "photos": 0, "photos_added": 0}
    for p in products:
        try:
            plan = plan_one(ae, cfg, api_key, woo, p, paths, huntrix_id)
        except Exception as e:
            print(f"{p['id']}: error {e}")
            continue
        if not plan["changes"]:
            continue
        print(f"{p['id']} {plan['name'][:60]}: " + "; ".join(plan["changes"]))
        counts["tags"] += "tags" in plan
        counts["details"] += "attributes" in plan
        counts["photos"] += bool(plan.get("add_photos"))
        counts["photos_added"] += len(plan.get("add_photos") or [])
        if action == "apply":
            try:
                apply_one(woo, p, plan, huntrix_id)
            except Exception as e:
                print(f"  could not apply: {e}")
    print(f"[tidy] {action}: tags changed on {counts['tags']}, details cleaned on {counts['details']}, "
          f"{counts['photos_added']} photos added to {counts['photos']} products. AI cost about ${ai.cost_usd():.2f}")


if __name__ == "__main__":
    main()
