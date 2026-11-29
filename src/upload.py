"""Upload the rows you ticked in the Review sheet to WooCommerce."""
import json

from .aliexpress import AliExpress, parse_product, select_skus
from .auth import ensure_token
from .pricing import price_for, scaled
from .sheet import Sheet
from .util import env, load_config, to_float
from .woo import Woo

READY = {"NEW", "RETRY", ""}


def build_product(cfg, data, skus, user_price, category_ids):
    rules = cfg["pricing"]
    pid = data["product_id"]
    cheapest = min(skus, key=lambda s: s["price"])
    suggested, _ = price_for(cheapest["price"], data["shipping"], rules)
    ratio = (user_price / suggested) if user_price else 1.0

    def prices(cost):
        price, compare = price_for(cost, data["shipping"], rules)
        price = scaled(price, ratio, rules)
        if compare and compare > price:
            return {"regular_price": f"{compare:.2f}", "sale_price": f"{price:.2f}"}
        return {"regular_price": f"{price:.2f}"}

    images = list(dict.fromkeys(data["gallery"] + data["variant_images"]))[: cfg["images"]["max_total"]]
    payload = {
        "name": data["title"],
        "sku": f"AE-{pid}",
        "status": cfg["upload"]["status"],
        "description": data["description_html"],
        "images": [{"src": u, "alt": data["title"]} for u in images],
        "meta_data": [
            {"key": "_ae_product_id", "value": pid},
            {"key": "_ae_source_url", "value": f"https://www.aliexpress.com/item/{pid}.html"},
            {"key": "_ae_shipping_method", "value": data.get("ship_method", "")},
        ],
    }
    if data.get("category") in category_ids:
        payload["categories"] = [{"id": category_ids[data["category"]]}]

    attrs = {}
    for s in skus:
        for p in s["props"]:
            attrs.setdefault(p["name"], [])
            if p["value"] not in attrs[p["name"]]:
                attrs[p["name"]].append(p["value"])
    attrs = {k: v for k, v in attrs.items() if v}

    if len(skus) == 1 or not attrs:
        payload.update(type="simple", **prices(cheapest["price"]))
        payload["meta_data"].append({"key": "_ae_sku_id", "value": cheapest["sku_id"]})
        return payload, [], images

    payload["type"] = "variable"
    payload["attributes"] = [{"name": n, "options": v, "variation": True, "visible": True} for n, v in attrs.items()]
    variations = []
    for i, s in enumerate(skus, start=1):
        v = {
            "sku": f"AE-{pid}-{i}",
            "attributes": [{"name": p["name"], "option": p["value"]} for p in s["props"]],
            "stock_status": "instock",
            "meta_data": [{"key": "_ae_sku_id", "value": s["sku_id"]}, {"key": "_ae_sku_attr", "value": s["sku_attr"]}],
            **prices(s["price"]),
        }
        img = next((p["image"] for p in s["props"] if p["image"] in data["variant_images"]), None)
        if img:
            v["_image_url"] = img
        variations.append(v)
    return payload, variations, images


def upload_row(cfg, ae, woo, category_ids, row):
    data = json.loads(row["Data"])
    store = cfg["store"]
    p = parse_product(ae.product_get(data["product_id"], store["ship_to_country"], store["currency"], store["language"]))
    skus = select_skus(p["skus"], cfg)
    if not skus:
        return {"Status": "SKIPPED: out of stock on AliExpress"}
    cheapest = min(s["price"] for s in skus)
    limit = data["cost_snapshot"] * (1 + cfg["pricing"]["cost_increase_tolerance"])
    if cheapest > limit:
        return {"Status": f"CHECK: AliExpress price rose from {data['cost_snapshot']:.2f} to {cheapest:.2f}. "
                          f"Adjust Price if needed, then set Status to RETRY."}

    payload, variations, images = build_product(cfg, data, skus, to_float(row["Price"]), category_ids)
    existing = woo.find_by_sku(payload["sku"])
    if existing:
        return {"Status": "ALREADY IN STORE", "Store link": woo.admin_link(existing["id"])}

    product = woo.create_product(payload)
    if variations:
        uploaded = product.get("images", [])
        image_ids = {url: img["id"] for url, img in zip(images, uploaded)} if len(uploaded) == len(images) else {}
        for v in variations:
            url = v.pop("_image_url", None)
            if url in image_ids:
                v["image"] = {"id": image_ids[url]}
        try:
            woo.create_variations(product["id"], variations)
        except Exception:
            woo.delete_product(product["id"])  # don't leave a half-made product behind
            raise
    status = "UPLOADED (draft)" if cfg["upload"]["status"] == "draft" else "UPLOADED (live)"
    return {"Status": status, "Store link": f'=HYPERLINK("{woo.admin_link(product["id"])}","Edit")'}


def main():
    cfg = load_config()
    sheet = Sheet(env("GOOGLE_SERVICE_ACCOUNT_JSON"), env("SHEET_ID"))
    todo = [(n, r) for n, r in sheet.rows()
            if r["Approve"].upper() == "TRUE" and r["Status"].strip().upper() in READY and r["Data"]]
    if not todo:
        print("Nothing approved to upload.")
        return

    ae = AliExpress(env("AE_APP_KEY"), env("AE_APP_SECRET"), ensure_token())
    woo = Woo(env("WC_URL"), env("WC_KEY"), env("WC_SECRET"))
    category_ids = {c["name"]: c["id"] for c in woo.categories()}
    done = failed = 0
    for n, row in todo:
        sheet.set(n, {"Status": "UPLOADING"})
        try:
            result = upload_row(cfg, ae, woo, category_ids, row)
            done += result["Status"].startswith("UPLOADED")
        except Exception as e:
            failed += 1
            result = {"Status": f"ERROR: {str(e)[:250]}. Set Status to RETRY to try again."}
        sheet.set(n, result)
        print(f"Row {n}: {result['Status']}")
    sheet.log("upload", f"{len(todo)} approved rows: {done} uploaded, {failed} errors")


if __name__ == "__main__":
    main()
