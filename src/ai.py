"""Fit scoring, copywriting and watermark check with Claude (vision)."""
import base64
import json
import re

import requests

API = "https://api.anthropic.com/v1/messages"
OK_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
EXT_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp", ".gif": "image/gif"}

PROMPT = """You review AliExpress products for an online store.

STORE: {store}

PRODUCT TITLE (supplier's): {title}
VARIANTS: {variants}
OUR PRICE: ${price}

STORE CATEGORIES (choose one exactly as written, or "" if none fits):
{categories}

The product photos follow, numbered. Judge each photo:
- "clean": a plain product photo. A design printed ON the product is fine.
- "watermark": a store name, URL or logo added on top of the photo
- "text_overlay": sales text, badges, arrows or callouts added to the photo
- "size_chart": a size or measurement chart
- "collage": several unrelated shots or a mosaic
- "not_product": doesn't show this product

Reply with JSON only, no other text:
{{
 "fit_score": 0-10 (how well it suits this store and would sell there),
 "fit_reason": "one short sentence",
 "title": "clear product title, max 70 characters, no ALL CAPS, no seller jargon. Never add 'official' or 'licensed'.",
 "description_html": "<ul> with 3-5 <li> facts taken only from the information above. No shipping times, no claims you can't see.</ul>",
 "category": "one category from the list, or empty",
 "brand_risk": "low | medium | high (does it use a famous brand or character, which may need a licence?)",
 "images": [{{"n": 1, "verdict": "clean"}}]
}}"""


def _fetch(url):
    try:
        r = requests.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
    except requests.RequestException:
        return None
    if len(r.content) > 4_500_000:
        return None
    ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
    if ctype not in OK_TYPES:
        ext = re.search(r"\.(jpe?g|png|webp|gif)(?:$|\?|_)", url.lower())
        ctype = EXT_TYPES.get("." + ext.group(1)) if ext else None
    if ctype not in OK_TYPES:
        return None
    return ctype, base64.b64encode(r.content).decode()


def _parse_json(text):
    text = text.strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    start, end = text.find("{"), text.rfind("}")
    return json.loads(text[start:end + 1])


def review(api_key, model, store_description, title, variants, price, categories, image_urls):
    content = [{"type": "text", "text": PROMPT.format(
        store=" ".join(store_description.split()), title=title, variants=variants or "none",
        price=price, categories="\n".join(f"- {c}" for c in categories) or "(none)",
    )}]
    sent = {}
    for url in image_urls:
        img = _fetch(url)
        if not img:
            continue
        n = len(sent) + 1
        sent[n] = url
        content.append({"type": "text", "text": f"Photo {n}:"})
        content.append({"type": "image", "source": {"type": "base64", "media_type": img[0], "data": img[1]}})

    r = requests.post(API, timeout=180, headers={
        "x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json",
    }, json={"model": model, "max_tokens": 1500, "messages": [{"role": "user", "content": content}]})
    if r.status_code != 200:
        raise RuntimeError(f"AI request failed ({r.status_code}): {r.text[:300]}")
    text = "".join(b.get("text", "") for b in r.json().get("content", []))
    result = _parse_json(text)

    verdicts = {int(i.get("n", 0)): str(i.get("verdict", "")).lower() for i in result.get("images", []) if isinstance(i, dict)}
    result["clean_images"] = [url for n, url in sent.items() if verdicts.get(n) == "clean"]
    result["photos_checked"] = len(sent)
    result["fit_score"] = float(result.get("fit_score") or 0)
    if result.get("category") not in categories:
        result["category"] = ""
    return result
