"""WooCommerce REST API client."""
import time

import requests


class WooError(RuntimeError):
    pass


class Woo:
    def __init__(self, store_url, key, secret):
        self.store_url = store_url.rstrip("/")
        self.base = self.store_url + "/wp-json/wc/v3/"
        self.key, self.secret = key, secret
        self.query_auth = False  # some hosts strip the auth header

    def _req(self, method, path, params=None, json_body=None, timeout=60, retry=True):
        for attempt in range(3):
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
                time.sleep(3)
                continue
            if r.status_code == 401 and not self.query_auth:
                self.query_auth = True
                continue
            if r.status_code >= 500 and retry and attempt < 2:
                time.sleep(3 * (attempt + 1))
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
