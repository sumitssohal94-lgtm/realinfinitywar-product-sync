import hashlib
import hmac
import json

from src import ai
from src.aliexpress import AliExpress, parse_freight, parse_product, parse_search, pick_shipping, select_skus
from src.catalog import Catalog, canonical_tags, companions, match_categories, one_per_branch, split_tags
from src.pricing import price_for, scaled
from src.scout import run_settings
from src.sheet import DrySheet, HEADERS
from src.upload import (apply_edits, build_product, row_category_ids, row_tags,
                        seo_image_url, seo_meta)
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
                                  "name": SEO["title"], "alt": "Hero logo tee front view"}]
    # Size is a variant option, so the duplicate "Size" spec is dropped; Material is added as a visible detail.
    assert payload["attributes"] == [
        {"name": "Size", "options": ["M", "L"], "variation": True, "visible": True},
        {"name": "Material", "options": ["Cotton"], "variation": False, "visible": True}]
    meta = {m["key"]: m["value"] for m in payload["meta_data"]}
    assert meta["_yoast_wpseo_title"] == SEO["seo_title"] and meta["_yoast_wpseo_focuskw"] == "hero logo tee"
    assert meta["_yoast_wpseo_metadesc"] == SEO["meta_description"]
    assert {v["regular_price"] for v in variations} == {"15.99", "17.99"}  # (5+1)*2.5 -> 15.99; (6+1)*2.5 -> 17.99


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


def test_refresh_rechecks_only_rows_still_waiting(monkeypatch):
    from src import scout

    class FakeSheet:
        def __init__(self):
            self.sets, self.logs = [], []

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
            ]

        def set(self, n, fields):
            self.sets.append((n, fields))

        def log(self, job, message):
            self.logs.append(message)

    def fake_evaluate(ae, cfg, cand, catalog, memory, api_key, n, seen):
        if cand["product_id"] == "14":
            raise scout.Skip("rating too low", "rating 4.1")
        if cand["product_id"] == "15":
            raise scout.Skip("shipping lookup gave no answer", "empty reply", temporary=True)
        assert cand["orders"] == 500 and cand["rating"] == 4.8
        return {"Approve": "FALSE", "Status": "NEW", "Tags": "MARVEL", "Found": "2026-11-29"}

    monkeypatch.setattr(scout, "evaluate", fake_evaluate)
    sheet = FakeSheet()
    scout.refresh(CFG, sheet, None, None, None, "key")
    assert sheet.sets == [(2, {"Status": "NEW", "Tags": "MARVEL", "Found": "2026-11-01"}),
                          (5, {"Status": "DROPPED: rating too low (rating 4.1)"}),
                          (7, {"Status": "NEW", "Tags": "MARVEL", "Found": "2026-11-29"})]   # row 6 untouched
    assert "4 waiting rows re-checked: 2 updated, 1 left as they were" in sheet.logs[0]
