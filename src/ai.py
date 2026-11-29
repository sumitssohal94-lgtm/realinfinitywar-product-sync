"""Fit scoring, copywriting and watermark check with a vision AI model.

provider "gemini" (default) uses Google's free Gemini API tier;
provider "anthropic" uses the paid Claude API.
"""
import base64
import json
import re
import time

import requests

ANTHROPIC_API = "https://api.anthropic.com/v1/messages"
GEMINI_API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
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


def _call_anthropic(api_key, model, parts):
    content = []
    for kind, value in parts:
        if kind == "text":
            content.append({"type": "text", "text": value})
        else:
            content.append({"type": "image", "source": {"type": "base64", "media_type": value[0], "data": value[1]}})
    r = requests.post(ANTHROPIC_API, timeout=180, headers={
        "x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json",
    }, json={"model": model, "max_tokens": 1500, "messages": [{"role": "user", "content": content}]})
    if r.status_code != 200:
        raise RuntimeError(f"AI request failed ({r.status_code}): {r.text[:300]}")
    return "".join(b.get("text", "") for b in r.json().get("content", []))


def _call_gemini(api_key, model, parts):
    gparts = []
    for kind, value in parts:
        if kind == "text":
            gparts.append({"text": value})
        else:
            gparts.append({"inline_data": {"mime_type": value[0], "data": value[1]}})
    body = {"contents": [{"role": "user", "parts": gparts}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2}}
    for attempt in range(4):
        r = requests.post(GEMINI_API.format(model=model), timeout=180,
                          headers={"x-goog-api-key": api_key, "content-type": "application/json"}, json=body)
        if r.status_code == 429 and attempt < 3:  # free-tier per-minute limit
            time.sleep(30 * (attempt + 1))
            continue
        break
    if r.status_code != 200:
        raise RuntimeError(f"AI request failed ({r.status_code}): {r.text[:300]}")
    candidates = r.json().get("candidates") or []
    if not candidates:
        raise RuntimeError(f"AI returned no answer: {r.text[:300]}")
    return "".join(p.get("text", "") for p in candidates[0].get("content", {}).get("parts", []))


def review(provider, api_key, model, store_description, title, variants, price, categories, image_urls):
    parts = [("text", PROMPT.format(
        store=" ".join(store_description.split()), title=title, variants=variants or "none",
        price=price, categories="\n".join(f"- {c}" for c in categories) or "(none)",
    ))]
    sent = {}
    for url in image_urls:
        img = _fetch(url)
        if not img:
            continue
        n = len(sent) + 1
        sent[n] = url
        parts.append(("text", f"Photo {n}:"))
        parts.append(("image", img))

    call = _call_gemini if provider == "gemini" else _call_anthropic
    result = _parse_json(call(api_key, model, parts))

    verdicts = {int(i.get("n", 0)): str(i.get("verdict", "")).lower() for i in result.get("images", []) if isinstance(i, dict)}
    result["clean_images"] = [url for n, url in sent.items() if verdicts.get(n) == "clean"]
    result["photos_checked"] = len(sent)
    result["fit_score"] = float(result.get("fit_score") or 0)
    if result.get("category") not in categories:
        result["category"] = ""
    return result
