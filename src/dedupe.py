"""Memory of what the store already sells and what has been suggested before, so nothing is listed twice.

Checks, cheapest first:
1. the AliExpress listing itself was suggested before (its ID is in Review or History);
2. one of its photos is the same picture as a photo of a product already in the store;
3. one of its photos is the same picture as something suggested or rejected before
   (the same item sold by another seller);
4. it uses different photos but is the same item as a store product with the same character in
   the same category: the AI compares the pictures (see ai.same_item).
"""
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode

from . import photos
from .util import env
from .catalog import tag_key, term_name

FORMAT = "3"             # how fingerprints are stored; raise it to have every store photo fingerprinted again
PER_PRODUCT = 3          # photos fingerprinted per store product
PER_FIND = 4             # photos compared per AliExpress find
# The most fingerprint bits that may differ: (whole photo, of 256; product only, of 64).
SHORTLIST = (40, 16)     # close enough to take a closer look at the two pictures themselves
TWIN = (6, 3)            # two store products showing the same picture
EXACT = (2, 1)           # as good as identical, for when the other picture can no longer be fetched
# The closer look (photos.difference): the most the worst block and the average may differ.
# Measured on this store's 1,626 products: one picture at two sizes never differed by more than
# 14 in its worst block, while the same mug or garment with a different print started at 26
# (two white mugs, one with Thor's logo and one with Hulk's, were 35 apart, though their
# fingerprints differed in only 6 of 256 bits, which is why fingerprints alone don't decide).
SAME_PICTURE = (20.0, 8.0)


def photos_key(product):
    """Changes when a product's first photos change, so it gets fingerprinted again."""
    srcs = [i.get("src", "") for i in (product.get("images") or [])[:PER_PRODUCT]]
    return FORMAT + ":" + hashlib.md5(" ".join(srcs).encode()).hexdigest()[:10] if srcs else ""


def update_store_index(products, saved, log=print, workers=8):
    """Fingerprint the photos of store products that are new or whose photos changed.

    saved: {product ID: {"key", "prints"}} as kept in the Store index tab.
    Returns (rows for the tab, how many products were fingerprinted now).
    A row's fingerprints are grouped by photo: photos separated by "|", in the product's own order."""
    todo = [p for p in products if photos_key(p) and saved.get(str(p["id"]), {}).get("key") != photos_key(p)]

    def work(product):
        per_photo = []
        for image in (product.get("images") or [])[:PER_PRODUCT]:
            img = photos.store_photo(image.get("src", ""))
            per_photo.append(" ".join(photos.fingerprints(img)) if img is not None else "")
        return str(product["id"]), "|".join(per_photo)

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
        prints = fresh[pid] if pid in fresh else saved.get(pid, {}).get("prints", "")
        if key and prints.strip("| "):          # photos that couldn't be read are tried again next run
            rows.append([pid, term_name(p), p.get("permalink", ""), key, prints])
    return rows, len(todo)


def index_from_rows(rows):
    """Photo index of the store, one entry per photo.

    Left out: pictures that several products show. In this store the second and third photos
    of many products are the same size chart or fabric close-up; such a picture says nothing
    about which product a find is. A main photo still counts when two products share it
    (a kids' and an adults' listing of one item), but not when three or more do.
    Returns (index, how many pictures were left out)."""
    entries = []
    for pid, name, link, _, prints in rows:
        for n, photo in enumerate(prints.split("|")):
            marks = photo.split()
            if marks:
                entries.append((marks, {"id": pid, "name": name, "link": link, "photo": n}, set()))
    firsts = [(int(marks[0][:64], 16), int(marks[0][64:], 16), ref, others) for marks, ref, others in entries]
    for i, (whole, product, ref, others) in enumerate(firsts):
        for other_whole, other_product, other, theirs in firsts[i + 1:]:
            if other["id"] != ref["id"] and (whole ^ other_whole).bit_count() <= TWIN[0] \
                    and (product ^ other_product).bit_count() <= TWIN[1]:
                others.add(other["id"])
                theirs.add(ref["id"])
    index, left_out = photos.PhotoIndex(), 0
    for marks, ref, others in entries:
        if len(others) >= (2 if ref["photo"] == 0 else 1):
            left_out += 1
        else:
            index.add(marks, ref)
    return index, left_out


class Memory:
    """What a run knows about the store and about earlier suggestions."""

    def __init__(self, store_url="", products=(), catalog=None):
        self.store_url = store_url.rstrip("/")
        self.products = list(products)
        self.by_id = {str(p["id"]): p for p in self.products}
        self.catalog = catalog
        self.store = photos.PhotoIndex()      # photos of products in the store
        self.seen = photos.PhotoIndex()       # photos of finds suggested or rejected before
        self.known_ids = set()                # AliExpress product IDs suggested before
        self.ignore_ids = {i.strip() for i in (env("REPLACES", required=False) or "").split(",") if i.strip()}
        self._tiny = {}

    # --- loading ---------------------------------------------------------
    def load_store(self, sheet, log=print):
        rows, done = update_store_index(self.products, sheet.store_index(), log)
        if done:
            sheet.save_store_index(rows)
        self.store, left_out = index_from_rows(rows)
        log(f"Store photos: {len(rows)} products indexed ({done} fingerprinted now), {len(self.store)} fingerprints in use, "
            f"{left_out} pictures left out because several products share them")

    def load_history(self, sheet, log=print, recheck=None):
        """Bring History up to date with Review (see note_review), then read it.

        recheck: says which Review rows are about to be checked again (a refresh). Their photos
        are left out here and added back one by one as each row passes, so of two waiting rows
        that show the same item the first is kept and only the second is dropped."""
        missing = note_review(sheet, log)
        review = sheet.rows()
        dropped = {r["Product ID"].lstrip("'") for _, r in review
                   if r["Status"].strip().upper().startswith("DROPPED") or (recheck and recheck(r))}
        history = sheet.history()
        noted = {(h["Event"], h["Product ID"].lstrip("'")) for h in history}
        for h in history + [m for m in missing if (m["Event"], m["Product ID"]) not in noted]:
            pid = h["Product ID"].lstrip("'")
            if not pid:
                continue
            self.known_ids.add(pid)
            # A find the rules dropped may come back from a better seller; one you saw or rejected may not.
            if h["Event"] == "SUGGESTED" and pid not in dropped:
                urls = h.get("Photos", "").split()
                for n, marks in enumerate(h.get("Photo fingerprints", "").split("|")):
                    self.seen.add(marks.split(), {"id": pid, "name": h.get("Title", "").lstrip("'"),
                                                  "url": urls[n] if n < len(urls) else ""})
        self.known_ids |= {r["Product ID"].lstrip("'") for _, r in review if r["Product ID"]}
        log(f"History: {len(self.known_ids)} products suggested so far, {len(self.seen)} photo fingerprints remembered")

    # --- checks ----------------------------------------------------------
    def _picture(self, key, src, store):
        """Small copy of a picture a find's photo comes close to, fetched once."""
        if key not in self._tiny:
            img = (photos.store_photo(src) if store else photos.download(src)) if src else None
            self._tiny[key] = photos.tiny(img) if img is not None else None
        return self._tiny[key]

    @staticmethod
    def _same_picture(mine, theirs):
        worst, average = photos.closest_look(mine, theirs)
        return worst <= SAME_PICTURE[0] and average <= SAME_PICTURE[1]

    def check(self, loaded, own_id=None):
        """Is this find already known? loaded: its first photos, each {"prints", "tiny"}.

        Fingerprints pick out the pictures that come close; then the two pictures themselves are
        compared, so the same mug with another logo is not mistaken for the same picture.
        Returns (verdict, match):
        - ("store", store product): one of its photos is the same picture as that product's;
        - ("seen", earlier find): another seller's listing of something suggested or rejected before;
        - (None, None): new."""
        match = self.in_store(loaded)
        if match:
            return "store", match
        for photo in loaded:
            for whole, product, ref in self.seen.near(photo["prints"], SHORTLIST, top=3, skip=lambda r: r["id"] == own_id):
                theirs = self._picture(("find", ref["url"]), ref["url"], False)
                if theirs:
                    if self._same_picture(photo["tiny"], theirs):
                        return "seen", ref
                elif whole <= EXACT[0] and product <= EXACT[1]:      # the old picture is gone: trust only a near-exact match
                    return "seen", ref
        return None, None

    def in_store(self, loaded):
        """The store product that shows the same picture as one of these photos, or None."""
        for photo in loaded:
            for _, _, ref in self.store.near(photo["prints"], SHORTLIST, top=3,
                                             skip=lambda r: r["id"] in self.ignore_ids):
                images = (self.by_id.get(ref["id"]) or {}).get("images") or []
                src = images[ref["photo"]]["src"] if ref["photo"] < len(images) else ""
                theirs = self._picture(("store", ref["id"], ref["photo"]), src, True)
                if theirs and self._same_picture(photo["tiny"], theirs):
                    return ref
        return None

    def add_to_store(self, product_id, name, link, loaded):
        """A product this run just uploaded: from now on its pictures count as the store's."""
        for n, photo in enumerate(loaded):
            self.store.add(photo["prints"], {"id": str(product_id), "name": name, "link": link, "photo": n})
            self._tiny[("store", str(product_id), n)] = photo["tiny"]

    def remember(self, pid, title, loaded):
        """Within one run: don't list the same item again from the next seller."""
        self.known_ids.add(pid)
        for photo in loaded:
            self.seen.add(photo["prints"], {"id": pid, "name": title, "url": photo["url"]})
            self._tiny[("find", photo["url"])] = photo["tiny"]

    def lookalikes(self, category_paths, character, loaded, words="", most=12):
        """Store products this find could be, under other photos, for the AI to compare.

        They come from the find's categories: first the ones with the same character, then the
        ones whose names share a telling word with the find ("spider" matches "Spiderman"; a word
        most names in the category have, like "keychain", tells nothing), nearest main photo
        first within each group. Products with neither are not worth asking about.
        Returns (how many share character and category, link to see those, [(product, picture)])."""
        alike, page = self.alike(category_paths, character)
        if not (self.catalog and category_paths):
            return 0, page, []
        cat_ids = {self.catalog.all_paths[p] for p in category_paths if p in self.catalog.all_paths}
        shelf = [p for p in self.products if any(c.get("id") in cat_ids for c in p.get("categories") or [])
                 and str(p["id"]) not in self.ignore_ids]
        names = {p["id"]: _words(term_name(p)) for p in shelf}
        common = {w for w in set().union(*names.values())
                  if sum(w in n for n in names.values()) > max(3, 0.3 * len(shelf))} if shelf else set()
        telling = _words(words) - common
        same_character = {p["id"] for p in alike}
        mine = [int(p[:64], 16) for p in (loaded[0]["prints"] if loaded else [])]
        main = {ref["id"]: whole for whole, _, ref in self.store.entries if ref["photo"] == 0}

        def shared_words(product):
            return sum(1 for w in telling if any(_alike_word(w, other) for other in names[product["id"]] - common))

        def apart(product):
            theirs = main.get(str(product["id"]))
            return min(((m ^ theirs).bit_count() for m in mine), default=photos.BITS) if theirs is not None else photos.BITS

        ranked = sorted(((product["id"] not in same_character, -shared_words(product), apart(product), n, product)
                         for n, product in enumerate(shelf)), key=lambda item: item[:4])
        pictured = []
        for other_character, words_shared, _, _, product in ranked[:most]:
            if other_character and not words_shared:
                break
            images = product.get("images") or []
            picture = photos.store_photo(images[0]["src"]) if images else None
            if picture is not None:
                pictured.append((product, picture))
        return len(alike), page, pictured

    # --- what the store already has that is like this ---------------------
    def alike(self, category_paths, character):
        """Store products with this character in one of these categories, and a link to see them."""
        if not (self.catalog and category_paths and character):
            return [], ""
        tag = self.catalog.tag_terms.get(tag_key(character))
        cat_ids = [self.catalog.all_paths[p] for p in category_paths if p in self.catalog.all_paths]
        first = self.catalog.category_terms.get(cat_ids[0]) if cat_ids else None
        if not (tag and first):
            return [], ""
        found = [p for p in self.products
                 if any(c.get("id") in cat_ids for c in p.get("categories") or [])
                 and any(t.get("id") == tag["id"] for t in p.get("tags") or [])]
        query = urlencode({"post_type": "product", "product_cat": first["slug"], "product_tag": tag["slug"]})
        return found, f"{self.store_url}/?{query}"


def note_review(sheet, log=print):
    """Keep History in step with Review. Returns the lines it added.

    - Every product in Review gets a SUGGESTED line with its photos and their fingerprints, if
      it has none yet. From then on the product is remembered even if its row is deleted.
    - Rows ticked Reject leave Review and get a REJECTED line."""
    suggested = {h["Product ID"].lstrip("'") for h in sheet.history() if h["Event"] == "SUGGESTED"}
    missing = []
    for _, r in sheet.rows():
        pid = r["Product ID"].lstrip("'")
        if not pid or pid in suggested:
            continue
        try:
            data = json.loads(r["Data"])
        except ValueError:
            data = {}
        missing.append(history_line("SUGGESTED", pid, r["Title"], data.get("photos") or photos_of(data.get("gallery") or []),
                                    data.get("mpn") or ""))
    rejected = [history_line("REJECTED", r["Product ID"].lstrip("'"), r["Title"], code=row_code(r))
                for r in sheet.take_rejected()]
    if missing or rejected:
        sheet.add_history(missing + rejected)
    if missing:
        log(f"History: noted {len(missing)} products from Review that weren't in it yet")
    if rejected:
        sheet.log("review", f"{len(rejected)} rejected products moved out of Review. They won't be suggested again.")
    return missing + rejected


def history_line(event, pid, title, pictures=(), code=""):
    """pictures: [[photo address, its fingerprints], ...]. code: the product's own code (one per design)."""
    return {"Event": event, "Product ID": pid, "Title": str(title).lstrip("'"),
            "Photo fingerprints": "|".join(marks for _, marks in pictures),
            "Photos": " ".join(url for url, _ in pictures), "Code": code}


def row_code(row):
    """The code saved with a Review row ('' for rows made before codes existed)."""
    try:
        return json.loads(row.get("Data") or "{}").get("mpn") or ""
    except ValueError:
        return ""


def photos_of(urls):
    """[[address, fingerprints], ...] for the first photos at these addresses."""
    out = []
    for url in urls[:PER_FIND]:
        img = photos.download(url)
        if img is not None:
            out.append([url, " ".join(photos.fingerprints(img))])
    return out


def _words(text):
    """The words of a name that could tell products apart."""
    import re
    return {w for w in re.findall(r"[a-z0-9]+", str(text).lower()) if len(w) >= 4 and not w.isdigit()}


def _alike_word(a, b):
    """'spider' and 'spiderman' are the same word for this purpose; 'iron' and 'ironing' are too short to say."""
    return a == b or (min(len(a), len(b)) >= 5 and (a.startswith(b) or b.startswith(a)))
