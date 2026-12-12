"""WooCommerce REST API client."""
import socket
import threading
import time

import urllib3.util.connection as _conn

# GitHub's servers have no IPv6 route; the store now also has IPv6 addresses, so connect over IPv4 only.
_conn.allowed_gai_family = lambda: socket.AF_INET
from collections import Counter

import requests

from .catalog import tag_key


class WooError(RuntimeError):
    pass


class Woo:
    # The store's firewall (Wordfence) blocks a visitor that sends requests too fast, so every run
    # keeps at least this long between two requests to the store (about 150 a minute at most).
    GAP = 0.4
    _lock = threading.Lock()
    _last = 0.0

    @classmethod
    def _pace(cls):
        with cls._lock:
            wait = cls._last + cls.GAP - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            cls._last = time.monotonic()

    def __init__(self, store_url, key, secret):
        self.store_url = store_url.rstrip("/")
        self.base = self.store_url + "/wp-json/wc/v3/"
        self.key, self.secret = key, secret
        self.query_auth = False  # some hosts strip the auth header
        self._seo = None
        self._tags = None
        self._products = None

    def _req(self, method, path, params=None, json_body=None, timeout=60, retry=True):
        blocked_waits = [30, 60, 120, 240]     # the store's firewall (Wordfence) limits a busy visitor for a few minutes
        attempt = 0
        while attempt < 3:
            self._pace()
            p = dict(params or {})
            kwargs = {}
            if self.query_auth:
                p.update(consumer_key=self.key, consumer_secret=self.secret)
            else:
                kwargs["auth"] = (self.key, self.secret)
            try:
                r = requests.request(method, self.base + path, params=p, json=json_body, timeout=timeout,
                                     headers={"User-Agent": "realinfinitywar-product-sync"}, **kwargs)
            except requests.Timeout:
                if not retry or attempt == 2:
                    raise
                time.sleep(30 * (attempt + 1))      # a slow store usually recovers within a minute or two
                attempt += 1
                continue
            if r.status_code == 401 and not self.query_auth:
                self.query_auth = True
                continue
            if r.status_code == 503 and retry and blocked_waits and "access to this site has been limited" in r.text:
                wait = blocked_waits.pop(0)
                print(f"[woo] the store's firewall is limiting this server; waiting {wait}s")
                time.sleep(wait)
                continue
            if r.status_code >= 500 and retry and attempt < 2:
                time.sleep(3 * (attempt + 1))
                attempt += 1
                continue
            if r.status_code >= 400:
                try:
                    msg = r.json().get("message")
                except ValueError:
                    msg = r.text[:200]
                raise WooError(f"WooCommerce {r.status_code}: {msg}")
            return r.json()
        raise WooError("WooCommerce: gave up after retries")

    def categories(self):
        cats, page = [], 1
        while True:
            batch = self._req("GET", "products/categories", params={"per_page": 100, "page": page})
            cats.extend(batch)
            if len(batch) < 100:
                return cats
            page += 1

    def tags(self):
        """All product tags, most used first."""
        tags, page = [], 1
        while True:
            batch = self._req("GET", "products/tags", params={"per_page": 100, "page": page, "orderby": "count", "order": "desc"})
            tags.extend(batch)
            if len(batch) < 100 or page >= 10:
                return tags
            page += 1

    def all_products(self, max_pages=60):
        """Every product in the store, with just the fields the tag and duplicate checks need.
        Read once per run."""
        if self._products is None:
            found = []
            for page in range(1, max_pages + 1):
                batch = self._req("GET", "products", params={
                    "per_page": 100, "page": page, "_fields": "id,name,permalink,status,sku,tags,categories,images"})
                found.extend(batch)
                if len(batch) < 100:
                    break
            self._products = found
        return self._products

    def tag_habits(self):
        """How the store's own products combine tags: (products per tag, products per pair of tags)."""
        totals, pairs = Counter(), Counter()
        for product in self.all_products():
            names = sorted({t["name"] for t in product.get("tags") or []})
            totals.update(names)
            pairs.update((a, b) for a in names for b in names if a != b)
        return totals, pairs

    def currency(self):
        return self._req("GET", "data/currencies/current").get("code", "")

    def price_points(self, max_pages=40):
        """Prices of the published products, grouped by category ID. Used to compare pricing rules
        with what the store charges today."""
        by_category = {}
        for page in range(1, max_pages + 1):
            batch = self._req("GET", "products", params={"per_page": 100, "page": page, "status": "publish",
                                                         "_fields": "id,price,categories"})
            for product in batch:
                try:
                    price = float(product.get("price") or 0)
                except ValueError:
                    continue
                if price > 0:
                    for c in product.get("categories") or []:
                        by_category.setdefault(c["id"], []).append(price)
            if len(batch) < 100:
                break
        return by_category

    def seo_plugin(self):
        """Which SEO plugin the store runs: yoast, rankmath, seopress, aioseo or none."""
        if self._seo is None:
            try:
                r = requests.get(self.store_url + "/wp-json/", timeout=30,
                                 headers={"User-Agent": "realinfinitywar-product-sync"})
                spaces = r.json().get("namespaces", [])
            except Exception:
                spaces = []
            known = (("yoast/", "yoast"), ("rankmath/", "rankmath"), ("seopress/", "seopress"), ("aioseo/", "aioseo"))
            self._seo = next((name for prefix, name in known if any(s.startswith(prefix) for s in spaces)), "none")
        return self._seo

    def tag_ids(self, names):
        """Product tag IDs for these names. A tag the store already has is reused whatever
        its spelling ("Spider-Man" finds "Spiderman"); only truly new tags are created."""
        if self._tags is None:
            self._tags = {}
            for t in self.tags():                       # most used first, so the main spelling wins
                self._tags.setdefault(tag_key(t["name"]), t["id"])
        ids = []
        for name in names:
            key = tag_key(name)
            if not key:
                continue
            if key not in self._tags:
                try:
                    self._tags[key] = self._req("POST", "products/tags", json_body={"name": name}, retry=False)["id"]
                except WooError:  # usually: the tag already exists
                    found = self._req("GET", "products/tags", params={"search": name, "per_page": 50})
                    match = next((t["id"] for t in found if tag_key(t["name"]) == key), None)
                    if match is None:
                        continue
                    self._tags[key] = match
            if self._tags[key] not in ids:
                ids.append(self._tags[key])
        return ids

    def find_by_sku(self, sku):
        found = self._req("GET", "products", params={"sku": sku, "status": "any"})
        return found[0] if found else None

    def create_product(self, payload):
        # Not retried: a retry could create a duplicate. On timeout, look it up by SKU.
        try:
            return self._req("POST", "products", json_body=payload, timeout=300, retry=False)
        except requests.Timeout:
            time.sleep(10)
            existing = self.find_by_sku(payload["sku"])
            if existing:
                return existing
            raise WooError("WooCommerce timed out creating the product")

    def create_variations(self, product_id, variations):
        for i in range(0, len(variations), 50):
            result = self._req("POST", f"products/{product_id}/variations/batch",
                               json_body={"create": variations[i:i + 50]}, timeout=300, retry=False)
            errors = [v["error"]["message"] for v in result.get("create", []) if v.get("error")]
            if errors:
                raise WooError("variant error: " + "; ".join(errors[:3]))

    def delete_product(self, product_id):
        return self._req("DELETE", f"products/{product_id}", params={"force": "true"})

    def admin_link(self, product_id):
        return f"{self.store_url}/wp-admin/post.php?post={product_id}&action=edit"
