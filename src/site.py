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

    def update(self, page_id, content, leave_elementor=False):
        body = {"content": content}
        if leave_elementor:      # tell Elementor to stop drawing the page, so the new text shows
            body["meta"] = {"_elementor_edit_mode": ""}
        return self._req("POST", f"pages/{page_id}", json=body)


OLD_PHRASES = ["Khatima", "+91", "5–10 working", "5-10 working", "as a gift", "mark it as", "30%", "[vc_",
               "support@realinfinitywar.com"]


def live_check(link, new_html):
    """Read the page as a shopper sees it: does it show the new text, and is the old text gone?"""
    r = requests.get(link, timeout=60, headers={"User-Agent": "Mozilla/5.0"})     # exactly as a visitor gets it
    shown = text_of(r.text)
    marker = text_of(new_html)[:60]
    left = [p for p in OLD_PHRASES if p in shown]
    return marker in shown, left


def text_of(rendered):
    plain = re.sub(r"<[^>]+>", " ", rendered or "")
    return " ".join(html.unescape(plain).split())


def clear_cache(site):
    """Empty WP Super Cache, so shoppers and Google get the new pages instead of saved old copies."""
    base = site.base.replace("/wp/v2", "")
    r = requests.post(f"{base}/wp-super-cache/v1/cache", auth=site.auth, json={"all": True}, timeout=60,
                      headers={"User-Agent": "realinfinitywar-product-sync"})
    print(f"CACHE: clear asked, answer {r.status_code} {r.text[:150]}")


def main():
    cfg = load_config()
    site = Site(env("WC_URL"), cfg["site"]["wp_user"], env("WP_APP_PASSWORD"))
    action = env("SITE_ACTION", required=False) or "check"
    slugs = [s.strip() for s in (env("SITE_PAGES", required=False) or "").split(",") if s.strip()] or cfg["site"]["pages"]
    if action == "verify":
        clear_cache(site)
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
            site.update(page["id"], new.read_text(), leave_elementor=builder == "Elementor")
            print(f"  updated {slug} from site/pages/{slug}.html")
        if action in ("apply", "verify"):
            new = PAGES_DIR / f"{slug}.html"
            shows, left = live_check(page["link"], new.read_text() if new.exists() else "")
            print(f"  LIVE {slug}: new text showing: {shows}; old text still showing: {left or 'none'}")


if __name__ == "__main__":
    main()
