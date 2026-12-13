import hashlib
import hmac
import json
import re

from src import ai
from src.aliexpress import AliExpress, parse_freight, parse_product, parse_search, pick_shipping, select_skus
from src.catalog import Catalog, canonical_tags, companions, match_categories, one_per_branch, split_tags
from src.pricing import price_for, scaled
from src.scout import run_settings
from src.sheet import DrySheet, HEADERS
from src.upload import (apply_edits, build_product, row_category_ids, row_tags,
                        seo_image_url, seo_meta, upload_row)
from src.util import load_config

CFG = load_config()

SEO = {
    "focus_keyword": "hero logo tee", "title": "Hero Logo Tee Cotton Crew Neck", "seo_title": "Hero Logo Tee | Cotton Crew Neck",
    "meta_description": "Soft cotton hero logo tee with a bold chest print. Shop now.", "slug": "hero-logo-tee",
    "short_description": "A soft cotton tee.", "description_html": "<p>Hero logo tee.</p>",
    "specs": [{"name": "Material", "value": "Cotton"}, {"name": "Size", "value": "dup of variant name"}],
    "tags": ["MARVEL", "Spiderman"],
}

# A slice of the real store: the same names live in several places, and "&" arrives as "&amp;".
CATS = [
    {"id": 1, "parent": 0, "name": "Men", "count": 968},
    {"id": 2, "parent": 1, "name": "Topwear", "count": 437},
    {"id": 3, "parent": 2, "name": "Tshirts", "count": 247},
    {"id": 4, "parent": 0, "name": "Women", "count": 586},
    {"id": 5, "parent": 4, "name": "Topwear", "count": 164},
    {"id": 6, "parent": 5, "name": "Tshirts", "count": 105},
    {"id": 7, "parent": 0, "name": "Collectibles", "count": 356},
    {"id": 8, "parent": 7, "name": "Keychain", "count": 132},
    {"id": 9, "parent": 0, "name": "Keychain", "count": 1},          # stray duplicate of 8
    {"id": 10, "parent": 7, "name": "Cups &amp; Mugs", "count": 52},
    {"id": 11, "parent": 0, "name": "Fresh Arrivals", "count": 3},
    {"id": 12, "parent": 0, "name": "Uncategorized", "count": 0},
    {"id": 13, "parent": 0, "name": "Tshirts", "count": 3},          # stray duplicate of 3 and 6
]
TAGS = [{"name": n, "count": c} for n, c in [
    ("MARVEL", 920), ("DC", 709), ("Avengers", 642), ("Spiderman", 150), ("Iron Man", 113),
    ("Glow in the Dark", 47), ("X-MEN", 39), ("Antman", 27), ("Agents Of S.H.I.E.L.D.", 15),
    ("Black", 1), ("tyu;6ti99lf", 0), ("rocket raccoon", 0)]]


def test_categories_are_identified_by_full_path():
    cat = Catalog(CATS, TAGS, CFG)
    assert cat.paths["Men > Topwear > Tshirts"] == 3 and cat.paths["Collectibles > Cups & Mugs"] == 10
    assert "Keychain" not in cat.paths and "Tshirts" not in cat.paths       # stray top-level duplicates
    assert "Uncategorized" not in cat.all_paths
    assert "Fresh Arrivals" not in cat.paths and "Fresh Arrivals" in cat.all_paths   # never_use in config.yaml
    assert match_categories(["- men > topwear>tshirts", "Women > Topwear > Tshirts", "Nope", "Tshirts"], cat.paths) == \
        ["Men > Topwear > Tshirts", "Women > Topwear > Tshirts"]            # bare "Tshirts" fits two places: ignored
    assert match_categories(["Keychain"], cat.paths) == ["Collectibles > Keychain"]   # bare name with one home
    assert match_categories(["Collectibles > Cups &amp; Mugs"], cat.paths) == ["Collectibles > Cups & Mugs"]
    assert match_categories(["Collectibles > Cups & Mug"], cat.paths) == ["Collectibles > Cups & Mugs"]     # renamed typo
    assert match_categories(["Kids > Topwear > Tshirts"], cat.paths) == []      # parent must match exactly
    assert one_per_branch(["Collectibles > Keychain", "Collectibles > Cups & Mugs", "Men > Topwear > Tshirts",
                           "Women > Topwear > Tshirts"]) == \
        ["Collectibles > Keychain", "Men > Topwear > Tshirts", "Women > Topwear > Tshirts"]


def test_tags_reuse_the_stores_spelling():
    cat = Catalog(CATS, TAGS, CFG)
    assert canonical_tags(["Marvel Comics", "The Avengers", "Spider-Man", "spider man", "IRON MAN", "X-Men", "Ant-Man",
                           "Agents of SHIELD", "moon knight", "LED Mask", "None", ""], cat.tags) == \
        ["MARVEL", "Avengers", "Spiderman", "Iron Man", "X-MEN", "Antman", "Agents Of S.H.I.E.L.D.", "Moon Knight", "LED Mask"]
    assert canonical_tags(["DC Universe", "MCU"], cat.tags) == ["DC", "MARVEL"]
    assert canonical_tags(["Dr. Strange", "The Flash", "Batman v Superman"],
                          ["Doctor Strange", "Flash", "Batman Vs Superman"]) == ["Doctor Strange", "Flash", "Batman Vs Superman"]
    assert canonical_tags(["a", "b", "c"], [], limit=2) == ["A", "B"]
    assert canonical_tags(["Villain", "Halloween"], [], never=["villain"]) == ["Halloween"]
    assert cat.tags_in_use == ["MARVEL", "DC", "Avengers", "Spiderman", "Iron Man", "Glow in the Dark", "X-MEN",
                               "Antman", "Agents Of S.H.I.E.L.D."]   # no unused, garbled or 'never' tags (Black)
    assert split_tags("MARVEL, Spiderman;Glow in the Dark\nX-MEN") == ["MARVEL", "Spiderman", "Glow in the Dark", "X-MEN"]


def test_universe_and_team_are_learned_from_the_stores_own_products():
    from collections import Counter
    totals = Counter({"MARVEL": 100, "Avengers": 70, "Spiderman": 10, "Deadpool": 12, "Glow in the Dark": 6, "Rare": 8})
    pairs = Counter({("Spiderman", "MARVEL"): 10, ("Spiderman", "Avengers"): 9, ("MARVEL", "Avengers"): 70,
                     ("Avengers", "MARVEL"): 70, ("Deadpool", "MARVEL"): 12, ("Deadpool", "Avengers"): 2,
                     ("MARVEL", "Spiderman"): 10, ("Rare", "MARVEL"): 8})
    learned = companions(totals, pairs)
    assert learned == {"spiderman": ["MARVEL", "Avengers"], "avengers": ["MARVEL"], "deadpool": ["MARVEL"]}
    # MARVEL does not pull in Avengers (narrower), and a tag on 8 products is too little to learn from.
    cat = Catalog(CATS, TAGS, CFG, (totals, pairs))
    vision = ai.normalize_vision({"characters": ["Spider-Man"], "extra_tags": ["Glow in the Dark"], "images": []}, {}, cat, CFG)
    assert vision["tags"] == ["MARVEL", "Avengers", "Spiderman", "Glow in the Dark"]


def test_upload_uses_the_sheets_tags_and_categories():
    CFG = {**globals()["CFG"], "categories": {**globals()["CFG"]["categories"], "always_add": []}}
    cat = Catalog(CATS, TAGS, CFG)
    new = {"v": 2, "categories": ["Men > Topwear > Tshirts"], "seo": {"tags": ["MARVEL"]}}
    assert row_tags(CFG, new, {"Tags": "marvel, spider-man, Moon Knight"}, cat) == ["MARVEL", "Spiderman", "Moon Knight"]
    assert row_tags(CFG, new, {"Tags": ""}, cat) == []                      # you emptied the cell: no tags
    old = {"category": "Keychain", "seo": {"tags": ["spiderman", "marvel", "spider keychain"]}}  # a row from before the Tags column
    assert row_tags(CFG, old, {"Tags": ""}, cat) == ["Spiderman", "MARVEL"]   # never invents new store tags from old rows
    assert row_category_ids(CFG, new, {"Category": "Men > Topwear > Tshirts\nWomen > Topwear > Tshirts"}, cat) == [3, 6]
    assert row_category_ids(CFG, new, {"Category": ""}, cat) == [3]
    assert row_category_ids(CFG, old, {"Category": "Keychain"}, cat) == [8]
    cfg = {**CFG, "categories": {**CFG["categories"], "always_add": ["Fresh Arrivals"]}}
    assert row_category_ids(cfg, new, {"Category": ""}, cat) == [3, 11]


def test_only_tags_that_will_be_applied_wait_for_an_ok():
    class Stop(Exception):
        pass

    class AE:
        def product_get(self, *a, **k):
            raise Stop        # got past the tag check

    cat = Catalog(CATS, TAGS, CFG)
    def gate(theme, new_tags, tags):
        row = {"Status": "NEW", "Tags": tags, "Category": "Collectibles > Keychain", "Title": "x",
               "Data": json.dumps({"v": 3, "product_id": "1", "theme": theme, "new_tags": new_tags})}
        try:
            return upload_row(CFG, AE(), None, cat, row)["Status"]
        except Stop:
            return "through"
    # Minions and Stranger Things products carry only the show's tag, so their character tags need no OK
    assert gate("Minions", ["Despicable Me", "Stuart", "Minions"], "Despicable Me, Stuart, Minion, Minions") == "through"
    assert gate("Stranger Things", ["Eleven", "Dustin", "Stranger Things"], "Eleven, Dustin, Stranger Things") == "through"
    # made-up tags (Funko Pop, Netflix...) don't go on a show-only product either, so they need no OK
    assert gate("Stranger Things", ["Funko Pop", "Netflix"], "Stranger Things, Funko Pop, Netflix, MARVEL") == "through"
    # a new tag that would really go on the product still waits
    assert gate("", ["Squirrel Girl"], "MARVEL, Squirrel Girl").startswith("NEW (new tags: Squirrel Girl)")


def test_tag_ids_reuse_existing_tags_and_create_only_new_ones():
    from src.woo import Woo
    woo, created = Woo("https://x", "k", "s"), []

    def fake(method, path, params=None, json_body=None, **kwargs):
        if method == "GET":
            return [{"id": 1, "name": "MARVEL", "count": 9}, {"id": 2, "name": "Spiderman", "count": 5}]
        created.append(json_body["name"])
        return {"id": 50 + len(created)}

    woo._req = fake
    assert woo.tag_ids(["Marvel", "Spider-Man", "Moon Knight", "moon knight"]) == [1, 2, 51]
    assert created == ["Moon Knight"]


def test_pricing_bands_and_ending():
    r = CFG["pricing"]
    assert price_for(2.00, 1.00, r) == (11.99, None)
    assert price_for(4.01, 0, r)[0] == 12.99
    assert price_for(15.01, 0, r)[0] == 32.99                        # 25.52+7.10
    assert price_for(13.14, 0, r)[0] == 29.99 and price_for(150, 0, r)[0] == 235.99
    prices = [price_for(c / 4, 0, r)[0] for c in range(1, 800)]
    assert prices == sorted(prices)                                  # never cheaper when cost rises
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
    "ae_multimedia_info_dto": {"image_urls": "https://ae01.alicdn.com/kf/Sabc1.jpg;https://ae01.alicdn.com/kf/Sabc2.jpg"},
    "ae_store_info": {"store_id": 99, "store_name": "Hero Store"},
    "ae_item_properties": {"ae_item_property": [{"attr_name": "Material", "attr_value": "Cotton"},
                                                {"attr_name": "Brand Name", "attr_value": "NoEnName_Null"}]},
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
    assert len(p["images"]) == 2 and p["store_id"] == "99"
    assert p["specs"] == [("Material", "Cotton"), ("Brand Name", "NoEnName_Null")]
    skus = select_skus(p["skus"], CFG)
    assert sorted(s["sku_id"] for s in skus) == ["1", "3"]          # China only, in stock
    assert all(pr["name"] != "Ships From" for s in skus for pr in s["props"])


def _data():
    return {"product_id": "1005001", "shipping": 1.0, "ship_method": "x",
            "gallery": ["https://ae01.alicdn.com/kf/Sabc1.jpg"], "variant_images": [],
            "alts": {"https://ae01.alicdn.com/kf/Sabc1.jpg": "Hero logo tee front view"}}


def test_build_variable_product_with_seo():
    skus = select_skus(parse_product(PRODUCT)["skus"], CFG)
    payload, variations, images = build_product(CFG, _data(), skus, SEO, None, [7, 9],
                                                tag_ids=[3, 4], seo_plugin="yoast", rename_images=True)
    assert payload["type"] == "variable" and payload["categories"] == [{"id": 7}, {"id": 9}]
    assert payload["name"] == SEO["title"] and payload["slug"] == "hero-logo-tee"
    assert payload["short_description"] == "A soft cotton tee." and payload["tags"] == [{"id": 3}, {"id": 4}]
    assert payload["images"] == [{"src": "https://ae01.alicdn.com/kf/Sabc1/hero-logo-tee-1.jpg",
                                  "name": "hero-logo-tee-1", "alt": "Hero logo tee front view"}]
    # Size is a variant option, so the duplicate "Size" spec is dropped; Material is added as a visible detail.
    assert payload["attributes"] == [
        {"name": "Size", "options": ["M", "L"], "variation": True, "visible": True},
        {"name": "Material", "options": ["Cotton"], "variation": False, "visible": True}]
    meta = {m["key"]: m["value"] for m in payload["meta_data"]}
    assert meta["_yoast_wpseo_title"] == SEO["seo_title"] and meta["_yoast_wpseo_focuskw"] == "hero logo tee"
    assert meta["_yoast_wpseo_metadesc"] == SEO["meta_description"]
    assert {v["regular_price"] for v in variations} == {"18.99"}  # one price for every size: the dearer one (7*2+4)


def test_build_simple_product_and_sheet_edits():
    skus = select_skus(parse_product(PRODUCT)["skus"], CFG)[:1]
    seo = apply_edits(SEO, {"Title": "My Own Title", "SEO title": "", "Meta description": " Edited. ", "Keyword": ""})
    assert seo["title"] == "My Own Title" and seo["seo_title"] == SEO["seo_title"] and seo["meta_description"] == "Edited."
    payload, variations, _ = build_product(CFG, _data(), skus, seo, 20.99, seo_plugin="rankmath")
    assert payload["type"] == "simple" and variations == [] and payload["name"] == "My Own Title"
    assert "categories" not in payload
    assert payload["regular_price"] == "20.99"                       # your price edit wins
    assert payload["images"][0]["src"] == "https://ae01.alicdn.com/kf/Sabc1.jpg"   # no rename unless verified
    assert {m["key"] for m in seo_meta("rankmath", seo)} >= {"rank_math_title", "rank_math_description", "rank_math_focus_keyword"}
    assert [m["key"] for m in seo_meta("none", seo)] == ["_ae_focus_keyword"]


def test_seo_image_url():
    assert seo_image_url("https://ae-pic-a1.aliexpress-media.com/kf/Sb8b0994ae4.jpg", "bat-hoodie", 2) == \
        "https://ae-pic-a1.aliexpress-media.com/kf/Sb8b0994ae4/bat-hoodie-2.jpg"
    assert seo_image_url("https://example.com/a/b.jpg", "x", 1) == "https://example.com/a/b.jpg"
    assert seo_image_url("https://ae01.alicdn.com/kf/Sabc/already-named.jpg", "x", 1) == "https://ae01.alicdn.com/kf/Sabc/already-named.jpg"


def test_ai_output_is_cleaned_and_limited():
    sent = {1: "u1", 2: "u2", 3: "u3"}
    vision = ai.normalize_vision({
        "fit_score": "8", "fit_reason": "Fits.", "brand_risk": "High",
        "categories": ["Men > Topwear > Tshirts", "Men > Topwear", "women > topwear > tshirts", "Not A Category"],
        "universes": ["Marvel", "DC Comics"], "teams": ["The Avengers"], "characters": ["Spider-Man", "Iron Man"],
        "extra_tags": ["glow in the dark", "Collectible", "none"],
        "product_type": "pullover hoodie", "visible_facts": ["black", "yellow logo"],
        "images": [{"n": 1, "verdict": "clean", "shows": "front view"}, {"n": 2, "verdict": "watermark"},
                   {"n": "3", "verdict": "CLEAN", "shows": "back view"}]}, sent, Catalog(CATS, TAGS, CFG), CFG)
    assert vision["clean_images"] == ["u1", "u3"] and vision["fit_score"] == 8.0
    assert vision["categories"] == ["Men > Topwear > Tshirts", "Women > Topwear > Tshirts"]
    assert vision["tags"] == ["MARVEL", "DC", "Avengers", "Spiderman", "Iron Man", "Glow in the Dark"]
    assert vision["brand_risk"] == "high" and vision["shows"] == {"u1": "front view", "u3": "back view"}

    copy = ai.normalize_copy({
        "focus_keyword": "Bat Logo Hoodie", "title": "Official Bat Logo Hoodie Black Pullover",
        "seo_title": "Bat Logo Hoodie " + "x" * 80, "meta_description": "Officially licensed bat logo hoodie. " + "word " * 60,
        "slug": "Bat Logo Hoodie!!", "short_description": "Cozy.",
        "description_html": '<p class="a">Authentic hoodie</p><script>x()</script><div><h3>Features</h3></div><ul><li>Soft</li></ul>',
        "specs": [{"name": "Material", "value": "Cotton"}, {"name": "", "value": "x"}],
        "alts": {"1": "Bat logo hoodie front view"}}, "Supplier title", ["u1", "u3"], CFG["seo"])
    assert copy["focus_keyword"] == "bat logo hoodie" and copy["slug"] == "bat-logo-hoodie"
    assert copy["title"] == "Bat Logo Hoodie Black Pullover"
    assert len(copy["seo_title"]) <= 60 and len(copy["meta_description"]) <= 155
    assert "licensed" not in copy["meta_description"].lower()
    assert copy["description_html"] == "<p>hoodie</p><h3>Features</h3><ul><li>Soft</li></ul>"
    assert copy["specs"] == [{"name": "Material", "value": "Cotton"}] and "tags" not in copy
    assert copy["alts"] == {"u1": "Bat logo hoodie front view", "u3": "Bat Logo Hoodie Black Pullover"}


def test_run_settings_from_chat(monkeypatch):
    monkeypatch.delenv("RUN_QUERIES", raising=False)
    monkeypatch.delenv("RUN_COUNT", raising=False)
    base = run_settings(CFG)
    assert base["queries"] == CFG["search"]["queries"] and base["rows"] == CFG["search"]["max_new_rows_per_run"]
    monkeypatch.setenv("RUN_QUERIES", "batman hoodie; deadpool mug ;")
    monkeypatch.setenv("RUN_COUNT", "100")
    s = run_settings(CFG)
    assert s["queries"] == ["batman hoodie", "deadpool mug"] and s["rows"] == 100
    assert s["candidates"] == 300 and 1 <= s["pages"] <= 10
    monkeypatch.setenv("RUN_COUNT", "245")
    assert run_settings(CFG)["rows"] == 200                         # the owner's 200-rows-per-search limit
    monkeypatch.setenv("RUN_OVER_LIMIT", "true")                   # he named a bigger number for this run
    assert run_settings(CFG)["rows"] == 245
    monkeypatch.delenv("RUN_OVER_LIMIT")


def test_search_and_freight_parsers():
    raw = {"aliexpress_ds_text_search_response": {"data": {"products": {"selection_search_product": [
        {"itemId": "111", "title": "A", "salePrice": "3.50", "orders": "500", "evaluateRate": "96%"}]}}}}
    item = parse_search(raw)[0]
    assert item["product_id"] == "111" and item["orders"] == 500 and item["rating"] == 4.8
    fr = {"result": {"delivery_options": {"delivery_option_d_t_o": [
        {"code": "A", "free_shipping": "false", "shipping_fee_format": "US $2.07", "max_delivery_days": 20},
        {"code": "B", "free_shipping": "true", "max_delivery_days": 40}]}}}
    assert pick_shipping(parse_freight(fr), 25) == {"method": "A", "fee": 2.07, "days": 20.0}


def test_dry_run_prints_a_row(capsys, tmp_path, monkeypatch):
    monkeypatch.setattr("src.util.DEBUG_DIR", tmp_path)
    row = {h: "" for h in HEADERS}
    row.update({"Title": "'T", "Tags": "MARVEL, Spiderman", "Category": "Men > Topwear > Tshirts\nWomen > Topwear > Tshirts",
                "Data": json.dumps({"seo": SEO, "gallery": ["u1"], "alts": {"u1": "alt one"}})})
    DrySheet().add_rows([row])
    out = capsys.readouterr().out
    assert "hero-logo-tee" in out and "alt one" in out and "MARVEL, Spiderman" in out
    assert "Men > Topwear > Tshirts | Women > Topwear > Tshirts" in out


class _FakeTab:
    def __init__(self, values, sheet_id=1):
        self.values, self.id, self.updates = values, sheet_id, []
        self.row_count = len(values)

    def get_all_values(self):
        return self.values

    def add_rows(self, n):
        self.row_count += n

    def row_values(self, n):
        return list(self.values[n - 1])

    def update(self, values, range_name, value_input_option=None):
        self.updates.append((range_name, values))


class _FakeBook:
    def __init__(self):
        self.requests = []

    def worksheet(self, name):
        import gspread
        raise gspread.WorksheetNotFound(name)

    def batch_update(self, body):
        self.requests += body["requests"]


def _sheet(values):
    from src.sheet import Sheet
    s = Sheet.__new__(Sheet)
    s.review, s.book = _FakeTab(values), _FakeBook()
    return s


def test_sheet_removes_blank_checkbox_rows_and_writes_under_last_product():
    from src.sheet import COL
    width = len(HEADERS)
    blank = ["FALSE"] + [""] * (width - 1)
    product = ["FALSE", "NEW"] + [""] * (width - 2)
    product[COL["Product ID"] - 1] = "1005001"
    s = _sheet([HEADERS] + [blank] * 999 + [product] * 6)      # products stranded at rows 1001-1006
    s._tidy()
    assert s.book.requests == [{"deleteDimension": {"range": {"sheetId": 1, "dimension": "ROWS", "startIndex": 1, "endIndex": 1000}}}]

    s = _sheet([HEADERS] + [product] * 6)                        # after tidying: products at rows 2-7
    s._tidy()
    assert s.book.requests == []
    s.add_rows([{"Title": "x", "Product ID": "'9"}, {"Title": "y", "Product ID": "'8"}])
    assert s.review.updates[0][0] == "A8" and len(s.review.updates[0][1]) == 2
    assert s.review.row_count == 9                               # sheet grew to fit rows 8-9
    assert s.book.requests[0]["setDataValidation"]["range"]["startRowIndex"] == 7

    s = _sheet([HEADERS])                                        # brand-new sheet
    s._tidy()
    s.add_rows([{"Title": "x", "Product ID": "'9"}])
    assert s.review.updates[0][0] == "A2"


def test_sheet_gains_the_tags_column_without_shifting_rows():
    from src.sheet import COL, Sheet
    before = [h for h in HEADERS if h != "Tags"]                 # the sheet as an earlier version made it
    tab, book = _FakeTab([before, ["x"] * len(before)]), _FakeBook()
    book.worksheet = lambda name: tab
    s = Sheet.__new__(Sheet)
    s.book = book
    s._add_new_columns()
    at = COL["Tags"] - 1
    assert book.requests[0] == {"insertDimension": {
        "range": {"sheetId": 1, "dimension": "COLUMNS", "startIndex": at, "endIndex": at + 1}, "inheritFromBefore": True}}
    assert tab.updates == [("A1", [HEADERS])]

    tab.values[0], tab.updates, book.requests = list(HEADERS), [], []   # already up to date: nothing happens
    s._add_new_columns()
    assert book.requests == [] and tab.updates == []


def _found(pid, code, values=None, **extra):
    """A row as evaluate() makes it."""
    design = {"name": "/".join(values), "attribute": "Color", "values": values} if values else None
    return {"Approve": "FALSE", "Reject": "FALSE", "Status": "NEW", "Tags": "MARVEL", "Found": "2026-11-29",
            "Product ID": "'" + pid, "Title": f"T {code}", "Data": json.dumps({"mpn": code, "design": design, "photos": []}),
            **extra}


def test_refresh_rechecks_only_rows_still_waiting(monkeypatch):
    from src import scout

    def data(code, values=None):
        return json.dumps({"mpn": code, "design": {"attribute": "Color", "values": values} if values else None})

    class FakeSheet:
        def __init__(self):
            self.sets, self.logs, self.added, self.lines = [], [], [], []

        def rows(self):
            blank = {h: "" for h in HEADERS}
            return [
                (2, {**blank, "Product ID": "11", "Status": "NEW", "Approve": "FALSE", "Title": "a",
                     "Found": "2026-11-01", "Orders": "500", "Rating": "4.8"}),
                (3, {**blank, "Product ID": "12", "Status": "NEW", "Approve": "TRUE"}),              # you ticked it
                (4, {**blank, "Product ID": "13", "Status": "UPLOADED (draft)", "Approve": "TRUE"}),  # already in store
                (5, {**blank, "Product ID": "14", "Status": "NEW", "Approve": "FALSE"}),
                (6, {**blank, "Product ID": "15", "Status": "NEW", "Approve": "FALSE"}),              # lookup will fail
                (7, {**blank, "Product ID": "16", "Status": "DROPPED: rating too low", "Approve": "FALSE",
                     "Orders": "500", "Rating": "4.8"}),                                              # passes again now
                (8, {**blank, "Product ID": "17", "Status": "NEW", "Approve": "FALSE"}),              # the store has it
                (9, {**blank, "Product ID": "18", "Status": "NEW", "Approve": "FALSE", "Reject": "TRUE"}),   # not ours to touch
                # A listing with four designs: one row from before splits, one row of design B,
                # design C was rejected earlier, design D is already approved.
                (10, {**blank, "Product ID": "20", "Status": "NEW", "Approve": "FALSE", "Found": "2026-11-02"}),
                (11, {**blank, "Product ID": "20", "Status": "NEW", "Approve": "FALSE", "Data": data("B", ["b"])}),
                (12, {**blank, "Product ID": "20", "Status": "NEW", "Approve": "TRUE", "Data": data("D", ["d"])}),
                (13, {**blank, "Product ID": "21", "Status": "NEW", "Approve": "FALSE", "Data": data("X", ["x"])}),
            ]

        def history(self):
            return [{"Event": "REJECTED", "Product ID": "20", "Code": "C"}]

        def set(self, n, fields):
            self.sets.append((n, fields))

        def add_rows(self, rows):
            self.added += rows

        def add_history(self, lines):
            self.lines += lines

        def log(self, job, message):
            self.logs.append(message)

    calls = []

    def fake_evaluate(ae, cfg, cand, catalog, memory, api_key, n, seen, only_design=None, skipped=None):
        calls.append(cand["product_id"])
        pid = cand["product_id"]
        if pid == "14":
            raise scout.Skip("rating too low", "rating 4.1")
        if pid == "15":
            raise scout.Skip("shipping lookup gave no answer", "empty reply", temporary=True)
        if pid == "17":
            raise scout.Skip("already in your store", "same picture as 'Spiderman Mug'", link="https://x/p/1/")
        if pid == "20":
            return [_found("20", c, [c.lower()]) for c in "ABCDE"]
        if pid == "21":                  # its design failed its own check this time
            skipped.append((["x"], scout.Skip("low fit score", "fit 3")))
            return [_found("21", "Y", ["y"])]
        assert cand["orders"] == 500 and cand["rating"] == 4.8
        return [_found(pid, "Z" + pid)]

    monkeypatch.setattr(scout, "evaluate", fake_evaluate)
    sheet = FakeSheet()
    scout.refresh(CFG, sheet, None, None, None, "key")
    assert calls == ["11", "14", "15", "16", "17", "20", "21"]                # each listing checked once
    changed = {n: f for n, f in sheet.sets}
    assert changed[2]["Found"] == "2026-11-01" and "Approve" not in changed[2] and "Reject" not in changed[2]
    assert changed[5] == {"Status": "DROPPED: rating too low (rating 4.1)"} and 6 not in changed
    assert changed[7]["Status"] == "NEW"
    assert changed[8] == {"Status": "DROPPED: already in your store (same picture as 'Spiderman Mug')",
                          "Similar in store": '=HYPERLINK("https://x/p/1/","Already in your store")'}
    assert json.loads(changed[10]["Data"])["mpn"] == "A" and changed[10]["Found"] == "2026-11-02"   # old row: first design
    assert json.loads(changed[11]["Data"])["mpn"] == "B" and 12 not in changed                  # approved row untouched
    assert changed[13] == {"Status": "DROPPED: low fit score (fit 3)"}
    assert [json.loads(r["Data"])["mpn"] for r in sheet.added] == ["E", "Y"]                    # C rejected, D in sheet
    assert [l["Code"] for l in sheet.lines] == ["E", "Y"]
    assert "8 waiting rows re-checked: 4 updated, 2 designs added as new rows, 1 left as they were" in sheet.logs[0]


# --- duplicates: photo fingerprints, the store index, History and Reject -----------------

def _picture(seed, size=400, logo=None):
    """A made-up product photo: coloured shapes on white. logo: a different print on the same item."""
    import random
    from PIL import Image, ImageDraw, ImageFilter
    rnd = random.Random(seed)
    img = Image.new("RGB", (size, size), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    for _ in range(rnd.randint(4, 8)):
        x, y = rnd.randint(int(size * .2), int(size * .6)), rnd.randint(int(size * .2), int(size * .6))
        box = [x, y, x + rnd.randint(size // 12, size // 3), y + rnd.randint(size // 12, size // 3)]
        (draw.ellipse if rnd.random() < .5 else draw.rectangle)(box, fill=tuple(rnd.randint(0, 255) for _ in range(3)))
    if logo is not None:
        draw.ellipse([size * .42, size * .42, size * .58, size * .58], fill=(logo, 255 - logo, 60))
    return img.filter(ImageFilter.GaussianBlur(1))


def _smaller(img, size=300):
    import io
    from PIL import Image
    buf = io.BytesIO()
    img.resize((size, size), Image.LANCZOS).save(buf, "JPEG", quality=60)
    return Image.open(io.BytesIO(buf.getvalue())).convert("RGB")


def _loaded(img, url="find"):
    from src import photos
    return {"url": url, "prints": photos.fingerprints(img), "tiny": photos.tiny(img)}


def test_fingerprints_know_the_same_picture_from_a_different_one():
    from src import photos
    a = _picture(1)
    whole, product = min(photos.distance(x, y) for x in photos.fingerprints(a) for y in photos.fingerprints(_smaller(a)))
    assert whole <= 12 and product <= 6                                   # same picture, smaller and re-saved
    whole, _ = min(photos.distance(x, y) for x in photos.fingerprints(a) for y in photos.fingerprints(_picture(2)))
    assert whole > 60                                                     # a different product
    worst, average = photos.closest_look(photos.tiny(a), photos.tiny(_smaller(a)))
    assert worst <= 16 and average <= 6
    worst, _ = photos.closest_look(photos.tiny(_picture(1, logo=10)), photos.tiny(_smaller(_picture(1, logo=200))))
    assert worst > 16                                                     # same mug, another logo: not the same picture
    tall = _picture(3).resize((300, 400))
    assert len(photos.fingerprints(tall)) == 2 and len(photos.tiny(tall)) == 2   # also judged by its centre square
    assert photos.thumbnail_url("https://x/wp-content/uploads/a.b.jpeg") == "https://x/wp-content/uploads/a.b-300x300.jpeg"


def _store(monkeypatch):
    """Three store products: 1 and 2 have their own main photo and share a size chart; 3 has one photo."""
    from src import dedupe, photos
    pictures = {"p1": _picture(1), "p2": _picture(2), "p3": _picture(3), "chart": _picture(99)}
    monkeypatch.setattr(photos, "store_photo", lambda src: _smaller(pictures[src]) if src in pictures else None)
    products = [
        {"id": 1, "name": "Spiderman Mug", "permalink": "https://x/p/1/", "images": [{"src": "p1"}, {"src": "chart"}],
         "categories": [{"id": 10}], "tags": [{"id": 5}]},
        {"id": 2, "name": "Batman Mug", "permalink": "https://x/p/2/", "images": [{"src": "p2"}, {"src": "chart"}],
         "categories": [{"id": 10}], "tags": [{"id": 6}]},
        {"id": 3, "name": "Spiderman Cup &amp; Lid", "permalink": "https://x/p/3/", "images": [{"src": "p3"}, {"src": "gone"}],
         "categories": [{"id": 10}], "tags": [{"id": 5}]},
        {"id": 4, "name": "No photos", "permalink": "https://x/p/4/", "images": [], "categories": [], "tags": []},
    ]
    return dedupe, pictures, products


def test_store_photos_are_fingerprinted_once_and_shared_pictures_are_left_out(monkeypatch):
    dedupe, pictures, products = _store(monkeypatch)
    rows, done = dedupe.update_store_index(products, {})
    assert done == 3 and [r[0] for r in rows] == ["1", "2", "3"] and rows[2][1] == "Spiderman Cup & Lid"
    assert rows[0][4].count("|") == 1 and rows[2][4].endswith("|")       # one group per photo; the unreadable one is empty
    saved = {r[0]: {"key": r[3], "prints": r[4]} for r in rows}
    assert dedupe.update_store_index(products, saved)[1] == 0            # nothing changed: nothing to do
    products[0]["images"][0]["src"] = "p3"                               # a product got a new main photo
    assert dedupe.update_store_index(products, saved)[1] == 1
    index, left_out = dedupe.index_from_rows(rows)
    assert left_out == 2                                                 # the size chart products 1 and 2 both show
    assert sorted({(ref["id"], ref["photo"]) for _, _, ref in index.entries}) == [("1", 0), ("2", 0), ("3", 0)]


class _MemorySheet:
    """Just enough of the sheet for the memory: Review rows, History, the store index."""

    def __init__(self, rows=(), history=()):
        self._rows, self._history, self.index, self.logs = list(rows), list(history), {}, []

    def rows(self):
        return [(n, r) for n, r in enumerate(self._rows, start=2)]

    def history(self):
        return list(self._history)

    def add_history(self, events):
        self._history += events

    def take_rejected(self):
        gone = [r for r in self._rows if r["Reject"] == "TRUE"]
        self._rows = [r for r in self._rows if r["Reject"] != "TRUE"]
        return gone

    def store_index(self):
        return self.index

    def save_store_index(self, rows):
        self.index = {r[0]: {"key": r[3], "prints": r[4]} for r in rows}

    def log(self, job, message):
        self.logs.append(message)


def _row(pid, status="NEW", reject="FALSE", picture=None, title="T"):
    """A Review row. picture: the seed of its (made-up) main photo, kept at the address 'find-<seed>'."""
    from src import photos
    row = {h: "" for h in HEADERS}
    shown = [[f"find-{picture}", " ".join(photos.fingerprints(_picture(picture)))]] if picture is not None else []
    row.update({"Product ID": pid, "Status": status, "Reject": reject, "Approve": "FALSE", "Title": title,
                "Data": json.dumps({"photos": shown, "gallery": []})})
    return row


def _finds_online(monkeypatch, gone=()):
    """AliExpress photo addresses 'find-<seed>' answer with that made-up picture, unless gone."""
    from src import photos
    monkeypatch.setattr(photos, "download", lambda url, timeout=20: None if url in gone or not url.startswith("find-")
                        else _picture(int(url.split("-")[1])))


def test_a_find_already_in_the_store_or_seen_before_is_recognised(monkeypatch):
    dedupe, pictures, products = _store(monkeypatch)
    _finds_online(monkeypatch, gone={"find-61"})
    sheet = _MemorySheet(rows=[_row("900", picture=50, title="'Seen before"),
                               _row("901", status="DROPPED: rating too low", picture=60),
                               _row("903", picture=61, title="Photo since removed")])
    memory = dedupe.Memory("https://x", products, None)
    memory.load_history(sheet, log=lambda m: None)
    memory.load_store(sheet, log=lambda m: None)
    assert sheet.index and memory.known_ids == {"900", "901", "903"}
    assert [(h["Event"], h["Photos"]) for h in sheet.history()] == [                 # Review rows are now remembered
        ("SUGGESTED", "find-50"), ("SUGGESTED", "find-60"), ("SUGGESTED", "find-61")]

    verdict, match = memory.check([_loaded(_picture(7)), _loaded(pictures["p2"])])
    assert verdict == "store" and match["name"] == "Batman Mug" and match["link"] == "https://x/p/2/"
    assert memory.check([_loaded(pictures["chart"])]) == (None, None)    # a picture two products share settles nothing
    assert memory.check([_loaded(_picture(2, logo=120))]) == (None, None)   # the same mug with another logo is a new design
    verdict, match = memory.check([_loaded(_picture(50))])
    assert verdict == "seen" and match == {"id": "900", "name": "Seen before", "url": "find-50"}
    assert memory.check([_loaded(_picture(50))], own_id="900") == (None, None)       # a row doesn't match itself
    assert memory.check([_loaded(_picture(60))]) == (None, None)        # dropped by the rules: may come back
    assert memory.check([_loaded(_picture(61))])[0] == "seen"           # old photo gone, but the match is exact
    assert memory.check([_loaded(_picture(61, logo=120))]) == (None, None)           # gone and only roughly alike: not enough
    assert memory.check([_loaded(_picture(8))]) == (None, None)
    memory.remember("902", "New one", [_loaded(_picture(8), "find-8")])
    assert memory.check([_loaded(_picture(8))])[0] == "seen" and "902" in memory.known_ids

    refreshing = dedupe.Memory("https://x", products, None)              # a refresh: waiting rows start out forgotten
    refreshing.load_history(sheet, log=lambda m: None, recheck=lambda r: r["Status"] == "NEW")
    assert refreshing.check([_loaded(_picture(50))]) == (None, None) and "900" in refreshing.known_ids


def test_rejected_rows_leave_review_and_are_never_suggested_again(monkeypatch):
    from src import dedupe
    _finds_online(monkeypatch)
    sheet = _MemorySheet(rows=[_row("1", reject="TRUE", picture=70, title="'Not for us"), _row("2")])
    added = dedupe.note_review(sheet, log=lambda m: None)
    assert [(e["Event"], e["Product ID"]) for e in added] == [("SUGGESTED", "1"), ("SUGGESTED", "2"), ("REJECTED", "1")]
    assert added[0]["Photos"] == "find-70" and len(added[0]["Photo fingerprints"]) == 80 and added[2]["Title"] == "Not for us"
    assert [r["Product ID"] for _, r in sheet.rows()] == ["2"]
    assert "1 rejected products moved out of Review" in sheet.logs[0]
    assert dedupe.note_review(sheet, log=lambda m: None) == []          # nothing new: nothing written
    memory = dedupe.Memory()
    memory.load_history(sheet, log=lambda m: None)
    assert memory.known_ids == {"1", "2"}                               # the same listing never comes back
    assert memory.check([_loaded(_picture(70))])[0] == "seen"           # nor the same item from another seller


def test_take_rejected_removes_only_clear_rejections():
    from src.sheet import COL, Sheet

    def line(pid, approve, reject, status):
        row = [""] * len(HEADERS)
        row[COL["Approve"] - 1], row[COL["Reject"] - 1], row[COL["Status"] - 1], row[COL["Product ID"] - 1] = approve, reject, status, pid
        return row

    tab = _FakeTab([HEADERS, line("1", "FALSE", "TRUE", "NEW"), line("2", "TRUE", "TRUE", "NEW"),
                    line("3", "FALSE", "FALSE", "NEW"), line("4", "FALSE", "TRUE", "UPLOADED (draft)"),
                    line("5", "", "TRUE", "DROPPED: low fit score")])
    tab.batch_update = lambda cells, value_input_option=None: tab.updates.append(cells)
    s = Sheet.__new__(Sheet)
    s.review, s.book = tab, _FakeBook()
    assert [r["Product ID"] for r in s.take_rejected()] == ["1", "5"]
    assert [d["deleteDimension"]["range"]["startIndex"] for d in s.book.requests] == [5, 1]      # rows 6 and 2, bottom first
    assert "both ticked" in tab.updates[0][0]["values"][0][0] and tab.updates[0][0]["range"] == "E3"


def test_similar_products_in_the_store_are_found_by_character_and_category(monkeypatch):
    dedupe, pictures, products = _store(monkeypatch)
    cats = [{"id": 9, "parent": 0, "name": "Collectibles", "slug": "collectibles", "count": 3},
            {"id": 10, "parent": 9, "name": "Cups &amp; Mugs", "slug": "cups-mugs", "count": 3}]
    tags = [{"id": 5, "name": "Spiderman", "slug": "spiderman", "count": 2}, {"id": 6, "name": "Batman", "slug": "batman", "count": 1}]
    memory = dedupe.Memory("https://x/", products, Catalog(cats, tags, CFG))
    memory.load_store(_MemorySheet(), log=lambda m: None)
    alike, page = memory.alike(["Collectibles > Cups & Mugs"], "Spider-Man")
    assert [p["id"] for p in alike] == [1, 3] and page == "https://x/?post_type=product&product_cat=cups-mugs&product_tag=spiderman"
    assert memory.alike(["Collectibles > Cups & Mugs"], "Moon Knight") == ([], "")
    count, page, pictured = memory.lookalikes(["Collectibles > Cups & Mugs"], "Spiderman", [_loaded(pictures["p3"])], most=1)
    assert count == 2 and [p["id"] for p, _ in pictured] == [3]         # nearest main photo first
    # No character recognised: the store's products whose names share a telling word are still compared.
    count, page, pictured = memory.lookalikes(["Collectibles > Cups & Mugs"], "", [_loaded(_picture(8))], words="Spider web ceramic mug")
    assert count == 0 and sorted(p["id"] for p, _ in pictured) == [1, 3]         # "spider" ~ "Spiderman"; Batman Mug is left out
    assert memory.lookalikes(["Collectibles > Cups & Mugs"], "", [_loaded(_picture(8))], words="Plain travel mug")[2] == []


def test_same_item_reply_is_checked(monkeypatch):
    replies = iter([{"same_as": 2, "sure": True, "why": "Same mug."}, {"same_as": "0", "sure": True},
                    {"same_as": 7, "sure": True}, {"same_as": 1, "sure": "yes"}])
    monkeypatch.setattr(ai, "_ask_json", lambda *a, **k: next(replies))
    find = [{"media": "image/jpeg", "data": "AAAA"}]
    store = [("Mug A", _picture(1, 60)), ("Mug B", _picture(2, 60))]
    assert ai.same_item("k", CFG, "New mug", find, store) == (1, True, "Same mug.")
    assert ai.same_item("k", CFG, "New mug", find, store)[0] is None     # 0 = none of them
    assert ai.same_item("k", CFG, "New mug", find, store)[0] is None     # a number that isn't on the list
    assert ai.same_item("k", CFG, "New mug", find, store) == (0, False, "")   # "sure" must be a plain yes
    assert ai.same_item("k", CFG, "New mug", [], store) == (None, False, "")  # nothing to compare: no AI call


class _FakeAliExpress:
    def product_get(self, pid, country, currency, language):
        return PRODUCT

    def freight(self, pid, sku_id, country, currency):
        return {"result": {"delivery_options": {"delivery_option_d_t_o": [
            {"code": "A", "free_shipping": "false", "shipping_fee_format": "US $2.00", "max_delivery_days": 12}]}}}


def test_evaluate_lists_a_new_find_and_stops_at_duplicates(monkeypatch):
    import pytest
    from src import dedupe, photos, scout
    monkeypatch.delenv("DRY_RUN", raising=False)
    find = {"https://ae01.alicdn.com/kf/Sabc1.jpg": _picture(1), "https://ae01.alicdn.com/kf/Sabc2.jpg": _picture(2)}
    monkeypatch.setattr(ai, "load_photos", lambda urls, max_side=1000: [
        dict(_loaded(find[u], u), media="image/jpeg", data="AAAA") for u in urls if u in find])
    monkeypatch.setattr(ai, "inspect_photos", lambda *a: {
        "fit_score": 8.0, "fit_reason": "Fits.", "brand_risk": "high", "categories": ["Men > Topwear > Tshirts"],
        "tags": ["MARVEL", "Spiderman"], "characters": ["Spiderman"], "product_type": "tee", "visible_facts": [],
        "clean_images": list(find), "shows": {}, "photos_checked": 2})
    monkeypatch.setattr(ai, "write_seo", lambda *a: dict(SEO, alts={u: "alt" for u in find}))
    monkeypatch.setattr(ai, "find_designs", lambda *a, **k: (None, []))
    shown = []
    monkeypatch.setattr(ai, "same_item", lambda key, cfg, title, loaded, store: (shown.append([n for n, _ in store]) or (0, True, "Same tee.")))
    in_store = {"main": _picture(9)}
    monkeypatch.setattr(photos, "store_photo", lambda src: in_store.get(src))
    cats = [dict(c, slug=c["name"].lower()) for c in CATS]
    tags = [dict(t, id=n, slug=t["name"].lower()) for n, t in enumerate(TAGS, start=1)]
    spiderman = next(t["id"] for t in tags if t["name"] == "Spiderman")
    products = [{"id": 1, "name": "Spiderman Tee", "permalink": "https://x/p/1/", "images": [{"src": "main"}],
                 "categories": [{"id": 3}], "tags": [{"id": spiderman}]}]
    catalog = Catalog(cats, tags, CFG)
    cfg = {**CFG, "filters": {**CFG["filters"], "min_clean_images": 2}}

    def memory():
        m = dedupe.Memory("https://x", products, catalog)
        m.load_store(_MemorySheet(), log=lambda text: None)
        return m

    def evaluate(mem, pid="1005001", settings=cfg):
        return scout.evaluate(_FakeAliExpress(), settings, {"product_id": pid, "title": "Hero Tee", "rating": None, "orders": None},
                              catalog, mem, "key", 5, set())[0]

    mem = memory()
    row = evaluate(mem)
    assert row["Price"] == 18.99 and row["Reject"] == "FALSE" and row["Status"] == "NEW"       # (5 + 2) x 2 + 4 -> 18.99
    assert row["Similar in store"] == '=HYPERLINK("https://x/p/1/","Looks like one you have")' and shown == [["Spiderman Tee"]]
    data = json.loads(row["Data"])
    assert [u for u, _ in data["photos"]] == list(find) and all(len(marks) == 80 for _, marks in data["photos"])
    with pytest.raises(scout.Skip, match="shown to you before"):        # the next seller's listing of the same item
        evaluate(mem, pid="777")
    assert evaluate(mem)["Status"] == "NEW"                              # a refresh of the row itself still passes

    monkeypatch.setattr(ai, "same_item", lambda *a: (None, False, ""))   # the AI finds no look-alike: show the count
    assert evaluate(memory())["Similar in store"] == \
        '=HYPERLINK("https://x/?post_type=product&product_cat=tshirts&product_tag=spiderman","1 similar")'
    monkeypatch.setattr(ai, "same_item", lambda *a: (0, True, "Same tee."))
    with pytest.raises(scout.Skip, match="looks like one you already have"):
        evaluate(memory(), settings={**cfg, "duplicates": {"lookalikes": "skip"}})

    in_store["main"] = _smaller(_picture(2))                             # the store already shows one of these photos
    with pytest.raises(scout.Skip, match="already in your store") as stopped:
        evaluate(memory())
    assert "Spiderman Tee" in stopped.value.detail and stopped.value.link == "https://x/p/1/"


def test_upload_refuses_a_product_whose_picture_is_already_in_the_store(monkeypatch):
    from src import dedupe, photos, upload
    find = {"https://ae01.alicdn.com/kf/Sabc1.jpg": _picture(1)}
    monkeypatch.setattr(ai, "load_photos", lambda urls, max_side=1000: [
        dict(_loaded(find[u], u), media="image/jpeg", data="AAAA") for u in urls if u in find])
    in_store = {"main": _smaller(_picture(1))}
    monkeypatch.setattr(photos, "store_photo", lambda src: in_store.get(src))
    monkeypatch.setattr(upload, "image_ok", lambda url: False)
    products = [{"id": 1, "name": "Hero Tee (old listing)", "permalink": "https://x/p/1/", "images": [{"src": "main"}],
                 "categories": [], "tags": []}]

    class FakeWoo:
        created = []

        def find_by_sku(self, sku):
            return None

        def tag_ids(self, names):
            return []

        def seo_plugin(self):
            return "rankmath"

        def create_product(self, payload):
            self.created.append(payload["name"])
            return {"id": 77, "permalink": "https://x/p/77/", "images": []}

        def create_variations(self, product_id, variations):
            pass

        def admin_link(self, product_id):
            return f"https://x/edit/{product_id}"

    def memory():
        m = dedupe.Memory("https://x", products, None)
        m.load_store(_MemorySheet(), log=lambda text: None)
        return m

    catalog = Catalog(CATS, TAGS, CFG)
    data = dict(_data(), v=2, cost_snapshot=5.0, seo=SEO, categories=[])
    row = {h: "" for h in HEADERS}
    row.update({"Price": "17.99", "Data": json.dumps(data)})
    woo = FakeWoo()
    result = upload.upload_row(CFG, _FakeAliExpress(), woo, catalog, row, memory())
    assert result["Status"].startswith("ALREADY IN STORE: same picture as 'Hero Tee (old listing)'") and woo.created == []
    assert result["Similar in store"] == '=HYPERLINK("https://x/p/1/","Already in your store")'

    in_store["main"] = _picture(9)                                       # the store has something else: it uploads
    mem = memory()
    result = upload.upload_row(CFG, _FakeAliExpress(), woo, catalog, row, mem)
    assert result["Status"] == "UPLOADED (live)" and woo.created == [SEO["title"]]
    again = upload.upload_row(CFG, _FakeAliExpress(), woo, catalog, row, mem)       # the same item, approved twice in one run
    assert again["Status"].startswith("ALREADY IN STORE: same picture as") and woo.created == [SEO["title"]]


def test_an_approved_row_is_warned_when_the_store_already_has_it(monkeypatch):
    from src import scout
    dedupe, pictures, products = _store(monkeypatch)
    find = {"dup": pictures["p2"], "new": _picture(8)}
    monkeypatch.setattr(ai, "load_photos", lambda urls, max_side=1000: [_loaded(find[u], u) for u in urls if u in find])
    memory = dedupe.Memory("https://x", products, None)
    memory.load_store(_MemorySheet(), log=lambda m: None)

    def row(pid, approve, gallery, status="NEW"):
        r = _row(pid, status=status)
        r.update({"Approve": approve, "Data": json.dumps({"gallery": gallery})})
        return r

    class Sheet(_MemorySheet):
        def set(self, n, fields):
            self.changed = getattr(self, "changed", []) + [(n, fields)]

    sheet = Sheet(rows=[row("1", "TRUE", ["dup"]), row("2", "TRUE", ["new"]), row("3", "FALSE", ["dup"]),
                        row("4", "TRUE", ["dup"], status="UPLOADED (draft)")])
    scout.warn_about_approved(sheet, memory)
    assert sheet.changed == [(2, {"Similar in store": '=HYPERLINK("https://x/p/2/","Already in your store")'})]


# --- one product per design, own codes, Google fields --------------------------------------

def _design_skus():
    """A keychain listing with three prints under 'Color', two of them in two colourways, and sizes."""
    out, n = [], 0
    for value, image in (("Spider Black", "img-spider"), ("Spider Red", "img-spider-red"), ("Bat", "img-bat"),
                         ("Venom", "img-venom")):
        for size in ("S", "L"):
            n += 1
            out.append({"sku_id": str(n), "sku_attr": f"14:{n}", "price": 3.0 + n / 10, "stock": 10,
                        "props": [{"name": "Color", "value": value, "image": image},
                                  {"name": "Size", "value": size, "image": ""}]})
    return out


def test_designs_are_grouped_and_checked():
    from src.ai import normalize_designs
    options = {"Color": ["Spider Black", "Spider Red", "Bat", "Venom"], "Size": ["S", "L"]}
    attr, groups = normalize_designs({"design_option": "Color", "designs": [
        {"name": "Spider print", "values": ["Spider Black", "Spider Red", "Nope"]},
        {"name": "Bat print", "values": ["Bat", "Spider Black"]}]}, options)
    assert attr == "Color" and groups == [{"name": "Spider print", "values": ["Spider Black", "Spider Red"]},
                                          {"name": "Bat print", "values": ["Bat"]},
                                          {"name": "Venom", "values": ["Venom"]}]         # left-over value: its own design
    assert normalize_designs({"design_option": "Size"}, {"Size": ["S"]}) == (None, [])        # one value: nothing to split
    assert normalize_designs({"design_option": "Material"}, options) == (None, [])            # not an option here
    assert normalize_designs({"design_option": ""}, options) == (None, [])


def test_size_only_listings_never_ask_the_ai(monkeypatch):
    monkeypatch.setattr(ai, "_ask_json", lambda *a, **k: (_ for _ in ()).throw(AssertionError("asked")))
    sizes = [{"props": [{"name": "Size", "value": v, "image": ""}]} for v in ("S", "M", "L")]
    assert ai.find_designs("k", CFG, "Tee", sizes) == (None, [])


def test_a_listing_with_several_prints_becomes_one_row_per_design(monkeypatch):
    from src import dedupe, photos, scout
    monkeypatch.delenv("DRY_RUN", raising=False)
    pictures = {"img-spider": _picture(11), "img-spider-red": _picture(12), "img-bat": _picture(13),
                "img-venom": _picture(14), "https://ae01.alicdn.com/kf/Sabc1.jpg": _picture(15),
                "https://ae01.alicdn.com/kf/Sabc2.jpg": _picture(16)}
    monkeypatch.setattr(ai, "load_photos", lambda urls, max_side=1000: [
        dict(_loaded(pictures[u], u), media="image/jpeg", data="AAAA") for u in urls if u in pictures])
    monkeypatch.setattr(ai, "find_designs", lambda *a, **k: ("Color", [
        {"name": "Spider print", "values": ["Spider Black", "Spider Red"]}, {"name": "Bat print", "values": ["Bat"]},
        {"name": "Venom print", "values": ["Venom"]}]))
    seen_designs = []

    def inspect(api_key, cfg, title, variants, price, catalog, loaded, design=None, theme=None):
        seen_designs.append((design["name"], [p["url"] for p in loaded][:2], variants))
        if design["name"] == "Venom print":
            raise scout.Skip("low fit score", "fit 2")
        own = [p["url"] for p in loaded if p["url"].startswith("img-")]
        return {"fit_score": 8.0, "fit_reason": "Fits.", "brand_risk": "high", "categories": ["Collectibles > Keychain"],
                "tags": ["MARVEL"], "characters": [], "product_type": "keychain", "visible_facts": [],
                "clean_images": own, "shows": {}, "photos_checked": len(loaded)}

    monkeypatch.setattr(ai, "inspect_photos", inspect)
    monkeypatch.setattr(ai, "write_seo", lambda api_key, cfg, title, variants, specs, vision, shown: dict(
        SEO, title=f"Keychain {len(seo_calls)}", alts={u: "alt" for u in shown}) if not seo_calls.append(1) else None)
    seo_calls = []

    class AE(_FakeAliExpress):
        def product_get(self, *a):
            raw = json.loads(json.dumps(PRODUCT))
            raw["aliexpress_ds_product_get_response"]["result"]["ae_item_sku_info_dtos"]["ae_item_sku_info_d_t_o"] = [
                {"sku_id": s["sku_id"], "id": s["sku_attr"], "offer_sale_price": str(s["price"]), "sku_available_stock": 10,
                 "ae_sku_property_dtos": {"ae_sku_property_d_t_o": [
                     {"sku_property_name": p["name"], "property_value_definition_name": p["value"], "sku_image": p["image"]}
                     for p in s["props"]]}} for s in _design_skus()]
            return raw

    mem = dedupe.Memory("https://x", [], Catalog(CATS, TAGS, CFG))
    mem.load_store(_MemorySheet(), log=lambda m: None)
    rows = scout.evaluate(AE(), CFG, {"product_id": "1005009", "title": "Keychains", "rating": None, "orders": None},
                          Catalog(CATS, TAGS, CFG), mem, "key", 5, set())
    assert [r["Design"] for r in rows] == ["Spider print", "Bat print"]               # Venom failed its own check
    assert seen_designs[0][1][:2] == ["img-spider", "img-spider-red"]                 # each design's own photos first
    assert "Bat" not in seen_designs[0][2] and "Spider Black" in seen_designs[0][2]
    spider, bat = (json.loads(r["Data"]) for r in rows)
    assert spider["design"] == {"name": "Spider print", "attribute": "Color", "values": ["Spider Black", "Spider Red"]}
    assert spider["gallery"][0] == "img-spider" and bat["gallery"] == ["img-bat"]
    assert spider["mpn"] != bat["mpn"] and spider["mpn"].startswith("RIW-")
    assert rows[1]["Image"] == '=IMAGE("img-bat")'

    again = scout.evaluate(AE(), CFG, {"product_id": "1005009", "title": "Keychains", "rating": None, "orders": None},
                           Catalog(CATS, TAGS, CFG), dedupe.Memory("https://x", [], None), "key", 5, set(), only_design=["Bat"])
    assert [r["Design"] for r in again] == ["Bat print"]                               # a refresh re-checks just its design


def test_upload_keeps_only_the_designs_options_and_uses_your_codes():
    from src.ids import google_fields, product_code
    from src.upload import design_skus
    skus = _design_skus()
    bat = design_skus(skus, {"attribute": "Color", "values": ["Bat"]})
    assert [[p["name"] for p in s["props"]] for s in bat] == [["Size"], ["Size"]]     # one print: no one-choice 'Color'
    spider = design_skus(skus, {"attribute": "Color", "values": ["Spider Black", "Spider Red"]})
    assert len(spider) == 4 and {p["value"] for s in spider for p in s["props"] if p["name"] == "Color"} == {"Spider Black", "Spider Red"}
    assert design_skus(skus, None) == skus

    code = product_code(CFG, "1005009", ["Bat"])
    assert code == product_code(CFG, "1005009", ["Bat"]) and code != product_code(CFG, "1005009", ["Venom"])
    assert re.fullmatch(r"RIW-[2-9A-HJ-NP-Z]{8}", code) and "1005009" not in code
    google = google_fields(CFG, ["Men > Topwear > Tshirts", "Women > Topwear > Tshirts", "Fresh Arrivals"])
    assert google == {"brand": "Realinfinitywar", "condition": "new", "age_group": "adult", "gender": "unisex"}
    assert google_fields(CFG, ["Kids > Girls > Clothing"])["gender"] == "female"
    assert "gender" not in google_fields(CFG, ["Collectibles > Keychain"])

    data = dict(_data(), design={"name": "Bat print", "attribute": "Color", "values": ["Bat"]}, mpn=code)
    payload, variations, _ = build_product(CFG, data, bat, SEO, None, google=google)
    meta = {m["key"]: m["value"] for m in payload["meta_data"]}
    assert payload["sku"] == code and meta["_riw_mpn"] == code and meta["_riw_brand"] == "Realinfinitywar"
    assert meta["_riw_gender"] == "unisex" and meta["_ae_design"] == "Bat print" and meta["_ae_product_id"] == "1005001"
    assert [v["sku"] for v in variations] == [f"{code}-01", f"{code}-02"]
    assert all({"key": "_riw_mpn", "value": v["sku"]} in v["meta_data"] for v in variations)
    assert not any("1005" in v["sku"] for v in variations)                             # no AliExpress number on show


def test_size_labels_and_order():
    from src.variants import size_label, size_sort_key
    assert size_label("150 80A") == "150 cm (11-12 Y)"
    assert size_label("Kids 130cm") == "130 cm (7-8 Y)"
    assert size_label("11-12T(Szie 160)") == "160 cm (11-12 Y)"
    assert size_label("3T（户外运动）") == "3T"
    assert size_label("170 92A") == "170 cm (adult)"
    assert size_label("M (3-5Years Boy)") == "M (3-5 Y)"
    assert size_label("xxxl") == "XXXL" and size_label("Universal sizing") == "One Size"
    labels = [size_label(v) for v in ["150", "100", "170 92A", "120"]]
    assert sorted(labels, key=size_sort_key) == ["100 cm (3-4 Y)", "120 cm (5-6 Y)", "150 cm (11-12 Y)", "170 cm (adult)"]
    assert sorted(["XL", "S", "XXL", "M"], key=size_sort_key) == ["S", "M", "XL", "XXL"]


def test_apply_plan_renames_merges_and_prices_per_colour():
    from src.variants import apply_plan, group_costs, group_key, option_values
    skus = [
        {"sku_id": "1", "price": 10.0, "props": [{"name": "Color", "value": "wy1", "image": "a.jpg"}, {"name": "Size", "value": "120"}]},
        {"sku_id": "2", "price": 11.0, "props": [{"name": "Color", "value": "wy1", "image": "a.jpg"}, {"name": "Size", "value": "100"}]},
        {"sku_id": "3", "price": 9.0, "props": [{"name": "Color", "value": "1PCS", "image": "b.jpg"}, {"name": "Size", "value": "100"}]},
        {"sku_id": "4", "price": 8.0, "props": [{"name": "Color", "value": "1Pcs", "image": "b.jpg"}, {"name": "Size", "value": "100"}]},
    ]
    plan = {"options": {
        "Color": {"kind": "color", "name": "Color", "labels": {"wy1": "Pink", "1PCS": "Lavender", "1Pcs": "Lavender"},
                  "photo_ok": {"wy1": True, "1PCS": False, "1Pcs": False}},
        "Size": {"kind": "size", "name": "Size", "labels": {"120": "120 cm (5-6 Y)", "100": "100 cm (3-4 Y)"}, "photo_ok": {}}}}
    out = apply_plan(skus, plan)
    assert len(out) == 3                                             # the two 'Lavender' values became one
    assert {s["sku_id"] for s in out} == {"1", "2", "4"}             # the cheaper of the two was kept
    assert option_values(out) == {"Color": ["Pink", "Lavender"], "Size": ["100 cm (3-4 Y)", "120 cm (5-6 Y)"]}
    assert all(not p["image"] for s in out for p in s["props"] if p["value"] == "Lavender")   # bad photo dropped
    costs = group_costs(out)
    assert costs[group_key(out[0]["props"])] in (11.0, 8.0)
    assert costs[(("Color", "Pink"),)] == 11.0                       # both Pink sizes sell at the dearer cost


def test_branded_products_stay_out_of_google():
    from src.upload import OTHER_BRAND
    from src.merchant import build_items
    assert OTHER_BRAND.search("shows another company's brand. Funko box")
    assert OTHER_BRAND.search("Minion figure from a POP MART-style series")
    assert not OTHER_BRAND.search("On-theme Doctor Doom mug with clean photos")
    p = {"id": 1, "status": "publish", "images": [{"src": "x.jpg"}], "meta_data": [{"key": "_riw_google_feed", "value": "no"}]}
    items, skipped = build_items(CFG, [(p, [])], {})
    assert not items and skipped[0][1].startswith("another company's brand")


def test_theme_settings_are_plain_text():
    # A list line with a colon ("Jedi and Sith: Vader") turns into a mapping in YAML and broke a whole search.
    for key, theme in CFG["themes"].items():
        for field in ("characters", "keywords", "also_allowed", "also_search"):
            assert all(isinstance(v, str) for v in theme.get(field) or []), (key, field)


def test_anime_products_get_anime_and_their_show_tag_only():
    # Owner, Dec 11: anime merch is tagged Anime plus its show; characters exist only inside their show (Dec 5 rule).
    from src.catalog import show_tags_only, shows_on
    anime = CFG["themes"]["anime"]
    assert {"gojo", "luffy", "anya forger"} <= set(anime["keywords"])
    tags = show_tags_only(CFG, ["Gojo Satoru", "Jujutsu Kaisen", "JJK", "Halloween", "Anime"], "Anime", known=["Halloween"])
    assert tags == ["Jujutsu Kaisen", "Halloween", "Anime"]
    assert shows_on(anime, "Tanjiro and Luffy keychain") == ["Demon Slayer", "One Piece"]
    assert shows_on(anime, "Plain black hoodie") == []
    # Themes without shows behave as before.
    assert show_tags_only(CFG, ["Eleven", "Stranger Things"], "Stranger Things", known=["Stranger Things"]) == ["Stranger Things"]


def test_review_keeps_an_anime_products_show_tag():
    # Dec 12: the review asked to drop not-yet-approved show tags ("tags -Solo Leveling") on anime rows.
    from src.review import apply_fixes, retag
    cat = Catalog(CATS, TAGS, CFG)
    anime = CFG["themes"]["anime"]
    row = {"Title": "Sung Jinwoo Poster, Shadow Monarch Wall Art", "Design": "", "Keyword": "",
           "Category": "", "Tags": "Solo Leveling, Anime"}
    cells, notes = apply_fixes(CFG, row, {"theme": "Anime"}, {"remove_tags": ["Solo Leveling", "Anime"]}, cat, anime)
    assert "Tags" not in cells and not notes

    class FakeSheet:
        def __init__(self):
            self.updates = {}

        def set_many(self, updates):
            self.updates.update(updates)

    base = {"Data": json.dumps({"theme": "Anime"}), "Reject": "FALSE", "Category": "", "Design": "",
            "Keyword": "", "SEO title": "", "Price": "19.99", "Margin": "60%", "Brand risk": "low"}
    rows = [(2, {**base, "Status": "NEW (new tags: Solo Leveling, Anime)", "Title": "Sung Jinwoo Poster",
                 "Tags": "Anime", "Why": "Approve once you OK the new tags. Good poster. Fixed: tags -Solo Leveling."}),
            (3, {**base, "Status": "NEW (new tags: Spy X Family, Anime)", "Title": "Forger Family Tee",
                 "Tags": "Spy X Family, Anime", "Why": "Good tee."}),
            (4, {**base, "Status": "NEW (new tags: One Piece, Anime)", "Title": "Luffy Keychain",
                 "Tags": "One Piece, Anime", "Why": "Fine."})]
    sheet = FakeSheet()
    per_show = retag(CFG, sheet, rows, cat)
    assert sheet.updates[2] == {"Tags": "Anime, Solo Leveling", "Why": "Approve once you OK the new tags. Good poster."}
    assert sheet.updates[3]["Tags"] == "Spy x Family, Anime"
    assert 4 not in sheet.updates
    assert per_show == {"Solo Leveling": 1, "Spy x Family": 1, "One Piece": 1}


def test_show_words_match_whole_words_only():
    from src.catalog import shows_on
    anime = CFG["themes"]["anime"]
    assert shows_on(anime, "Itachi Figure with Akatsuki Cloak") == ["Naruto"]
    assert shows_on(anime, "Bakugo Katsuki Plush") == ["My Hero Academia"]


def test_retag_drops_a_show_tag_the_product_does_not_name():
    from src.review import retag
    cat = Catalog(CATS, TAGS, CFG)

    class FakeSheet:
        updates = {}

        def set_many(self, u):
            self.updates.update(u)

    row = {"Data": json.dumps({"theme": "Anime"}), "Reject": "FALSE", "Category": "", "Design": "", "Keyword": "",
           "SEO title": "", "Price": "9.99", "Margin": "60%", "Brand risk": "low", "Status": "NEW",
           "Title": "Itachi Figure with Akatsuki Cloak", "Tags": "Naruto, My Hero Academia, Anime", "Why": "ok"}
    sheet = FakeSheet()
    retag(CFG, sheet, [(5, row)], cat)
    assert sheet.updates[5]["Tags"] == "Naruto, Anime"
