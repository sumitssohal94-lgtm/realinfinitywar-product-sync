"""Read and update your store's own pages (Contact, Shipping, Returns...) through WordPress.

Signs in with your WordPress username (config.yaml: site.wp_user) and the application password
kept in the WP_APP_PASSWORD secret. Before a page is changed, its current text is printed to
the job log, and WordPress keeps the old version under the page's Revisions, so every change
can be undone."""
import html
import json
import re
from pathlib import Path

import requests

from .util import env, load_config

PAGES_DIR = Path(__file__).resolve().parent.parent / "site" / "pages"


class Site:
    def __init__(self, url, user, password):
        self.base = url.rstrip("/") + "/wp-json/wp/v2"
        self.auth = (user, password.replace(" ", ""))

    def _req(self, method, path, **kwargs):
        r = requests.request(method, f"{self.base}/{path}", auth=self.auth, timeout=60,
                             headers={"User-Agent": "realinfinitywar-product-sync"}, **kwargs)
        if r.status_code >= 400:
            raise RuntimeError(f"{method} {path}: {r.status_code} {r.text[:300]}")
        return r.json()

    def page(self, slug):
        found = self._req("GET", "pages", params={"slug": slug, "context": "edit", "status": "publish,draft,private"})
        return found[0] if found else None

    def update(self, page_id, content):
        return self._req("POST", f"pages/{page_id}", json={"content": content})


def text_of(rendered):
    plain = re.sub(r"<[^>]+>", " ", rendered or "")
    return " ".join(html.unescape(plain).split())


def main():
    cfg = load_config()
    site = Site(env("WC_URL"), cfg["site"]["wp_user"], env("WP_APP_PASSWORD"))
    action = env("SITE_ACTION", required=False) or "check"
    slugs = [s.strip() for s in (env("SITE_PAGES", required=False) or "").split(",") if s.strip()] or cfg["site"]["pages"]
    for slug in slugs:
        page = site.page(slug)
        if not page:
            print(f"PAGE {slug}: not found")
            continue
        raw = page["content"]["raw"]
        builder = "WPBakery" if "[vc_" in raw else "Elementor" if "elementor" in json.dumps(page.get("meta", {})).lower() else "blocks/HTML"
        print(f"PAGE {slug}: id {page['id']}, {page['status']}, modified {page['modified']}, {builder}, "
              f"{len(raw)} chars | {text_of(page['content']['rendered'])[:400]}")
        if action == "apply":
            new = PAGES_DIR / f"{slug}.html"
            if not new.exists():
                print(f"  no new text in site/pages/{slug}.html: left as it is")
                continue
            print(f"  OLD CONTENT OF {slug} (kept in WordPress revisions too):\n{raw}\n  END OLD CONTENT")
            site.update(page["id"], new.read_text())
            print(f"  updated {slug} from site/pages/{slug}.html")


if __name__ == "__main__":
    main()
