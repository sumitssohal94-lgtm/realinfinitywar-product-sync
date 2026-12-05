"""AliExpress Open Platform client (Drop Shipping APIs) and response parsers."""
import hashlib
import hmac
import json
import re
import time

import requests

from .util import as_list, find_key, first, rating_out_of_5, to_float

GATEWAY = "https://api-sg.aliexpress.com"
ID_KEYS = ("itemId", "item_id", "product_id", "productId")


class AliExpressError(RuntimeError):
    pass


class AliExpress:
    def __init__(self, app_key, app_secret, access_token=None):
        self.app_key = str(app_key)
        self.app_secret = app_secret
        self.access_token = access_token

    def _sign(self, params, api_path=None):
        text = "".join(f"{k}{params[k]}" for k in sorted(params))
        if api_path:
            text = api_path + text
        return hmac.new(self.app_secret.encode(), text.encode(), hashlib.sha256).hexdigest().upper()

    def _params(self, api_params):
        params = {"app_key": self.app_key, "timestamp": str(int(time.time() * 1000)), "sign_method": "sha256"}
        for k, v in api_params.items():
            if v is None:
                continue
            if isinstance(v, (dict, list)):
                v = json.dumps(v, separators=(",", ":"))
            params[k] = str(v)
        return params

    def _post(self, url, params):
        for attempt in range(4):
            try:
                r = requests.post(url, data=params, timeout=60)
            except requests.RequestException as e:
                if attempt == 3:
                    raise AliExpressError(f"network error: {e}")
                time.sleep(2 ** attempt)
                continue
            if r.status_code >= 500 and attempt < 3:
                time.sleep(2 ** attempt)
                continue
            try:
                data = r.json()
            except ValueError:
                raise AliExpressError(f"HTTP {r.status_code}: {r.text[:300]}")
            err = data.get("error_response")
            code = str(data.get("code", "0"))
            if err or (code not in ("0", "") and data.get("message")):
                info = err or data
                msg = f"{info.get('code')}: {info.get('msg') or info.get('message')}"
                if "ApiCallLimit" in msg and attempt < 3:
                    time.sleep(5 * (attempt + 1))
                    continue
                raise AliExpressError(msg)
            return data
        raise AliExpressError("gave up after retries")

    def call(self, method, **api_params):
        params = self._params(api_params)
        params["method"] = method
        if self.access_token:
            params["session"] = self.access_token
        params["sign"] = self._sign(params)
        return self._post(f"{GATEWAY}/sync", params)

    def system_call(self, api_path, **api_params):
        params = self._params(api_params)
        params["sign"] = self._sign(params, api_path)
        return self._post(f"{GATEWAY}/rest{api_path}", params)

    # --- Drop Shipping APIs -------------------------------------------
    def text_search(self, keyword, country, currency, page=1, page_size=20, sort_by=None, category_id=None):
        return self.call(
            "aliexpress.ds.text.search",
            keyWord=keyword, local="en_US", countryCode=country, currency=currency,
            pageIndex=page, pageSize=page_size, sortBy=sort_by, categoryId=category_id,
        )

    def product_get(self, product_id, country, currency, language="en"):
        return self.call(
            "aliexpress.ds.product.get",
            product_id=product_id, ship_to_country=country,
            target_currency=currency, target_language=language,
        )

    def freight(self, product_id, sku_id, country, currency):
        return self.call(
            "aliexpress.ds.freight.query",
            queryDeliveryReq={
                "quantity": 1, "shipToCountry": country, "productId": str(product_id),
                "selectedSkuId": str(sku_id), "language": "en_US", "currency": currency, "locale": "en_US",
            },
        )


# --- Parsers: defensive, because AliExpress wraps fields inconsistently ---

def _lists_with_ids(obj, out):
    if isinstance(obj, list):
        if obj and all(isinstance(i, dict) for i in obj) and any(k in obj[0] for k in ID_KEYS):
            out.append(obj)
        for i in obj:
            _lists_with_ids(i, out)
    elif isinstance(obj, dict):
        for v in obj.values():
            _lists_with_ids(v, out)


def parse_search(raw):
    lists = []
    _lists_with_ids(raw, lists)
    items = max(lists, key=len) if lists else []
    results = []
    for it in items:
        pid = next((str(it[k]) for k in ID_KEYS if it.get(k)), None)
        if not pid:
            continue
        orders = to_float(first(it, "orders", "lastest_volume", "volume", "sales"))
        results.append({
            "product_id": pid,
            "title": first(it, "title", "subject", "product_title") or "",
            "price": to_float(first(it, "targetSalePrice", "salePrice", "target_sale_price", "sale_price", "price")),
            "orders": int(orders) if orders is not None else None,
            "rating": rating_out_of_5(first(it, "evaluateRate", "evaluate_rate", "score", "rating")),
        })
    return results


DETAIL_IMG = re.compile(r"(?:https?:)?//[^\"'\s<>]+?\.(?:jpg|jpeg|png|webp)", re.I)


def parse_product(raw):
    base = find_key(raw, "ae_item_base_info_dto") or {}
    media = find_key(raw, "ae_multimedia_info_dto") or {}
    store = find_key(raw, "ae_store_info") or {}
    sku_block = find_key(raw, "ae_item_sku_info_dtos")
    skus_raw = as_list(find_key(sku_block, "ae_item_sku_info_d_t_o") if isinstance(sku_block, dict) else sku_block)

    skus = []
    for s in skus_raw:
        if not isinstance(s, dict):
            continue
        pb = s.get("ae_sku_property_dtos") or {}
        props_raw = as_list(pb.get("ae_sku_property_d_t_o") if isinstance(pb, dict) else pb)
        props = [{
            "name": (p.get("sku_property_name") or "Option").strip(),
            "value": (p.get("property_value_definition_name") or p.get("sku_property_value") or "").strip(),
            "std": (p.get("sku_property_value") or "").strip(),       # AliExpress's own name for the value
            "image": p.get("sku_image") or "",
        } for p in props_raw if isinstance(p, dict)]
        skus.append({
            "sku_id": str(s.get("sku_id") or ""),
            "sku_attr": s.get("id") or s.get("sku_attr") or "",
            "price": to_float(s.get("offer_sale_price")) or to_float(s.get("sku_price")),
            "stock": int(to_float(s.get("sku_available_stock"), 0) or 0),
            "props": props,
        })

    props_block = find_key(raw, "ae_item_properties")
    props_raw = as_list(find_key(props_block, "ae_item_property") if isinstance(props_block, dict) else props_block)
    specs = []
    for prop in props_raw:
        if isinstance(prop, dict):
            name, value = str(prop.get("attr_name") or "").strip(), str(prop.get("attr_value") or "").strip()
            if name and value:
                specs.append((name, value))

    images = [u.strip() for u in str(media.get("image_urls") or "").split(";") if u.strip()]
    # The seller's description: its pictures often include the size chart.
    detail_images = []
    for chunk in (str(base.get("detail") or ""), str(base.get("mobile_detail") or "")):
        for url in DETAIL_IMG.findall(chunk):
            url = url.replace("\\/", "/")
            url = "https:" + url if url.startswith("//") else url
            if url not in detail_images:
                detail_images.append(url)
    package = find_key(raw, "package_info_dto") or {}
    orders = to_float(first(base, "sales_count", "order_count"))
    return {
        "product_id": str(base.get("product_id") or ""),
        "title": base.get("subject") or "",
        "status": base.get("product_status_type") or "",
        "rating": rating_out_of_5(base.get("avg_evaluation_rating")),
        "reviews": int(to_float(base.get("evaluation_count"), 0) or 0),
        "orders": int(orders) if orders is not None else None,
        "images": images,
        "specs": specs[:30],
        "skus": skus,
        "detail_images": detail_images[:20],
        "weight_kg": to_float(package.get("gross_weight")),
        "store_id": str(store.get("store_id") or ""),
        "store_name": store.get("store_name") or "",
    }


def parse_freight(raw):
    options = find_key(raw, "delivery_option_d_t_o") or find_key(raw, "delivery_options") or []
    out = []
    for o in as_list(options):
        if not isinstance(o, dict):
            continue
        if str(o.get("free_shipping")).lower() == "true":
            fee = 0.0
        else:
            # The formatted string ("US $2.07") is in currency units; prefer it.
            fee = to_float(o.get("shipping_fee_format"))
            if fee is None:
                fee = to_float(o.get("shipping_fee_cent"))
        out.append({
            "method": o.get("code") or o.get("company") or "",
            "fee": fee,
            "days": to_float(o.get("max_delivery_days")),
        })
    return out


def pick_shipping(options, max_days):
    ok = [o for o in options if o["fee"] is not None and (o["days"] is None or o["days"] <= max_days)]
    if not ok:
        return None
    return min(ok, key=lambda o: (o["fee"], o["days"] or 99))


def select_skus(skus, cfg):
    """In-stock variants, one warehouse, hidden attributes removed, duplicates merged."""
    drop = {a.lower() for a in cfg["variants"]["drop_attributes"]}
    prefer = [p.lower() for p in cfg["variants"]["preferred_ship_from"]]
    chosen = [s for s in skus if s["stock"] > 0 and s["price"]]
    for attr in drop:
        values = sorted({p["value"] for s in chosen for p in s["props"] if p["name"].lower() == attr})
        if len(values) > 1:
            keep = next((v for pref in prefer for v in values if pref in v.lower()), values[0])
            chosen = [s for s in chosen if any(p["name"].lower() == attr and p["value"] == keep for p in s["props"])]
    merged = {}
    for s in chosen:
        props = [p for p in s["props"] if p["name"].lower() not in drop]
        key = tuple((p["name"], p["value"]) for p in props)
        if key not in merged or s["price"] < merged[key]["price"]:
            merged[key] = {**s, "props": props}
    return list(merged.values())
