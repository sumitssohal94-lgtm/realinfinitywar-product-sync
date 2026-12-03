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


# Small, exact changes to longer pages (Terms, Privacy) that keep the rest of their text.
OPERATOR = ("RIW Inc., a Canadian corporation trading as Real Infinity War. "
            "Address: 210 Cameron Ave, North York, ON M2N 1E7, Canada. "
            'Email: <a href="mailto:realinfinitywar@gmail.com">realinfinitywar@gmail.com</a>')
AMEND = {
    "terms-of-service": [
        ("prepend", "<h3>Who we are</h3>\n<p>This website is operated by " + OPERATOR + "</p>\n"),
        ("regex", r"operated by Realinfinitywar\.com", "operated by RIW Inc., trading as Real Infinity War"),
        ("regex", r"operated by RIW, a business registered in Ontario, Canada,", "operated by RIW Inc., a Canadian corporation"),
        ("regex", r"operated by RIW, trading as", "operated by RIW Inc., trading as"),
        ("regex", r"To view our Privacy Policy\.?",
         'Please see our <a href="/customer-service/privacy-policy/">Privacy Policy</a>.'),
        ("regex", r"\s*\((?i:if applicable)\)", ""),
        ("append", "\n<h3>Governing law</h3>\n<p>These Terms are governed by the laws of the Province of Ontario "
                   "and the federal laws of Canada that apply there.</p>"),
    ],
    "privacy-policy": [
        ("regex", r"operated by RIW, trading as", "operated by RIW Inc., trading as"),
        ("prepend", "<p>This store is operated by RIW Inc., trading as Real Infinity War, 210 Cameron Ave, North York, "
                    "ON M2N 1E7, Canada. For privacy questions, email "
                    '<a href="mailto:realinfinitywar@gmail.com">realinfinitywar@gmail.com</a>.</p>\n'),
    ],
}


def amend(raw, rules):
    """Apply the changes; safe to run twice (a section already added isn't added again)."""
    out = raw.replace("support@realinfinitywar.com", "realinfinitywar@gmail.com")
    for kind, a, *b in rules:
        if kind == "prepend" and text_of(a)[:40] not in text_of(out):
            out = a + out
        elif kind == "append" and text_of(a)[:40] not in text_of(out):
            out = out + a
        elif kind == "regex":
            out = re.sub(a, b[0], out)
    return out


def footer(site):
    """Show where the footer's links and text live (widgets or menus)."""
    try:
        for w in site._req("GET", "widgets", params={"context": "edit", "per_page": 100}):
            raw = json.dumps(w.get("instance") or {}) + (w.get("rendered") or "")
            print(f"WIDGET {w['id']} type={w.get('id_base')} area={w.get('sidebar')} careers={'careers' in raw.lower()} "
                  f"| {text_of(w.get('rendered') or '')[:160]}")
    except RuntimeError as e:
        print(f"WIDGETS: {e}")
    try:
        for m in site._req("GET", "menus", params={"context": "edit", "per_page": 100}):
            items = site._req("GET", "menu-items", params={"menus": m["id"], "per_page": 100, "context": "edit"})
            print(f"MENU {m['id']} {m['name']!r} locations={m.get('locations')} items={len(items)} careers="
                  + str([i['id'] for i in items if 'careers' in (i.get('url') or '').lower()]))
    except RuntimeError as e:
        print(f"MENUS: {e}")


FOOTER_LINE = ("Real Infinity War is operated by RIW · 210 Cameron Ave, North York, ON M2N 1E7, Canada · "
               '<a href="mailto:realinfinitywar@gmail.com">realinfinitywar@gmail.com</a>')


def footer_fix(site):
    """Drop the Careers link from the footer's Company menu and add the 'operated by' line under the
    store name in the footer."""
    for m in site._req("GET", "menus", params={"context": "edit", "per_page": 100}):
        if m["name"] != "Company":
            continue
        for item in site._req("GET", "menu-items", params={"menus": m["id"], "per_page": 100, "context": "edit"}):
            title = text_of((item.get("title") or {}).get("rendered") or (item.get("title") or {}).get("raw") or "")
            if title.lower() == "careers":
                site._req("DELETE", f"menu-items/{item['id']}", params={"force": "true"})
                print(f"FOOTER: removed the Careers link from the {m['name']!r} menu")
    # The visible footer is an Elementor template (edited in the browser). The old widget footer
    # isn't shown, so it is left as it was: undo the line added there earlier, if it is there.
    widget = site._req("GET", "widgets/text-3", params={"context": "edit"})
    raw = dict((widget.get("instance") or {}).get("raw") or {})
    added = f"\n<p style=\"font-size:12px\">{FOOTER_LINE}</p>"
    if added in raw.get("text", ""):
        raw["text"] = raw["text"].replace(added, "")
        site._req("POST", "widgets/text-3", json={"instance": {"raw": raw}})
        print("FOOTER: removed the line added earlier to the hidden widget footer")
    clear_cache(site)
    r = requests.get(site.base.replace("/wp-json/wp/v2", "/"), timeout=60, headers={"User-Agent": "Mozilla/5.0"})
    shown = text_of(r.text)
    print(f"FOOTER LIVE: operated-by line showing: {'operated by RIW' in shown}; "
          f"careers link left: {'/company/careers' in r.text}; copyright: "
          f"{shown[shown.find('© 2026'):shown.find('© 2026') + 170] if '© 2026' in shown else 'not found'}")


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
    if action == "footer":
        return footer(site)
    if action == "footer-fix":
        return footer_fix(site)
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
        if action == "amend" and slug in AMEND:
            changed = amend(raw, AMEND[slug])
            if changed == raw:
                print(f"  {slug}: nothing to change")
                continue
            print(f"  OLD CONTENT OF {slug} (kept in WordPress revisions too):\n{raw}\n  END OLD CONTENT")
            site.update(page["id"], changed, leave_elementor=builder == "Elementor")
            shows, left = live_check(page["link"] + "?nocache=1", next(r[1] for r in AMEND[slug] if r[0] == "prepend"))
            print(f"  LIVE {slug}: new section showing: {shows}; old text still showing: {left or 'none'}")
        if action == "unpublish":
            site._req("POST", f"pages/{page['id']}", json={"status": "draft"})
            print(f"  {slug}: unpublished (now a draft; publish it again from Pages to undo)")
            for item in site._req("GET", "menu-items", params={"per_page": 100, "context": "edit"}):
                if item.get("url", "").rstrip("/").endswith(page["link"].rstrip("/").split("realinfinitywar.com")[-1]):
                    site._req("DELETE", f"menu-items/{item['id']}", params={"force": "true"})
                    print(f"  removed the menu link {item['title'].get('rendered', '')!r} (menu {item.get('menus')})")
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
