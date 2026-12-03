"""Catalogue clean-up: find each existing store product on AliExpress by its photo.

For each product the store's photo is compared with the photos of AliExpress search results.
A product counts as found only when one result shows the same picture; then its cost today is
checked against the store price. Nothing in the store is changed: the findings go to the
"Catalogue" tab for you to decide (Keep / Reprice / Hide).

Env: CATALOGUE_COUNT (default 50), CATALOGUE_SKIP (start after this many, default 0).
"""
import re
from concurrent.futures import ThreadPoolExecutor

from . import photos
from .aliexpress import AliExpress, parse_freight, parse_product, pick_shipping, select_skus
from .auth import ensure_token
from .dedupe import SAME_PICTURE
from .pricing import price_for
from .util import env, load_config, to_float
from .woo import Woo

CLOSE = (40.0, 16.0)          # looks alike but not the same picture: worth a look by you
NOISE = {"the", "and", "with", "for", "of", "a", "an", "in", "on", "to", "by", "new", "style", "unisex",
         "men", "mens", "women", "womens", "kids", "boys", "girls", "size", "sizes", "inspired"}
HEADERS = ["Decision", "Verdict", "Store photo", "Product", "Store price", "AliExpress photo", "AliExpress",
           "Match", "Cost + ship", "Margin now", "Suggested price", "Store ID", "AliExpress ID", "Notes"]


def queries(name):
    name = re.sub(r"&[a-z#0-9]+;", " ", name or "")
    words = [w for w in re.findall(r"[A-Za-z0-9']+", name) if w.lower() not in NOISE and not re.fullmatch(r"\d{4,}", w)]
    full = " ".join(words[:8])
    short = " ".join(words[:4])
    return [q for q in dict.fromkeys([full, short]) if q]


def result_photos(raw):
    """{AliExpress product ID: main photo URL} from a search reply, whatever the field is called."""
    out = {}

    def walk(obj):
        if isinstance(obj, dict):
            pid = next((str(obj[k]) for k in ("itemId", "product_id", "productId", "item_id") if obj.get(k)), None)
            pic = next((v for k, v in obj.items() if isinstance(v, str) and re.search(r"pic|image|img", k, re.I)
                        and re.search(r"\.(jpe?g|png|webp)", v, re.I)), None)
            if pid and pic:
                out.setdefault(pid, ("https:" + pic) if pic.startswith("//") else pic)
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)
    walk(raw)
    return out


def look(img):
    return {"prints": photos.fingerprints(img), "tiny": photos.tiny(img)}


def compare(mine, theirs):
    """(worst, average) difference between the closest pair of copies; lower is closer."""
    return photos.closest_look(mine["tiny"], theirs["tiny"])


def find_on_aliexpress(ae, store, product):
    images = [i.get("src") for i in product.get("images") or [] if i.get("src")][:2]
    mine = [look(img) for img in (photos.store_photo(u) for u in images) if img is not None]
    if not mine:
        return None, "store photo could not be read"
    best = None
    for q in queries(product.get("name")):
        raw = ae.text_search(q, store["ship_to_country"], store["currency"], 1, 20)
        pics = result_photos(raw)
        if not pics:
            continue

        def score(item):
            pid, url = item
            img = photos.download(url)
            if img is None:
                return None
            theirs = look(img)
            worst, avg = min(compare(m, theirs) for m in mine)
            return (worst, avg, pid, url)

        with ThreadPoolExecutor(6) as pool:
            scored = [s for s in pool.map(score, pics.items()) if s]
        if scored:
            top = min(scored)
            if best is None or top < best:
                best = top
        if best and best[0] <= SAME_PICTURE[0] and best[1] <= SAME_PICTURE[1]:
            break
    if not best:
        return None, "no search results with photos"
    return best, ""


def cost_today(ae, cfg, pid):
    store, f = cfg["store"], cfg["filters"]
    p = parse_product(ae.product_get(pid, store["ship_to_country"], store["currency"], store["language"]))
    skus = select_skus(p["skus"], cfg)
    if not skus:
        return None, "out of stock on AliExpress", p
    cheapest = min(skus, key=lambda s: s["price"])
    ship = pick_shipping(parse_freight(ae.freight(pid, cheapest["sku_id"], store["ship_to_country"], store["currency"])),
                         f["max_delivery_days"])
    if not ship:
        return None, f"no shipping within {f['max_delivery_days']} days", p
    return (cheapest["price"], ship["fee"]), "", p


def judge(cfg, price, cost, ship):
    fees = cfg["pricing"].get("card_fee") or {"rate": 0.029, "fixed": 0.30}
    base = cost + ship
    net = price * (1 - fees["rate"]) - fees["fixed"]
    margin = (net - base) / price if price else 0
    suggested, _ = price_for(cost, ship, cfg["pricing"])
    floor = cfg["pricing"].get("existing_reprice_below_margin", 0.30)
    if margin >= floor:
        return "Keep", margin, price
    return "Reprice", margin, max(suggested, price)


def image_cell(url):
    return f'=IMAGE("{url}")' if url else ""


def main():
    cfg = load_config()
    count = int(env("CATALOGUE_COUNT", required=False, default="50") or 50)
    skip = int(env("CATALOGUE_SKIP", required=False, default="0") or 0)
    woo = Woo(env("WC_URL"), env("WC_KEY"), env("WC_SECRET"))
    ae = AliExpress(env("AE_APP_KEY"), env("AE_APP_SECRET"), ensure_token())

    # best sellers first: the products whose supplier matters most
    products, page = [], 1
    while len(products) < skip + count and page <= 20:
        batch = woo._req("GET", "products", params={"per_page": 100, "page": page, "status": "publish",
                                                     "orderby": "popularity", "order": "desc",
                                                     "_fields": "id,name,permalink,price,sku,images,total_sales"})
        products += [p for p in batch if not str(p.get("sku") or "").startswith("RIW-")]
        if len(batch) < 100:
            break
        page += 1
    products = products[skip: skip + count]
    print(f"Checking {len(products)} store products (best sellers first, after skipping {skip})")

    rows, tally = [], {}
    for n, product in enumerate(products, 1):
        name = re.sub(r"&#8211;", "-", product.get("name") or "")
        price = to_float(product.get("price")) or 0
        store_pic = (product.get("images") or [{}])[0].get("src", "")
        row = {"Decision": "", "Product": f'=HYPERLINK("{product["permalink"]}","{name[:90].replace(chr(34), "")}")',
               "Store photo": image_cell(store_pic), "Store price": price, "Store ID": product["id"]}
        try:
            best, why = find_on_aliexpress(ae, cfg["store"], product)
            if not best:
                row.update(Verdict="Not found", Notes=why)
            else:
                worst, avg, pid, url = best
                same = worst <= SAME_PICTURE[0] and avg <= SAME_PICTURE[1]
                close = worst <= CLOSE[0] and avg <= CLOSE[1]
                row.update({"AliExpress photo": image_cell(url), "AliExpress ID": pid,
                            "AliExpress": f'=HYPERLINK("https://www.aliexpress.com/item/{pid}.html","Open")',
                            "Match": f"{'Same picture' if same else 'Looks alike' if close else 'Different'} ({worst:.0f}/{avg:.0f})"})
                if not (same or close):
                    row.update(Verdict="Not found", Notes="closest search result is a different picture")
                else:
                    got, problem, _ = cost_today(ae, cfg, pid)
                    if not got:
                        row.update(Verdict="Not found" if same else "Check", Notes=problem)
                    else:
                        cost, ship = got
                        verdict, margin, suggested = judge(cfg, price, cost, ship)
                        if not same:
                            verdict, note = "Check", "looks alike but not the same photo: confirm it is the same item"
                        else:
                            note = ""
                        row.update({"Verdict": verdict, "Cost + ship": round(cost + ship, 2),
                                    "Margin now": f"{margin:.0%}", "Notes": note,
                                    "Suggested price": suggested if verdict == "Reprice" else ""})
        except Exception as e:
            row.update(Verdict="Error", Notes=str(e)[:150])
        tally[row["Verdict"]] = tally.get(row["Verdict"], 0) + 1
        rows.append(row)
        print(f"{n:3d}. {name[:55]:55s} -> {row['Verdict']}  {row.get('Match', '')}  {row.get('Notes', '')}")

    print("SUMMARY: " + ", ".join(f"{k}: {v}" for k, v in sorted(tally.items())))
    write_tab(rows, append=skip > 0)


def write_tab(rows, append=False):
    import json
    import gspread
    from google.oauth2.service_account import Credentials
    creds = Credentials.from_service_account_info(json.loads(env("GOOGLE_SERVICE_ACCOUNT_JSON")),
                                                  scopes=["https://www.googleapis.com/auth/spreadsheets"])
    book = gspread.authorize(creds).open_by_key(env("SHEET_ID"))
    try:
        ws = book.worksheet("Catalogue")
    except gspread.WorksheetNotFound:
        ws = book.add_worksheet(title="Catalogue", rows=2000, cols=len(HEADERS))
    values = [[r.get(h, "") for h in HEADERS] for r in rows]
    if append:
        ws.append_rows(values, value_input_option="USER_ENTERED")
    else:
        ws.clear()
        ws.update(values=[HEADERS] + values, range_name="A1", value_input_option="USER_ENTERED")
    sid = ws.id
    end = len(values) + 1
    book.batch_update({"requests": [
        {"setDataValidation": {"range": {"sheetId": sid, "startRowIndex": 1, "endRowIndex": 2000, "startColumnIndex": 0, "endColumnIndex": 1},
                               "rule": {"condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": v} for v in ("Keep", "Reprice", "Hide")]},
                                        "showCustomUi": True, "strict": True}}},
        {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "ROWS", "startIndex": 1, "endIndex": end},
                                       "properties": {"pixelSize": 90}, "fields": "pixelSize"}},
        {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": 2, "endIndex": 3},
                                       "properties": {"pixelSize": 100}, "fields": "pixelSize"}},
        {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": 5, "endIndex": 6},
                                       "properties": {"pixelSize": 100}, "fields": "pixelSize"}},
        {"updateSheetProperties": {"properties": {"sheetId": sid, "gridProperties": {"frozenRowCount": 1}},
                                   "fields": "gridProperties.frozenRowCount"}},
    ]})
    print(f"Catalogue tab: {len(values)} rows written")


if __name__ == "__main__":
    main()
