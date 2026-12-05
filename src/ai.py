"""Claude does two jobs per product.

1. inspect_photos: a small, cheap vision model looks at every photo, drops
   watermarked ones, scores how well the product fits the store, and picks its
   categories and tags (universe, team, famous characters).
2. write_seo: a stronger model writes the SEO copy, only for products that
   passed step 1.
"""
import base64
import io
import json
import re
import time

import requests

from . import photos
from .catalog import canonical_tags, match_categories, one_per_branch, tag_key

API = "https://api.anthropic.com/v1/messages"
# USD per million tokens (input, output). Only used for the cost line in the log.
PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.00, 10.00)}
USAGE = {}
BANNED = re.compile(r"\b(officially\s+licensed|official(ly)?|licensed|authentic|aliexpress)\b", re.I)
ALLOWED_TAGS = {"p", "ul", "ol", "li", "h3", "strong", "em", "br"}

VISION_PROMPT = """You inspect AliExpress product photos for an online store.

STORE: {store}

SUPPLIER TITLE: {title}
VARIANTS: {variants}
OUR PRICE: ${price}

STORE CATEGORIES (copy a whole line exactly):
{categories}

TAGS THE STORE ALREADY USES (reuse the exact spelling whenever one applies):
{store_tags}

{theme_note}{design_note}The product photos follow, numbered. Judge each photo:
- "clean": a plain product photo. A design printed ON the product is fine.
- "watermark": a store name, URL, logo, QR code or contact detail added on top of the photo, or a
  seller's own brand shown on packaging, tags or labels (nothing may point back to the supplier)
- "text_overlay": sales text, badges, arrows or callouts added to the photo
- "size_chart": a size or measurement chart
- "collage": several unrelated shots or a mosaic
- "not_product": doesn't show this product
- "other_design": shows only a different design of this product (judge only when a design is named above)

Reply with JSON only, no other text:
{{
 "fit_score": 0-10 (how well it suits this store and would sell there),
 "fit_reason": "one short sentence",
 "brand_risk": "low | medium | high (does it use a famous brand or character, which may need a licence?)",
 "categories": ["the one line from the category list whose name describes THIS kind of product, as specific as possible (a mask goes in a mask category, not a costume-set one; a pin in a pin category, not keychains). For an adult item that suits anyone, give its Men line and its Women line; add a Kids line only if it is also made for children. [] if no line names this kind of product"],
 "category_fit": "good (a listed line names this kind of product) | none (no line does)",
 "suggested_category": "when category_fit is none: the new category the store should create, as 'Parent > Child' using an existing parent when one suits, for example 'Accessories > Masks'; otherwise \"\"",
 "on_theme": "true | false: only when a THEME is given above, does the product clearly feature one of its characters, teams or its film? Otherwise true",
 "theme_reason": "one short sentence when on_theme is false, else \"\"",
 "theme_evidence": "when on_theme is true: exactly what on the product shows the theme (for example 'Doctor Doom mask printed on the front'); else \"\"",
 "universes": ["each franchise it belongs to: MARVEL, DC, or another one by name (for example Star Wars). Both, when it mixes characters from both. [] if none"],
 "teams": ["up to 2 franchise teams its characters are best known for, that have comics, films or series of their own, for example Avengers, Justice League, X-MEN, Guardians Of The Galaxy, Suicide Squad. Not a band or group that only exists inside one film or show. [] if none"],
 "characters": ["each character shown or named, by the name fans use, for example Spiderman, Iron Man, Harley Quinn. A character's emblem or costume counts. Only characters you are sure of. [] if none"],
 "famous_characters": ["the characters from your list above that are famous in their own right: they have their own comics, films, TV series or games, or shoppers search for them by name alone (Spiderman, Batman, Thor, Hulk, Cyclops, Ant-Man, Winter Soldier, Venom, Harley Quinn). NOT characters who only exist inside one show, film or game (Eleven from Stranger Things, a single Minion like Stuart, Rumi from KPop Demon Hunters): those get the show or film tag instead. [] if none"],
 "extra_tags": ["up to 3 more tags shoppers browse by, only when they clearly apply: the film or series it comes from, a standout feature (Glow in the Dark, LED Mask), a theme or occasion (Villain, Cosplay, Halloween). Never the product type, colour, size or material"],
 "product_type": "plain 2-5 word name of what this is, for example 'pullover hoodie'",
 "visible_facts": ["up to 6 short facts you can see: colours, the print or design, shape, closures, what is included"],
 "images": [{{"n": 1, "verdict": "clean", "shows": "at most 15 words: the view, colour or detail this photo shows"}}]
}}"""

COPY_PROMPT = """You write SEO product copy for an online store. The goal is to rank in Google and read well to shoppers.

STORE: {store}

PRODUCT TYPE: {product_type}
SUPPLIER TITLE (messy; use it for facts only): {title}
VARIANTS: {variants}
SUPPLIER SPECS: {specs}
WHAT THE PHOTOS SHOW: {facts}
CHARACTERS SEEN IN THE PHOTOS: {characters}

PHOTOS TO CAPTION:
{photos}

RULES
- Use only facts given above. Never invent materials, sizes or features.
- When characters were seen in the photos, the title and SEO title name the main one the way fans search for it (for example "Spider-Man Keychain", not "Spider Keychain").
- The title starts with the character and the plain everyday name of the product type ("Spider-Man Cosplay Mask", "Doctor Doom Action Figure"), then 1-2 details that set this design apart (print, colour, size). Use the word shoppers use: a mask is a "mask", never a "head cover" or "headgear"; a figure is a "figure". At most 70 characters. No supplier phrases ("full head cover", "for fans", "hot sale", "gift for").
- Never write "official", "licensed" or "authentic". No shipping, delivery, price or discount claims. Never mention the supplier or marketplace.
- Natural American English. No ALL CAPS, no keyword stuffing, no seller jargon ("2026 new hot sale").
- Pick ONE focus keyword: the 2-4 word phrase a shopper would type into Google to find exactly this product. Use it in the title, SEO title, meta description, slug, first sentence of the description and the first photo caption. Elsewhere use natural variations.

Reply with JSON only, no other text:
{{
 "focus_keyword": "lowercase, 2-4 words",
 "title": "product name, 40-70 characters, Title Case: character + plain product type first, then 1-2 distinguishing details",
 "seo_title": "at most {title_max} characters, focus keyword near the start, no store name",
 "meta_description": "140-{meta_max} characters, contains the focus keyword once, one concrete detail, ends with a short call to action",
 "slug": "3-6 lowercase words joined by hyphens, contains the focus keyword",
 "short_description": "1-2 sentences, at most 220 characters, plain text",
 "description_html": "150-220 words: <p>opening paragraph</p><h3>Features</h3><ul>4-6 <li> items</ul><h3>Details</h3><ul><li> items, the same shopper-relevant specs as below</ul>. Only these tags: p, h3, ul, li, strong.",
 "specs": [{{"name": "Material", "value": "..."}}] (up to 6 specs a shopper cares about: material, size, dimensions, weight, colour, pattern, closure, fit, age group. Leave out brand, origin, model numbers, item type, condition, packaging, certifications, chemical or electrical notes, and anything valued "none" or "no"),
 "alts": {{"1": "caption for photo 1, at most 110 characters"}} (one entry per photo listed above)
}}"""


def load_photos(urls, max_side=1000):
    """Download each photo once: a small copy for the AI to look at, and fingerprints
    for the duplicate check."""
    out = []
    for url in urls:
        img = photos.download(url)
        if img is None:
            continue
        out.append({"url": url, "prints": photos.fingerprints(img), "tiny": photos.tiny(img),
                    "media": "image/jpeg", "data": _jpeg(img, max_side), "size": img.size})
    return out


def _jpeg(img, max_side):
    img = img.copy()
    img.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode()


def _no_thinking(model):
    """These models think before answering by default, which is billed as output.
    The copy step doesn't need it; this is the documented way to turn it off."""
    if model.startswith("claude-sonnet-5-5"):
        return {"type": "between_tools"}
    if model.startswith("claude-haiku-5-5"):
        return {"type": "disabled"}
    return None


def _call(api_key, model, content, max_tokens=6000, think=True):
    body = {"model": model, "max_tokens": max_tokens, "messages": [{"role": "user", "content": content}]}
    if not think and _no_thinking(model):
        body["thinking"] = _no_thinking(model)
    headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
    for attempt in range(4):
        r = requests.post(API, timeout=240, headers=headers, json=body)
        if r.status_code in (429, 500, 502, 503, 529) and attempt < 3:
            time.sleep(10 * (attempt + 1))
            continue
        if r.status_code == 400 and "thinking" in body and "thinking" in r.text:
            body.pop("thinking")  # this model doesn't accept the setting; use its default
            continue
        break
    if r.status_code != 200:
        raise RuntimeError(f"AI request failed ({r.status_code}): {r.text[:300]}")
    data = r.json()
    used = USAGE.setdefault(model, {"input": 0, "output": 0, "calls": 0})
    used["input"] += data.get("usage", {}).get("input_tokens", 0)
    used["output"] += data.get("usage", {}).get("output_tokens", 0)
    used["calls"] += 1
    text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    kinds = ",".join(sorted({b.get("type", "?") for b in data.get("content", [])}))
    usage = data.get("usage", {})
    print(f"  ai {model}: in={usage.get('input_tokens')} out={usage.get('output_tokens')} "
          f"stop={data.get('stop_reason')} blocks={kinds}")
    if "{" not in text:
        raise RuntimeError(f"AI reply had no JSON (stop={data.get('stop_reason')}): {text[:160]!r}")
    return text


def cost_usd():
    total = 0.0
    for model, used in USAGE.items():
        price_in, price_out = PRICES.get(model, (0, 0))
        total += used["input"] / 1e6 * price_in + used["output"] / 1e6 * price_out
    return total


def _parse_json(text):
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    start, end = text.find("{"), text.rfind("}")
    return json.loads(text[start:end + 1])


def _ask_json(api_key, model, content, **kwargs):
    """Ask, and if the reply isn't valid JSON, ask once more."""
    try:
        return _parse_json(_call(api_key, model, content, **kwargs))
    except (ValueError, RuntimeError) as first:
        print(f"  ai reply unusable ({str(first)[:120]}); asking again")
        return _parse_json(_call(api_key, model, content, **kwargs))


def _scrub(text):
    return re.sub(r"[ \t]{2,}", " ", BANNED.sub("", str(text or ""))).strip()


def _trim(text, limit):
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit + 1]
    cut = cut[:cut.rfind(" ")] if " " in cut else text[:limit]
    return cut.rstrip(" ,;:-|")


def slugify(text, limit=60):
    s = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")
    if len(s) > limit:
        s = s[:limit].rsplit("-", 1)[0]
    return s


def _clean_html(html):
    html = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", "", str(html or ""))

    def keep(m):
        tag = m.group(2).lower()
        return f"<{m.group(1)}{tag}>" if tag in ALLOWED_TAGS else ""

    return re.sub(r"<\s*(/?)\s*([a-zA-Z0-9]+)[^>]*>", keep, html).strip()


def _store(cfg):
    return " ".join(cfg["store"]["description"].split())


# --- Step 1: photos and fit -------------------------------------------------

def _strings(value, limit):
    value = [value] if isinstance(value, str) else (value if isinstance(value, list) else [])
    return [v for v in value if isinstance(v, str) and v.strip()][:limit]


def _truthy(value):
    return str(value).strip().lower() not in ("false", "no", "0", "none", "")


def normalize_vision(raw, sent, catalog, cfg):
    rules = cfg.get("tags") or {}
    picked = _strings(raw.get("categories"), 6) or _strings(raw.get("category"), 1)
    teams, characters = _strings(raw.get("teams"), 2), _strings(raw.get("characters"), 5)
    # Only famous characters get a tag of their own; the others are covered by their show's tag.
    famous = _strings(raw.get("famous_characters"), 5) if "famous_characters" in raw else characters
    famous = [c for c in famous if tag_key(c) in {tag_key(x) for x in characters}] or \
             ([] if "famous_characters" in raw else characters)
    # The universe and team tags the store itself puts on products with these characters.
    learned = [t for name in famous + teams for t in catalog.companions.get(tag_key(name), [])]
    tags = (_strings(raw.get("universes") or raw.get("universe"), 2) + teams + learned + famous
            + _strings(raw.get("extra_tags"), 3) + list(rules.get("always") or []))
    verdicts, shows = {}, {}
    for item in raw.get("images", []):
        if isinstance(item, dict) and str(item.get("n", "")).isdigit():
            n = int(item["n"])
            verdicts[n] = str(item.get("verdict", "")).lower()
            if n in sent:
                shows[sent[n]] = _trim(item.get("shows"), 120)
    clean = [url for n, url in sent.items() if verdicts.get(n) == "clean"]
    return {
        "fit_score": float(raw.get("fit_score") or 0),
        "fit_reason": _trim(raw.get("fit_reason"), 200),
        "brand_risk": _trim(raw.get("brand_risk"), 10).lower(),
        "categories": one_per_branch(match_categories(picked, catalog.paths, 6))[
            : (cfg.get("categories") or {}).get("max_per_product", 3)],
        "tags": canonical_tags(tags, catalog.tags, rules.get("max", 10), rules.get("never") or []),
        "characters": canonical_tags(characters, catalog.tags, 5, rules.get("never") or []),
        "product_type": _trim(raw.get("product_type"), 60),
        "visible_facts": [_trim(f, 120) for f in raw.get("visible_facts", []) if isinstance(f, str)][:6],
        "clean_images": clean,
        "shows": {u: shows.get(u, "") for u in clean},
        "photos_checked": len(sent),
        "category_fit": "none" if str(raw.get("category_fit", "")).lower().startswith("none") or not picked else "good",
        "suggested_category": _trim(raw.get("suggested_category"), 80),
        "on_theme": _truthy(raw.get("on_theme", True)),
        "theme_reason": _trim(raw.get("theme_reason"), 160),
        "theme_evidence": _trim(raw.get("theme_evidence"), 160),
        "raw_characters": _strings(raw.get("characters"), 8),
    }


def theme_note(theme):
    if not theme:
        return ""
    strict = (" Be strict: other characters who merely appear in the same film or comics do NOT qualify on "
              "their own; the product must itself show or name one of the above." if theme.get("strict") else "")
    if theme.get("exclusive"):
        strict += (" The product must show ONLY these: if any other superhero or character from outside this list is "
                   "also on it (a team print, a crossover, an Avengers group), it is off theme. List every character "
                   "you can see in \"characters\".")
    return (f"THEME OF THIS SEARCH: {theme['name']}. It covers: {', '.join(theme['characters'])}. "
            "A product is on theme only if its design clearly shows or names one of these." + strict +
            " Generic, unrelated or other-franchise merchandise is off theme.\n\n")


def inspect_photos(api_key, cfg, title, variants, price, catalog, loaded, design=None, theme=None):
    """loaded: the photos from load_photos(). design: when the listing was split, the one design
    this product is; photos of the other designs are then left out."""
    note = ""
    if design:
        note = (f"THIS PRODUCT IS ONLY ONE DESIGN FROM THE LISTING: {design['name']} "
                f"(option {design['attribute']}: {', '.join(design['values'])}). Judge fit, categories, tags and "
                "characters for this design alone. A photo showing only other designs is \"other_design\"; "
                "a photo showing several designs side by side is \"collage\".\n\n")
    content = [{"type": "text", "text": VISION_PROMPT.format(
        design_note=note, theme_note=theme_note(theme),
        store=_store(cfg), title=title, variants=variants or "none", price=price,
        categories="\n".join(catalog.paths) or "(none)",
        store_tags=", ".join(catalog.tags_in_use[:150]) or "(none yet)",
    )}]
    sent = {}
    for n, photo in enumerate(loaded, start=1):
        sent[n] = photo["url"]
        content.append({"type": "text", "text": f"Photo {n}:"})
        content.append({"type": "image", "source": {"type": "base64", "media_type": photo["media"], "data": photo["data"]}})
    raw = _ask_json(api_key, cfg["ai"]["vision_model"], content)
    return normalize_vision(raw, sent, catalog, cfg)


# --- Several designs in one listing? -----------------------------------------

DESIGN_PROMPT = """An AliExpress listing offers several options. The store lists each different DESIGN as its
own product. Sizes, and colours of the same design, stay as options of one product.

SUPPLIER TITLE: {title}
OPTIONS:
{options}

Photos of the options follow, each labelled with the option value it shows.

A different design means a different print, graphic, character, pattern or shape. The same design
in another colour, size, pack size or material is NOT a different design. Judge options without a
photo by their names; if you can't tell, treat them as the same design.

Reply with JSON only, no other text:
{{"design_option": "the option name, exactly as written above, whose values are different designs, or \"\" if every value shows the same design",
 "designs": [{{"name": "2 to 6 words naming the design, for example Spider-Man mask print", "values": ["the option values, exactly as written, that show this design"]}}]}}"""

SIZE_LIKE = ("size", "length", "height", "width", "quantity", "qty", "pcs", "ships from", "plug", "voltage")


def normalize_designs(raw, options):
    """(option name, [{"name", "values"}]) or (None, []) when the listing is one design."""
    name = raw.get("design_option")
    if not isinstance(name, str) or name not in options:
        return None, []
    values = options[name]
    groups, used = [], set()
    for item in raw.get("designs") or []:
        if not isinstance(item, dict):
            continue
        picked = [v for v in _strings(item.get("values"), 100) if v in values and v not in used]
        if picked:
            used.update(picked)
            groups.append({"name": _trim(item.get("name"), 60) or picked[0], "values": picked})
    groups += [{"name": v, "values": [v]} for v in values if v not in used]
    return (name, groups) if len(groups) >= 2 else (None, [])


def find_designs(api_key, cfg, title, skus, most_photos=20):
    """Does this listing hold several designs? Returns (option name, groups) or (None, []).
    The AI is only asked when some non-size option has two or more values."""
    options, images = {}, {}
    for s in skus:
        for p in s["props"]:
            options.setdefault(p["name"], [])
            if p["value"] not in options[p["name"]]:
                options[p["name"]].append(p["value"])
            if p.get("image"):
                images.setdefault((p["name"], p["value"]), p["image"])
    if not any(len(v) >= 2 and not any(w in n.lower() for w in SIZE_LIKE) for n, v in options.items()):
        return None, []
    listing = "\n".join(f"- {n}: " + " | ".join(v) for n, v in options.items())
    content = [{"type": "text", "text": DESIGN_PROMPT.format(title=title, options=listing)}]
    shown = list(images.items())[:most_photos]
    loaded = {photo["url"]: photo for photo in load_photos(list(dict.fromkeys(u for _, u in shown)), max_side=320)}
    for (name, value), url in shown:
        photo = loaded.get(url)
        if not photo:
            continue
        content.append({"type": "text", "text": f"{name}: {value}"})
        content.append({"type": "image", "source": {"type": "base64", "media_type": photo["media"], "data": photo["data"]}})
    return normalize_designs(_ask_json(api_key, cfg["ai"]["vision_model"], content, max_tokens=3000), options)


# --- Is it an item the store already sells, under other photos? -------------

SAME_ITEM_PROMPT = """A store is deciding whether to add a new product.

Photos A and B show the NEW product: {title}
Photos 1 to {count} each show a product the store ALREADY sells:
{names}

Is the new product the same item as one of them? "The same item" means the same design of the
same kind of thing: a shopper would call it the same product. Another photo angle, background,
colour option, size or pack size does not make it a different item. The same character on a
different design does make it a different item.

Reply with JSON only, no other text:
{{"same_as": the number of the matching photo, or 0 if none, "sure": true or false, "why": "at most 12 words"}}"""


def same_item(api_key, cfg, title, loaded, store_products):
    """Compare a find with store products that share its character and category.

    loaded: the find's photos from load_photos(). store_products: [(name, picture)], a dozen at most.
    Returns (position in store_products or None, sure, why)."""
    if not (loaded and store_products):
        return None, False, ""
    content = [{"type": "text", "text": SAME_ITEM_PROMPT.format(
        title=title, count=len(store_products),
        names="\n".join(f"{n}. {name}" for n, (name, _) in enumerate(store_products, start=1)))}]
    for label, photo in zip("AB", loaded[:2]):
        content.append({"type": "text", "text": f"Photo {label} (new product):"})
        content.append({"type": "image", "source": {"type": "base64", "media_type": photo["media"], "data": photo["data"]}})
    for n, (_, picture) in enumerate(store_products, start=1):
        content.append({"type": "text", "text": f"Photo {n} (already in the store):"})
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": _jpeg(picture, 400)}})
    raw = _ask_json(api_key, cfg["ai"]["vision_model"], content, max_tokens=3000)
    try:
        number = int(raw.get("same_as") or 0)
    except (TypeError, ValueError):
        number = 0
    if not 1 <= number <= len(store_products):
        return None, False, _trim(raw.get("why"), 100)
    return number - 1, raw.get("sure") is True, _trim(raw.get("why"), 100)


# --- Step 2: SEO copy -------------------------------------------------------

def normalize_copy(raw, title, photos, seo_cfg):
    new_title = _trim(_scrub(raw.get("title")) or title, 80)
    keyword = _trim(raw.get("focus_keyword"), 60).lower()
    raw_alts = raw.get("alts") if isinstance(raw.get("alts"), dict) else {}
    alts = {}
    for i, url in enumerate(photos, start=1):
        alts[url] = _trim(_scrub(raw_alts.get(str(i))), 125) or new_title
    return {
        "focus_keyword": keyword,
        "title": new_title,
        "seo_title": _trim(_scrub(raw.get("seo_title")) or new_title, seo_cfg["title_max"]),
        "meta_description": _trim(_scrub(raw.get("meta_description")), seo_cfg["meta_description_max"]),
        "slug": slugify(raw.get("slug") or keyword or new_title),
        "short_description": _trim(_scrub(raw.get("short_description")), 300),
        "description_html": re.sub(r"<(p|li|h3)>\s+", r"<\1>", _scrub(_clean_html(raw.get("description_html")))),
        "specs": [
            {"name": _trim(s.get("name"), 40), "value": _trim(_scrub(s.get("value")), 120)}
            for s in raw.get("specs", []) if isinstance(s, dict) and s.get("name") and s.get("value")
        ][:8],
        "alts": alts,
    }


def write_seo(api_key, cfg, title, variants, specs, vision, photos):
    """photos: the clean photo URLs in the order they will appear in the store."""
    seo_cfg = cfg["seo"]
    listing = "\n".join(f"{i}: {vision['shows'].get(u) or 'product photo'}" for i, u in enumerate(photos, start=1))
    prompt = COPY_PROMPT.format(
        store=_store(cfg), product_type=vision["product_type"] or "product", title=title,
        variants=variants or "none", specs="; ".join(f"{n}: {v}" for n, v in specs) or "none",
        facts="; ".join(vision["visible_facts"]) or "none", photos=listing or "none",
        characters=", ".join(vision.get("characters") or []) or "none recognised",
        title_max=seo_cfg["title_max"], meta_max=seo_cfg["meta_description_max"],
    )
    raw = _ask_json(api_key, cfg["ai"]["copy_model"], [{"type": "text", "text": prompt}], think=False)
    return normalize_copy(raw, title, photos, seo_cfg)
