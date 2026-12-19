"""Send the store's products to Google Merchant Center through Google's Merchant API.

This replaces the feed plugin: prices go in the store's own currency (USD), every product carries
the brand and, where it has one, its RIW code as MPN, and each option of a product (size, colour,
design) is its own item, linked to the page with that option already picked, so the price Google
shows is the price the page shows.

Actions (MERCHANT_ACTION):
  whoami    print the Google service account this system uses (to add it to Merchant Center)
  register  register this system's Google Cloud project with the Merchant Center account (once)
  setup     create the "RIW store sync" data source in Merchant Center (once)
  dry       build the items and print a few, sending nothing
  push      send every item, and remove items whose product is gone or hidden
"""
import html
import json
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode

from .ids import google_fields
from .util import env, load_config, to_float
from .woo import Woo

SCOPES = ["https://www.googleapis.com/auth/content"]
SOURCE_NAME = "RIW store sync"
FEED_LABEL = "US"
LANGUAGE = "en"
MAX_IMAGES = 10


def credentials():
    from google.oauth2 import service_account
    info = json.loads(env("GOOGLE_SERVICE_ACCOUNT_JSON"))
    return info, service_account.Credentials.from_service_account_info(info, scopes=SCOPES)


# ---------- reading the store ----------

def category_paths(categories):
    """{category id: "Men > Topwear > Tshirts"}"""
    by_id = {c["id"]: c for c in categories}

    def path(c, depth=0):
        parent = by_id.get(c.get("parent"))
        name = html.unescape(c.get("name") or "")
        return (path(parent, depth + 1) + " > " if parent and depth < 10 else "") + name

    return {c["id"]: path(c) for c in categories}


def plain(text, limit):
    text = re.sub(r"<(br|/p|/li|/h\d)[^>]*>", "\n", text or "", flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\s*\n\s*", "\n", text).strip()
    return text[:limit].rstrip()


def slug(text):
    """WordPress's sanitize_title, near enough for picking an option in a product link."""
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")


def meta(obj, key):
    for m in obj.get("meta_data") or []:
        if m.get("key") == key:
            return m.get("value")
    return None


def read_store(woo, limit=0):
    """Published products with their variations."""
    fields = ("id,name,permalink,status,type,sku,price,regular_price,sale_price,on_sale,stock_status,"
              "catalog_visibility,description,short_description,images,categories,tags,attributes,meta_data")
    products, page = [], 1
    while True:
        batch = woo._req("GET", "products", params={"per_page": 100, "page": page, "status": "publish", "_fields": fields})
        products.extend(batch)
        if len(batch) < 100 or (limit and len(products) >= limit):
            break
        page += 1
    if limit:
        products = products[:limit]

    def variations(p):
        if p.get("type") != "variable":
            return p, []
        out, vpage = [], 1
        while True:
            batch = woo._req("GET", f"products/{p['id']}/variations", params={
                "per_page": 100, "page": vpage,
                "_fields": "id,sku,status,price,regular_price,sale_price,on_sale,stock_status,image,attributes,meta_data"})
            out.extend(batch)
            if len(batch) < 100:
                return p, out
            vpage += 1

    with ThreadPoolExecutor(max_workers=6) as pool:
        return list(pool.map(variations, products))


# ---------- building items ----------

def money(value):
    amount = to_float(value)
    if not amount or amount <= 0:
        return None
    return {"amount_micros": int(round(amount * 1_000_000)), "currency_code": "USD"}


AVAILABILITY = {"instock": "IN_STOCK", "outofstock": "OUT_OF_STOCK", "onbackorder": "BACKORDER"}
AGE = {"adult": "ADULT", "kids": "KIDS"}
GENDER = {"male": "MALE", "female": "FEMALE", "unisex": "UNISEX"}


def option_kind(name):
    n = (name or "").lower()
    if re.search(r"pack|quantity|pcs|pieces|\bset\b|phone|model", n):
        return None
    if re.search(r"colou?r", n):
        return "color"
    if re.search(r"\bsize\b|shoe size|ring size", n):
        return "size"
    if re.search(r"\bdesign\b|\bpattern\b|\bprint\b", n):
        return "pattern"
    return None


WEARABLE = re.compile(r"cloth|topwear|tshirt|hood|sweat|jacket|cosplay|costume|innerwear|swim|pajama|dress|pants|"
                      r"shorts|socks|footwear|slipper|sandal|shoe|mask|wig|cap|hat|beanie|glove|scarf|sunglass", re.I)


def size_age(size):
    """'120 cm (5-6 Y)' and '3T' are children's sizes; '170 cm (adult)' is an adult's."""
    s = size or ""
    if re.search(r"\(adult\)", s, re.I):
        return "ADULT"
    if re.search(r"\d\s*Y\)|\b\d{1,2}(-\d{1,2})? Y\b|^\d{1,2}T$", s):
        return "KIDS"
    return None


def variant_link(permalink, attributes):
    query = {}
    for a in attributes:
        name, option = a.get("name") or "", a.get("option") or ""
        if not option:
            continue
        if a.get("id"):                                       # a store-wide attribute (pa_...)
            query["attribute_pa_" + slug(a.get("slug") or name).replace("pa-", "", 1)] = slug(option)
        else:                                                 # an attribute typed on the product
            query["attribute_" + slug(name)] = option
    return permalink + ("?" + urlencode(query) if query else "")


def build_items(cfg, store, paths):
    """(items, skipped): items are dicts ready for the Merchant API."""
    items, skipped = [], []
    brand = (cfg.get("google") or {}).get("brand", "Realinfinitywar")
    for p, vars_ in store:
        if p.get("status") != "publish" or p.get("catalog_visibility") == "hidden":
            skipped.append((p["id"], "hidden"))
            continue
        if any(m.get("key") == "_riw_google_feed" and str(m.get("value")).lower() == "no" for m in p.get("meta_data") or []):
            skipped.append((p["id"], "another company's brand: kept out of Google"))
            continue
        images = [i.get("src") for i in p.get("images") or [] if i.get("src")]
        if not images:
            skipped.append((p["id"], "no photo"))
            continue
        cat_paths = [paths[c["id"]] for c in p.get("categories") or [] if c.get("id") in paths]
        g = google_fields(cfg, cat_paths)
        base = {
            "title": plain(p.get("name"), 150),
            "description": plain(p.get("description") or p.get("short_description") or p.get("name"), 5000),
            "brand": brand,
            "condition": "NEW",
            "product_types": [c for c in cat_paths if c][:10],
        }
        theme_tags = {(t.get("tag") or "").lower() for t in (cfg.get("themes") or {}).values()}
        campaign = next((html.unescape(t["name"]) for t in p.get("tags") or [] if html.unescape(t["name"]).lower() in theme_tags), None)
        if campaign:
            base["custom_label_0"] = campaign[:100]
        if g.get("age_group"):
            base["age_group"] = AGE[g["age_group"]]
            base["gender"] = GENDER[g["gender"]]
        elif WEARABLE.search(" ".join(cat_paths)):        # Google asks clothing and accessories for both
            kids = re.search(r"\bkids?\b|\bboys?\b|\bgirls?\b|children|toddler", p.get("name") or "", re.I)
            base["age_group"] = AGE["kids"] if kids else AGE["adult"]
            base["gender"] = GENDER["unisex"]
        # options a simple product has only one value of (its colour, its size)
        for a in p.get("attributes") or []:
            kind = option_kind(a.get("name"))
            if kind and len(a.get("options") or []) == 1 and not a.get("variation"):
                base[kind] = str(a["options"][0])[:100]

        if p.get("type") == "variable":
            live = [v for v in vars_ if v.get("status", "publish") == "publish" and money(v.get("regular_price") or v.get("price"))]
            if not live:
                skipped.append((p["id"], "no priced options"))
                continue
            for v in live:
                item = dict(base)
                item["item_group_title"] = base["title"]
                mpn = meta(v, "_riw_mpn") or (v.get("sku") if str(v.get("sku") or "").startswith("RIW-") else None)
                options = []
                for a in v.get("attributes") or []:
                    kind = option_kind(a.get("name"))
                    if kind and a.get("option"):
                        item[kind] = str(a["option"])[:100]
                    if a.get("option"):
                        options.append({"name": str(a.get("name"))[:100], "value": str(a["option"])[:100]})
                if options:
                    item["variant_options"] = options
                age = size_age(item.get("size"))
                if age and "age_group" in item:              # a costume sold in kids' and adult sizes
                    item["age_group"] = AGE["kids"] if age == "KIDS" else AGE["adult"]
                own = (v.get("image") or {}).get("src")
                pics = ([own] if own else []) + [i for i in images if i != own]
                item.update(offer_id=f"{p['id']}_{v['id']}", item_group_id=str(p["id"]),
                            link=variant_link(p["permalink"], v.get("attributes") or []),
                            image_link=pics[0], additional_image_links=pics[1:MAX_IMAGES + 1],
                            availability=AVAILABILITY.get(v.get("stock_status"), "IN_STOCK"))
                add_price(item, v)
                add_ids(item, mpn)
                items.append(item)
        else:
            if not money(p.get("regular_price") or p.get("price")):
                skipped.append((p["id"], "no price"))
                continue
            item = dict(base)
            mpn = meta(p, "_riw_mpn") or (p.get("sku") if str(p.get("sku") or "").startswith("RIW-") else None)
            item.update(offer_id=str(p["id"]), link=p["permalink"], image_link=images[0],
                        additional_image_links=images[1:MAX_IMAGES + 1],
                        availability=AVAILABILITY.get(p.get("stock_status"), "IN_STOCK"))
            add_price(item, p)
            add_ids(item, mpn)
            items.append(item)
    return items, skipped


def add_price(item, obj):
    regular = money(obj.get("regular_price")) or money(obj.get("price"))
    item["price"] = regular
    sale = money(obj.get("sale_price")) if obj.get("on_sale") else None
    if sale and sale["amount_micros"] < regular["amount_micros"]:
        item["sale_price"] = sale


def add_ids(item, mpn):
    if mpn:
        item["mpn"] = str(mpn)
        item["identifier_exists"] = True
    else:
        item["identifier_exists"] = False


# ---------- Merchant Center ----------

class Merchant:
    def __init__(self, account_id):
        from google.shopping import merchant_datasources_v1 as md
        from google.shopping import merchant_products_v1 as mp
        self.md, self.mp = md, mp
        self.info, self.creds = credentials()
        self.account = f"accounts/{account_id}"
        self.sources = md.DataSourcesServiceClient(credentials=self.creds)
        self.inputs = mp.ProductInputsServiceClient(credentials=self.creds)
        self.products = mp.ProductsServiceClient(credentials=self.creds)

    def register(self, developer_email):
        from google.shopping import merchant_accounts_v1 as ma
        client = ma.DeveloperRegistrationServiceClient(credentials=self.creds)
        return client.register_gcp(ma.RegisterGcpRequest(name=f"{self.account}/developerRegistration",
                                                         developer_email=developer_email))

    def source(self, create=False):
        for ds in self.sources.list_data_sources(parent=self.account):
            if ds.display_name == SOURCE_NAME:
                return ds.name
        if not create:
            raise SystemExit(f'No "{SOURCE_NAME}" data source yet: run the setup action first.')
        md = self.md
        primary = md.PrimaryProductDataSource(content_language=LANGUAGE, feed_label=FEED_LABEL, countries=["US", "CA"])
        try:
            ds = self.sources.create_data_source(parent=self.account, data_source=md.DataSource(
                display_name=SOURCE_NAME, primary_product_data_source=primary))
        except Exception as e:                    # some account types refuse a country list here
            print(f"Creating with countries failed ({e}); trying without")
            primary = md.PrimaryProductDataSource(content_language=LANGUAGE, feed_label=FEED_LABEL)
            ds = self.sources.create_data_source(parent=self.account, data_source=md.DataSource(
                display_name=SOURCE_NAME, primary_product_data_source=primary))
        return ds.name

    def to_input(self, item):
        mp = self.mp
        from google.shopping.type import Price
        attrs = dict(item)
        offer_id = attrs.pop("offer_id")
        for k in ("price", "sale_price"):
            if k in attrs:
                attrs[k] = Price(**attrs[k])
        if "variant_options" in attrs:
            attrs["variant_options"] = [mp.ProductAttributes.VariantOption(**o) for o in attrs["variant_options"]]
        return mp.ProductInput(offer_id=offer_id, content_language=LANGUAGE, feed_label=FEED_LABEL,
                               product_attributes=mp.ProductAttributes(**attrs))

    def push(self, items, source):
        errors = []

        def send(item):
            try:
                self.inputs.insert_product_input(request=self.mp.InsertProductInputRequest(
                    parent=self.account, data_source=source, product_input=self.to_input(item)))
                return None
            except Exception as e:
                return (item["offer_id"], str(e)[:300])

        first = [send(i) for i in items[:5]]            # stop early if Google refuses everything
        errors.extend(r for r in first if r)
        if len(errors) == len(first) and first:
            return errors + [(i["offer_id"], "not sent") for i in items[5:]]
        with ThreadPoolExecutor(max_workers=16) as pool:
            for result in pool.map(send, items[5:]):
                if result:
                    errors.append(result)
        return errors

    def remove_stale(self, keep, source):
        """Delete items this system sent earlier whose product is gone, hidden or changed options."""
        gone = []
        for product in self.products.list_products(request=self.mp.ListProductsRequest(parent=self.account, page_size=1000)):
            if product.data_source != source or product.offer_id in keep:
                continue
            name = f"{self.account}/productInputs/{product.name.split('/')[-1]}"
            try:
                self.inputs.delete_product_input(request=self.mp.DeleteProductInputRequest(name=name, data_source=source))
                gone.append(product.offer_id)
            except Exception as e:
                print(f"Could not remove {product.offer_id}: {str(e)[:200]}")
        return gone

    def problems(self, limit=15):
        """The most common item issues Google reports right now."""
        from collections import Counter
        issues, total, shown = Counter(), 0, Counter()
        self.disapproved = []
        for product in self.products.list_products(request=self.mp.ListProductsRequest(parent=self.account, page_size=1000)):
            total += 1
            status = product.product_status
            for dest in status.destination_statuses:
                for c in dest.approved_countries:
                    shown[c] += 1
            for issue in status.item_level_issues:
                issues[f"{issue.severity.name}: {issue.description} ({issue.attribute or '-'})"] += 1
                if issue.severity.name == "DISAPPROVED":
                    attrs = product.product_attributes
                    self.disapproved.append((product.offer_id, product.data_source.split("/")[-1], issue.description,
                                             ",".join(issue.applicable_countries), attrs.title[:70], attrs.image_link))
        return total, shown, issues.most_common(limit)

    def drop(self, store_ids, old):
        """Delete from Merchant Center every item of these store products (any variant) and these
        <data source>/<offer id> leftovers of the old feed plugin."""
        gone = []
        for product in self.products.list_products(request=self.mp.ListProductsRequest(parent=self.account, page_size=1000)):
            src = product.data_source.split("/")[-1]
            base = product.offer_id.split("_")[0]
            if base not in store_ids and f"{src}/{product.offer_id}" not in old:
                continue
            name = f"{self.account}/productInputs/{product.name.split('/')[-1]}"
            try:
                self.inputs.delete_product_input(request=self.mp.DeleteProductInputRequest(name=name, data_source=product.data_source))
                gone.append(f"{src}/{product.offer_id}")
            except Exception as e:
                print(f"Could not remove {src}/{product.offer_id}: {str(e)[:200]}")
        return gone


def keep_out_brands(cfg):
    """Owner, Dec 6: the Funko, POP MART and other branded products he approved stay in the store but
    are kept out of the Google feed. Found from Claude's reasons on the Overrides tab."""
    from .sheet import Sheet
    from .upload import FEED_FLAG, OTHER_BRAND
    sheet = Sheet(env("GOOGLE_SERVICE_ACCOUNT_JSON"), env("SHEET_ID"))
    flagged = {o["Product ID"].strip().lstrip("'"): o["Title"] for o in sheet.overrides(last=100000)
               if OTHER_BRAND.search(" ".join((o.get("Claude's reason", ""), o.get("Title", ""))))}
    print(f"{len(flagged)} AliExpress listings with another company's brand among your approvals")
    woo = Woo(env("WC_URL"), env("WC_KEY"), env("WC_SECRET"))
    page, todo = 1, []
    while True:
        batch = woo._req("GET", "products", params={"per_page": 100, "page": page, "status": "any", "_fields": "id,name,meta_data"})
        for p in batch:
            meta = {m.get("key"): str(m.get("value")) for m in p.get("meta_data") or []}
            if meta.get("_ae_product_id") in flagged and meta.get(FEED_FLAG) != "no":
                todo.append(p)
        if len(batch) < 100:
            break
        page += 1
    for i in range(0, len(todo), 100):
        woo._req("POST", "products/batch", json_body={"update": [
            {"id": p["id"], "meta_data": [{"key": FEED_FLAG, "value": "no"}]} for p in todo[i:i + 100]]})
    print(f"[merchant] Kept out of Google: {len(todo)} products. " + "; ".join(f'{p["id"]} {p["name"][:50]}' for p in todo))


def main():
    cfg = load_config()
    action = env("MERCHANT_ACTION", required=False, default="dry") or "dry"
    account_id = str((cfg.get("google") or {}).get("merchant_id") or env("MERCHANT_ID"))
    if action == "whoami":
        info, _ = credentials()
        print(f"Service account: {info.get('client_email')}  (Google Cloud project: {info.get('project_id')})")
        return
    if action == "keep-out-brands":
        keep_out_brands(cfg)
        return
    if action in ("dry", "push"):
        woo = Woo(env("WC_URL"), env("WC_KEY"), env("WC_SECRET"))
        limit = int(env("MERCHANT_LIMIT", required=False, default="0") or 0)
        paths = category_paths(woo.categories())
        store = read_store(woo, limit)
        items, skipped = build_items(cfg, store, paths)
        print(f"Store: {len(store)} products -> {len(items)} items for Google; {len(skipped)} products left out")
        reasons = {}
        for _, why in skipped:
            reasons[why] = reasons.get(why, 0) + 1
        if reasons:
            print("Left out: " + ", ".join(f"{n} {why}" for why, n in reasons.items()))
        with_mpn = sum(1 for i in items if i.get("mpn"))
        print(f"Items with an RIW code as MPN: {with_mpn}; with gender/age group: {sum(1 for i in items if 'gender' in i)}")
        if action == "dry":
            for item in items[:3] + [i for i in items if i.get("mpn")][:2]:
                print(json.dumps(item, indent=1)[:1500])
            return
    m = Merchant(account_id)
    if action == "register":
        print(m.register(env("DEVELOPER_EMAIL", required=False, default="realinfinitywar@gmail.com")))
    elif action == "setup":
        print(f"Data source: {m.source(create=True)}")
    elif action == "drop":
        # Owner, Dec 13: Google items that can't be fixed leave Google; the products stay in the store.
        ids = [x.strip() for x in env("MERCHANT_IDS", required=False, default="").replace(",", " ").split() if x.strip()]
        store_ids = {x for x in ids if x.isdigit()}
        old = {x for x in ids if "/" in x}
        if store_ids:
            from .upload import FEED_FLAG
            woo = Woo(env("WC_URL"), env("WC_KEY"), env("WC_SECRET"))
            woo._req("POST", "products/batch", json_body={"update": [
                {"id": int(i), "meta_data": [{"key": FEED_FLAG, "value": "no"}]} for i in sorted(store_ids)]})
            print(f"[merchant] Kept out of Google from now on: {len(store_ids)} store products: {', '.join(sorted(store_ids))}")
        gone = m.drop(store_ids, old)
        print(f"[merchant] Removed {len(gone)} items from Merchant Center: {', '.join(gone)}")
    elif action == "out-of-stock":
        # Owner, Dec 19: products whose supplier is gone show out of stock (store and Google), nothing deleted.
        woo = Woo(env("WC_URL"), env("WC_KEY"), env("WC_SECRET"))
        ids = [x for x in env("MERCHANT_IDS", required=False, default="").replace(",", " ").split() if x.isdigit()]
        for pid in ids:
            p = woo._req("GET", f"products/{pid}", params={"_fields": "id,name,type"})
            if p.get("type") == "variable":
                vs = woo._req("GET", f"products/{pid}/variations", params={"per_page": 100, "_fields": "id"})
                if vs:
                    woo._req("POST", f"products/{pid}/variations/batch",
                             json_body={"update": [{"id": v["id"], "manage_stock": False, "stock_status": "outofstock"} for v in vs]})
            woo._req("PUT", f"products/{pid}", json_body={"manage_stock": False, "stock_status": "outofstock"})
            print(f"[merchant] out of stock: {pid} {p.get('name', '')[:70]}")
    elif action == "status":
        total, shown, issues = m.problems()
        print(f"Merchant Center holds {total} items; approved by country: {dict(shown)}")
        for text, n in issues:
            print(f"  {n:5d}  {text}")
        print("Disapproved items (offer id | data source | issue | countries | title | main photo):")
        for row in m.disapproved:
            print("  " + " | ".join(str(x) for x in row))
    elif action == "push":
        source = m.source()
        errors = m.push(items, source)
        sent = len(items) - len(errors)
        print(f"Sent {sent} items to Merchant Center; {len(errors)} refused")
        for offer, err in errors[:15]:
            print(f"  {offer}: {err}")
        if not limit and sent:
            gone = m.remove_stale({i["offer_id"] for i in items}, source)
            print(f"Removed {len(gone)} items whose product is gone or hidden")


if __name__ == "__main__":
    main()
