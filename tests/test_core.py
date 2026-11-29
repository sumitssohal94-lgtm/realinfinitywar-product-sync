import hashlib
import hmac

from src.aliexpress import AliExpress, parse_freight, parse_product, parse_search, pick_shipping, select_skus
from src.pricing import price_for, scaled
from src.upload import build_product
from src.util import load_config

CFG = load_config()


def test_pricing_bands_and_ending():
    assert price_for(2.00, 1.00, CFG["pricing"]) == (11.99, None)   # 3*3+2=11 -> 11.99
    assert price_for(8.00, 2.00, CFG["pricing"])[0] == 25.99        # 10*2.5=25 -> 25.99
    assert price_for(1.00, 0, CFG["pricing"])[0] == 9.99            # min price
    p, _ = price_for(30, 5, CFG["pricing"])
    assert p == 70.99 and (p - 35) / p >= 0.40
    assert scaled(25.99, 1.0, CFG["pricing"]) == 25.99
    assert scaled(25.99, 20 / 25.99, CFG["pricing"]) == 20.99


def test_signature_matches_iop_algorithm():
    ae = AliExpress("123", "secret")
    params = {"b": "2", "a": "1", "method": "x"}
    expect = hmac.new(b"secret", b"a1b2methodx", hashlib.sha256).hexdigest().upper()
    assert ae._sign(params) == expect
    expect_sys = hmac.new(b"secret", b"/auth/token/createa1b2methodx", hashlib.sha256).hexdigest().upper()
    assert ae._sign(params, "/auth/token/create") == expect_sys


PRODUCT = {"aliexpress_ds_product_get_response": {"result": {
    "ae_item_base_info_dto": {"product_id": 1005001, "subject": "Hero Tee", "avg_evaluation_rating": "4.8",
                              "sales_count": "1200", "product_status_type": "onSelling"},
    "ae_multimedia_info_dto": {"image_urls": "https://a/1.jpg;https://a/2.jpg"},
    "ae_store_info": {"store_id": 99, "store_name": "Hero Store"},
    "ae_item_sku_info_dtos": {"ae_item_sku_info_d_t_o": [
        {"sku_id": "1", "id": "a", "offer_sale_price": "5.00", "sku_available_stock": 10,
         "ae_sku_property_dtos": {"ae_sku_property_d_t_o": [
             {"sku_property_name": "Size", "sku_property_value": "M"},
             {"sku_property_name": "Ships From", "sku_property_value": "China"}]}},
        {"sku_id": "2", "id": "b", "offer_sale_price": "4.00", "sku_available_stock": 10,
         "ae_sku_property_dtos": {"ae_sku_property_d_t_o": [
             {"sku_property_name": "Size", "sku_property_value": "M"},
             {"sku_property_name": "Ships From", "sku_property_value": "United States"}]}},
        {"sku_id": "3", "id": "c", "offer_sale_price": "6.00", "sku_available_stock": 10,
         "ae_sku_property_dtos": {"ae_sku_property_d_t_o": [
             {"sku_property_name": "Size", "sku_property_value": "L"},
             {"sku_property_name": "Ships From", "sku_property_value": "China"}]}},
        {"sku_id": "4", "id": "d", "offer_sale_price": "6.00", "sku_available_stock": 0,
         "ae_sku_property_dtos": {"ae_sku_property_d_t_o": [
             {"sku_property_name": "Size", "sku_property_value": "XL"},
             {"sku_property_name": "Ships From", "sku_property_value": "China"}]}},
    ]}}}}


def test_parse_product_and_select_skus():
    p = parse_product(PRODUCT)
    assert p["product_id"] == "1005001" and p["rating"] == 4.8 and p["orders"] == 1200
    assert p["images"] == ["https://a/1.jpg", "https://a/2.jpg"] and p["store_id"] == "99"
    skus = select_skus(p["skus"], CFG)
    assert sorted(s["sku_id"] for s in skus) == ["1", "3"]          # China only, in stock
    assert all(pr["name"] != "Ships From" for s in skus for pr in s["props"])


def test_build_variable_product():
    p = parse_product(PRODUCT)
    skus = select_skus(p["skus"], CFG)
    data = {"product_id": "1005001", "shipping": 1.0, "title": "Hero Tee", "description_html": "<ul></ul>",
            "category": "Clothing", "gallery": ["https://a/1.jpg"], "variant_images": [], "ship_method": "x"}
    payload, variations, images = build_product(CFG, data, skus, None, {"Clothing": 7})
    assert payload["type"] == "variable" and payload["categories"] == [{"id": 7}]
    assert payload["attributes"] == [{"name": "Size", "options": ["M", "L"], "variation": True, "visible": True}]
    assert {v["regular_price"] for v in variations} == {"15.99", "17.99"}  # (5+1)*2.5=15 -> 15.99; (6+1)*2.5=17.5 -> 17.99


def test_search_and_freight_parsers():
    raw = {"aliexpress_ds_text_search_response": {"data": {"products": {"selection_search_product": [
        {"itemId": "111", "title": "A", "salePrice": "3.50", "orders": "500", "evaluateRate": "96%"}]}}}}
    item = parse_search(raw)[0]
    assert item["product_id"] == "111" and item["orders"] == 500 and item["rating"] == 4.8
    fr = {"result": {"delivery_options": {"delivery_option_d_t_o": [
        {"code": "A", "free_shipping": "false", "shipping_fee_format": "US $2.07", "max_delivery_days": 20},
        {"code": "B", "free_shipping": "true", "max_delivery_days": 40}]}}}
    assert pick_shipping(parse_freight(fr), 25) == {"method": "A", "fee": 2.07, "days": 20.0}
