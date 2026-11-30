"""Memory of what the store already sells and what has been suggested before, so nothing is listed twice.

Three checks, cheapest first:
1. the AliExpress listing itself was suggested before (its ID is in Review or History);
2. one of its photos is the same photo as a product already in the store;
3. one of its photos is the same photo as something suggested or rejected before
   (the same item sold by another seller).
What photos can't catch (the same item photographed differently) is left to the reviewer,
with a count of, and a link to, the similar products the store already has.
"""
import hashlib
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode

from . import photos
from .catalog import tag_key, term_name

# The most bits that may differ: (whole photo, of 256; product only, of 64).
SAME = (20, 12)          # the same photo: skip the find
POSSIBLE = (44, 20)      # close: list the find, but point at the store product
PER_PRODUCT = 3          # photos fingerprinted per store product
PER_FIND = 4             # photos compared per AliExpress find
GENERIC = 3              # a photo shared by this many products is a size chart or banner, not a product


def photos_key(product):
    """Changes when a product's first photos change, so it gets fingerprinted again."""
    srcs = [i.get("src", "") for i in (product.get("images") or [])[:PER_PRODUCT]]
    return hashlib.md5(" ".join(srcs).encode()).hexdigest()[:12] if srcs else ""


def update_store_index(products, saved, log=print, workers=8):
    """Fingerprint the photos of store products that are new or whose photos changed.

    saved: {product ID: {"key", "prints"}} as kept in the Store index tab.
    Returns (rows for the tab, how many products were fingerprinted now)."""
    todo = [p for p in products if photos_key(p) and saved.get(str(p["id"]), {}).get("key") != photos_key(p)]

    def work(product):
        prints = []
        for image in (product.get("images") or [])[:PER_PRODUCT]:
            img = photos.store_photo(image.get("src", ""))
            if img is not None:
                prints += photos.fingerprints(img)
        return str(product["id"]), prints

    fresh = {}
    if todo:
        with ThreadPoolExecutor(workers) as pool:
            for n, (pid, prints) in enumerate(pool.map(work, todo), start=1):
                fresh[pid] = prints
                if n % 250 == 0:
                    log(f"  fingerprinted the photos of {n} of {len(todo)} store products")
    rows = []
    for p in products:
        pid, key = str(p["id"]), photos_key(p)
        prints = fresh[pid] if pid in fresh else saved.get(pid, {}).get("prints", [])
        if key and prints:              # photos that couldn't be read are tried again next run
            rows.append([pid, term_name(p), p.get("permalink", ""), key, " ".join(prints)])
    return rows, len(todo)


def index_from_rows(rows):
    """Photo index of the store. Photos used by several products (size charts, banners) are left out."""
    used_by = Counter()
    for row in rows:
        used_by.update({p[:64] for p in row[4].split()})
    index = photos.PhotoIndex()
    for pid, name, link, _, prints in rows:
        index.add([p for p in prints.split() if used_by[p[:64]] < GENERIC], {"id": pid, "name": name, "link": link})
    return index


class Memory:
    """What a run knows about the store and about earlier suggestions."""

    def __init__(self, store_url="", products=(), catalog=None):
        self.store_url = store_url.rstrip("/")
        self.products = list(products)
        self.catalog = catalog
        self.store = photos.PhotoIndex()      # photos of products in the store
        self.seen = photos.PhotoIndex()       # photos of finds suggested or rejected before
        self.known_ids = set()                # AliExpress product IDs suggested before
        self.front_end_filter = False         # set by the caller when the shop page can filter by tag

    # --- loading ---------------------------------------------------------
    def load_store(self, sheet, log=print):
        rows, done = update_store_index(self.products, sheet.store_index(), log)
        if done:
            sheet.save_store_index(rows)
        self.store = index_from_rows(rows)
        log(f"Store photos: {len(rows)} products indexed ({done} fingerprinted now), {len(self.store)} fingerprints")

    def load_history(self, sheet, log=print):
        """Read History, and add any product that is in Review but not yet in History."""
        review = sheet.rows()
        history = sheet.history()
        suggested = {h["Product ID"].lstrip("'") for h in history if h["Event"] == "SUGGESTED"}
        missing = []
        for _, r in review:
            pid = r["Product ID"].lstrip("'")
            if not pid or pid in suggested:
                continue
            try:
                data = json.loads(r["Data"])
            except ValueError:
                data = {}
            prints = data.get("prints") or _prints_of(data.get("gallery") or [])
            missing.append({"Event": "SUGGESTED", "Product ID": pid, "Title": r["Title"].lstrip("'"),
                            "Photo fingerprints": " ".join(prints)})
        if missing:
            sheet.add_history(missing)
            log(f"History: noted {len(missing)} products from Review that weren't in it yet")
        dropped = {r["Product ID"].lstrip("'") for _, r in review if r["Status"].strip().upper().startswith("DROPPED")}
        for h in history + [dict(m, **{"When (UTC)": ""}) for m in missing]:
            pid = h["Product ID"].lstrip("'")
            if not pid:
                continue
            self.known_ids.add(pid)
            # A find the rules dropped may come back from a better seller; one you saw or rejected may not.
            if h["Event"] == "SUGGESTED" and pid not in dropped:
                self.seen.add(h.get("Photo fingerprints", "").split(), {"id": pid, "name": h.get("Title", "")})
        self.known_ids |= {r["Product ID"].lstrip("'") for _, r in review if r["Product ID"]}

    # --- checks ----------------------------------------------------------
    def check(self, prints, own_id=None):
        """Is this find already known? Returns (verdict, match, possible):
        verdict 'store' (already sold in the store) or 'seen' (suggested or rejected before) with the
        matching product, or (None, None, a store product that looks close) when it is new."""
        hit = self.store.closest(prints, SAME)
        if hit:
            return "store", hit, None
        hit = self.seen.closest(prints, SAME, skip=lambda ref: ref["id"] == own_id)
        if hit:
            return "seen", hit, None
        return None, None, self.store.closest(prints, POSSIBLE)

    def remember(self, pid, title, prints):
        """Within one run: don't list the same item again from the next seller."""
        self.known_ids.add(pid)
        self.seen.add(prints, {"id": pid, "name": title})

    # --- what the store already has that is like this ---------------------
    def similar(self, category_path, character):
        """(how many store products share this category and this character, link to see them)."""
        if not (self.catalog and category_path and character):
            return 0, ""
        cat_id = self.catalog.all_paths.get(category_path)
        tag = self.catalog.tag_terms.get(tag_key(character))
        cat = self.catalog.category_terms.get(cat_id)
        if not (cat and tag):
            return 0, ""
        count = sum(1 for p in self.products
                    if any(c.get("id") == cat_id for c in p.get("categories") or [])
                    and any(t.get("id") == tag["id"] for t in p.get("tags") or []))
        query = urlencode({"post_type": "product", "product_cat": cat["slug"], "product_tag": tag["slug"]})
        page = f"{self.store_url}/?{query}" if self.front_end_filter else f"{self.store_url}/wp-admin/edit.php?{query}"
        return count, page


def _prints_of(urls):
    out = []
    for url in urls[:PER_FIND]:
        img = photos.download(url)
        if img is not None:
            out += photos.fingerprints(img)
    return out
