"""Customer-ready options: real colour names, readable sizes, a photo per colour, one price per
colour, and a size chart.

AliExpress sellers label options with their own codes ("wy41533", "A", "7", "hei bai niao") and
sizes with bare numbers ("120" = a child's height in cm). Everything here turns those into what a
shopper understands, and is used both when a product is uploaded and by the repair tool."""
import html
import json
import re

from . import ai

# ---------- sizes ----------

SIZE_NAME = re.compile(r"\bsize\b|^kid ?size$|^height$|shoe size|^szie", re.I)
LETTERS = ["XXXS", "XXS", "XS", "S", "M", "L", "XL", "XXL", "XXXL", "4XL", "5XL", "6XL"]
LETTER_ALIASES = {"2XL": "XXL", "3XL": "XXXL", "XXXXL": "4XL", "XXXXXL": "5XL"}
# Chinese children's sizes are the child's height in cm. Age is the usual guide.
KIDS_AGE = [(80, "9-12 M"), (90, "1-2 Y"), (100, "3-4 Y"), (110, "4-5 Y"), (120, "5-6 Y"), (130, "7-8 Y"),
            (140, "9-10 Y"), (150, "11-12 Y"), (160, "13-14 Y")]
CJK = re.compile(r"[　-鿿＀-￯]+")
NOT_A_SIZE = re.compile(r"^(in stock|with box|no box|stock|default|as picture|as shown)$", re.I)


NOT_SIZE_NAME = re.compile(r"pack|quantity|qty|pcs|pieces|\bset\b|count", re.I)


def is_size_attr(name, values=()):
    if NOT_SIZE_NAME.search(name or ""):
        return False
    if SIZE_NAME.search(name or ""):
        return True
    return bool(values) and all(re.fullmatch(r"(xxx?s|xs|s|m|l|xl|xxl|xxxl|\d?xl)", v.strip(), re.I) for v in values)


def _age_for(cm):
    best = min(KIDS_AGE, key=lambda a: abs(a[0] - cm))
    return best[1] if abs(best[0] - cm) <= 6 else None


def size_label(value):
    """'150 80A' -> '150 cm (11-12 Y)'; 'Kids 130cm' -> '130 cm (7-8 Y)'; '3T（户外运动）' -> '3T';
    '11-12T(Szie 160)' -> '160 cm (11-12 Y)'; 'M (3-5Years Boy)' -> 'M (3-5 Y)'; 'xxxl' -> 'XXXL'."""
    v = CJK.sub(" ", str(value or "")).replace("（", "(").replace("）", ")")
    v = re.sub(r"\bszie\b", "Size", v, flags=re.I)
    v = " ".join(v.split()).strip(" -_/")
    if not v:
        return str(value or "").strip()
    m = re.fullmatch(r"(\d{1,2}(?:-\d{1,2})?)\s*[TY]\s*\(\s*size\s*(\d{2,3})\s*\)", v, flags=re.I)
    if m:                                     # the supplier gave the age itself: '11-12T(Size 160)'
        return f"{m.group(2)} cm ({m.group(1)} Y)"
    m = re.fullmatch(r"\(?\s*(?:kids?\s*)?(?:size\s*)?(\d{2,3})\s*(?:cm)?\s*\)?(?:\s*\d{2,3}\s*A)?", v, flags=re.I)
    if m:
        cm = int(m.group(1))
        if 60 <= cm <= 200:
            if cm >= 165:
                return f"{cm} cm (adult)"
            age = _age_for(cm)
            return f"{cm} cm ({age})" if age else f"{cm} cm"
    m = re.fullmatch(r"(\d{1,2})\s*-\s*(\d{1,2})\s*(?:years?|yrs?|y|t)(?:\s*old)?", v, flags=re.I)
    if m:
        return f"{m.group(1)}-{m.group(2)} Y"
    m = re.fullmatch(r"(\d{1,2})\s*(?:years?|yrs?|y)(?:\s*old)?", v, flags=re.I)
    if m:
        return f"{m.group(1)} Y"
    m = re.fullmatch(r"(\d{1,2})\s*T", v, flags=re.I)
    if m:
        return f"{m.group(1)}T"
    m = re.fullmatch(r"([0-9]?x{0,4}[sml]|[0-9]?xl)\s*\(?\s*(\d{1,2})\s*-\s*(\d{1,2})\s*years?\b.*\)?", v, flags=re.I)
    if m:
        return f"{LETTER_ALIASES.get(m.group(1).upper(), m.group(1).upper())} ({m.group(2)}-{m.group(3)} Y)"
    m = re.fullmatch(r"([0-9]?x{0,4}[sml]|[0-9]?xl)\s+(\d{2,3})\s*-\s*(\d{2,3})", v, flags=re.I)
    if m:
        return f"{LETTER_ALIASES.get(m.group(1).upper(), m.group(1).upper())} ({m.group(2)}-{m.group(3)} cm)"
    m = re.fullmatch(r"(\d{3})\s+([0-9]?x{0,4}[sml]|[0-9]?xl)", v, flags=re.I)
    if m:
        return f"{LETTER_ALIASES.get(m.group(2).upper(), m.group(2).upper())} ({m.group(1)} cm)"
    if re.fullmatch(r"[0-9]?x{0,4}[sml]|[0-9]?xl", v, flags=re.I):
        up = v.upper()
        return LETTER_ALIASES.get(up, up)
    if re.fullmatch(r"one ?size|free ?size|universal(?: sizing)?", v, flags=re.I):
        return "One Size"
    return v[:1].upper() + v[1:]


def size_sort_key(label):
    """Smallest first: kids heights and ages, then T sizes, then XS..6XL, then anything else."""
    s = label.upper()
    m = re.match(r"(\d{2,3}) CM", s)
    if m:
        return (0, int(m.group(1)), s)
    m = re.match(r"(\d{1,2})(?:-\d{1,2})? Y", s)
    if m:
        return (1, int(m.group(1)), s)
    m = re.match(r"(\d{1,2})T", s)
    if m:
        return (2, int(m.group(1)), s)
    head = s.split(" ")[0]
    if head in LETTERS:
        return (3, LETTERS.index(head), s)
    m = re.match(r"(\d+)", s)
    if m:
        return (4, int(m.group(1)), s)
    return (5, 0, s)


# ---------- colour and design names (the AI looks at the option photos) ----------

NAMING_PROMPT = """You name the product options of an online store so shoppers understand them.
The supplier labelled options with its own codes, letters, numbers or Chinese pinyin.

PRODUCT: {title}{hints}
OPTIONS (each value: the supplier's label, then AliExpress's standard value in brackets, which is often wrong):
{options}

Photos follow, each labelled with the option value it shows.

For each option decide what it really is and give it a clear English name:
- kind: "color" (same item in different colours), "design" (different print, character or graphic),
  "pack" (quantity or pack size), "model" (phone or device model), "style" (variant of the item,
  for example with or without a remote, with or without a box), or "junk" (carries no information,
  for example a single value like "In stock" or a shipping note).
- name: the attribute name shoppers see: Color, Design, Character, Pack Size, Phone Model, Style.
- labels: one label per value, max 32 characters, Title Case. Colours: the colour you SEE in the
  photo ("Pink", "Black / Red", "Lavender"); add a short design hint only when two values share a
  colour ("Pink - Star Print"). Designs: what is printed ("Rumi Print", "Spider-Man Logo").
  Characters: use the character's name only when you are sure the photo shows that character
  ("Rumi Plush", "Miles Morales Suit"); the tags list who MAY appear, not who each photo shows.
  When unsure, describe what the photo shows in a few words ("Blue Tiger Plush", "Girl with Pink Hair").
  Packs: "1 Piece", "Pack of 4", "Set of 12". Phone models: "iPhone 15 Pro Max", "AirPods Pro 2".
  When the customer can't choose the design (random, assorted), say so: "Pack of 4 (Random Designs)".
  Labels must be different from each other within one option. Never use the supplier's codes.
- photo_ok: per value that has a photo, true if that photo clearly shows this option and carries no
  other shop's logo, watermark or large text banner; otherwise false.

Reply with JSON only:
{{"options": [{{"option": "the option name exactly as written above", "kind": "...", "name": "...",
  "labels": {{"value exactly as written": "label"}}, "photo_ok": {{"value exactly as written": true}}}}]}}"""


def option_table(skus):
    """{option name: [(value, std value, photo url)]} in the listing's order."""
    table = {}
    for s in skus:
        for p in s["props"]:
            rows = table.setdefault(p["name"], [])
            if all(r[0] != p["value"] for r in rows):
                rows.append((p["value"], p.get("std") or "", p.get("image") or ""))
    return table


def _clean(text, limit=32):
    text = " ".join(html.unescape(str(text or "")).split())
    return text[:limit].strip()


def name_options(api_key, cfg, title, skus, most_photos=16, hints=()):
    """The plan for this product's options:
    {"options": {name: {"kind", "name", "labels": {value: label}, "photo_ok": {value: bool}}}}"""
    table = option_table(skus)
    plan = {"options": {}}
    others = {}
    for name, rows in table.items():
        values = [r[0] for r in rows]
        if is_size_attr(name, values):
            labels = {v: size_label(v) for v in values}
            if all(NOT_A_SIZE.match(v.strip()) for v in values):
                plan["options"][name] = {"kind": "junk", "name": name, "labels": labels, "photo_ok": {}}
            else:
                plan["options"][name] = {"kind": "size", "name": "Size", "labels": labels, "photo_ok": {}}
        else:
            others[name] = rows
    if not others:
        return plan
    listing = "\n".join(f"- {n}: " + " | ".join(f"{v} [{std}]" if std and std != v else v for v, std, _ in rows)
                        for n, rows in others.items())
    hint = f"\nCHARACTERS AND TAGS OF THIS PRODUCT: {', '.join(hints)}" if hints else ""
    content = [{"type": "text", "text": NAMING_PROMPT.format(title=title, options=listing, hints=hint)}]
    shown = [(n, v, url) for n, rows in others.items() for v, _, url in rows if url][:most_photos]
    loaded = {ph["url"]: ph for ph in ai.load_photos(list(dict.fromkeys(u for _, _, u in shown)), max_side=360)}
    for n, v, url in shown:
        ph = loaded.get(url)
        if ph:
            content.append({"type": "text", "text": f"{n}: {v}"})
            content.append({"type": "image", "source": {"type": "base64", "media_type": ph["media"], "data": ph["data"]}})
    try:
        # the stronger model: telling characters apart from small photos needs it
        raw = ai._ask_json(api_key, cfg["ai"]["copy_model"], content, max_tokens=3000, think=False)
    except Exception as e:
        print(f"  option naming failed: {e}")
        raw = {}
    answers = {o.get("option"): o for o in raw.get("options") or [] if isinstance(o, dict)}
    for name, rows in others.items():
        a = answers.get(name) or {}
        kind = a.get("kind") if a.get("kind") in ("color", "design", "pack", "model", "style", "junk") else "style"
        labels, used = {}, set()
        for v, std, _ in rows:
            label = _clean((a.get("labels") or {}).get(v)) or _clean(std) or _clean(v)
            base, n = label, 2
            while label.lower() in used:          # labels must stay different
                label, n = f"{base} {n}", n + 1
            used.add(label.lower())
            labels[v] = label
        photo_ok = {v: bool((a.get("photo_ok") or {}).get(v, True)) for v, _, url in rows if url}
        if len(rows) == 1 and kind != "junk":
            kind = "junk" if not rows[0][2] else kind
        plan["options"][name] = {"kind": kind, "name": _clean(a.get("name"), 20) or name.title(),
                                 "labels": labels, "photo_ok": photo_ok}
    return plan


def apply_plan(skus, plan):
    """The SKUs with options renamed, junk options dropped, unusable photos removed and
    duplicates (two supplier values that mean the same thing) merged, keeping the cheaper."""
    opts = (plan or {}).get("options") or {}
    merged = {}
    for s in skus:
        props = []
        for p in s["props"]:
            o = opts.get(p["name"])
            if not o:
                props.append(p)
                continue
            if o["kind"] == "junk":
                continue
            ok = o.get("photo_ok", {}).get(p["value"], True)
            props.append({**p, "name": o["name"], "value": o["labels"].get(p["value"], p["value"]),
                          "raw_name": p["name"], "raw_value": p["value"], "image": p.get("image") if ok else ""})
        key = tuple((p["name"], p["value"].lower()) for p in props)
        if key not in merged or s["price"] < merged[key]["price"]:
            merged[key] = {**s, "props": props}
    out = list(merged.values())
    # sizes smallest first, then the listing's order
    return sorted(out, key=lambda s: tuple(size_sort_key(p["value"]) if is_size_attr(p["name"]) else (9, 0, "")
                                           for p in s["props"]))


def _ordered(name, values):
    if is_size_attr(name):
        return sorted(values, key=size_sort_key)
    if all(re.match(r"(number|no\.?|age)\s*\d+$", v.strip(), re.I) for v in values):
        return sorted(values, key=lambda v: int(re.search(r"\d+", v).group()))
    if re.search(r"pack|quantity|pieces|set", name, re.I) and all(re.search(r"\d", v) for v in values):
        return sorted(values, key=lambda v: float(re.search(r"\d+(?:\.\d+)?", v).group()))
    return values


def option_values(skus):
    """{attribute name: [values in order]}: sizes smallest first, pack sizes smallest first."""
    out = {}
    for s in skus:
        for p in s["props"]:
            vals = out.setdefault(p["name"], [])
            if p["value"] not in vals:
                vals.append(p["value"])
    return {n: _ordered(n, v) for n, v in out.items()}


def summary(skus):
    """One line per option for the Review sheet: 'Color: Pink, Lavender | Size: 100 cm (3-4 Y), ...'."""
    return " | ".join(f"{n}: {', '.join(v)}" for n, v in option_values(skus).items())[:900]


def group_key(props):
    """Variants that differ only in size share a price."""
    return tuple((p["name"], p["value"]) for p in props if not is_size_attr(p["name"]))


def group_costs(skus):
    """{group key: highest cost in the group}: every size of a colour sells at one price."""
    out = {}
    for s in skus:
        k = group_key(s["props"])
        out[k] = max(out.get(k, 0), s["price"])
    return out


# ---------- size charts ----------

APPAREL = re.compile(r"cloth|topwear|tshirt|t-shirt|hood|sweat|jacket|cosplay|costume|innerwear|swim|pajama|"
                     r"sleep|dress|pants|shorts|socks|footwear|slipper|sandal|shoe|leggings|bodysuit", re.I)
KIDS = re.compile(r"\bkids?\b|\bboys?\b|\bgirls?\b|children|toddler|baby", re.I)


def needs_chart(category_paths, skus, title=""):
    """Clothing and footwear with a size choice get a size chart."""
    sizes = [v for n, vals in option_values(skus).items() if is_size_attr(n) for v in vals]
    if not sizes or sizes == ["One Size"]:
        return False
    text = " ".join(category_paths) + " " + title
    return bool(APPAREL.search(text))


def is_kids(category_paths, title, skus):
    if any(p.startswith("Kids") for p in category_paths) or KIDS.search(title or ""):
        return True
    sizes = [v for n, vals in option_values(skus).items() if is_size_attr(n) for v in vals]
    return bool(sizes) and all(re.match(r"\d{2,3} cm \(\d|\d{1,2}(-\d{1,2})? Y|\d{1,2}T", s) for s in sizes)


CHART_PROMPT = """These are the images from an AliExpress product description. One of them may be a SIZE CHART
(a table of sizes with measurements). Our product's sizes are: {sizes}

If there is a size chart, copy it exactly. Reply with JSON only:
{{"found": true, "image": 0, "unit": "cm or inch", "columns": ["Size", "Height", "Chest", "Length", "Sleeve"],
  "rows": [["120", "115-125", "64", "48", "40"]], "measured": "body or garment",
  "match": {{"our size exactly as listed above": "the chart's Size value it corresponds to"}}}}
Use only columns that are in the chart; the first column is the size. Use plain numbers or ranges
without units. If the chart is unreadable or there is none, reply {{"found": false}}."""


def read_chart(api_key, cfg, images, sizes, most=8):
    """The supplier's size chart from its description images, or None."""
    if not images:
        return None
    loaded = ai.load_photos(images[:most], max_side=1400)
    if not loaded:
        return None
    content = [{"type": "text", "text": CHART_PROMPT.format(sizes=", ".join(sizes))}]
    for i, ph in enumerate(loaded):
        content.append({"type": "text", "text": f"Image {i}"})
        content.append({"type": "image", "source": {"type": "base64", "media_type": ph["media"], "data": ph["data"]}})
    try:
        raw = ai._ask_json(api_key, cfg["ai"]["copy_model"], content, max_tokens=4000, think=False)
    except Exception as e:
        print(f"  size chart reading failed: {e}")
        return None
    if not raw.get("found") or not raw.get("rows") or not raw.get("columns"):
        return None
    cols = [_clean(c, 24) for c in raw["columns"]][:8]
    rows = [[_clean(c, 24) for c in r][:len(cols)] for r in raw["rows"] if isinstance(r, list) and r][:20]
    unit = "inch" if "inch" in str(raw.get("unit", "")).lower() else "cm"
    return {"source": "supplier", "unit": unit, "columns": cols, "rows": rows,
            "measured": "garment" if "garment" in str(raw.get("measured", "")).lower() else "body",
            "match": {k: str(v) for k, v in (raw.get("match") or {}).items()}}


def kids_chart(sizes):
    """A standard children's chart from the heights and ages in the size names."""
    rows = []
    for s in sizes:
        m = re.match(r"(\d{2,3}) cm(?: \(([^)]+)\))?", s)
        if m:
            cm = int(m.group(1))
            rows.append([s, f"{cm - 5}-{cm + 5}", m.group(2) or ""])
            continue
        m = re.match(r"(\d{1,2})(?:-(\d{1,2}))? Y", s)
        if m:
            rows.append([s, "", s])
    if not rows:
        return None
    return {"source": "standard", "unit": "cm", "columns": ["Size", "Child's height", "Age"], "rows": rows,
            "measured": "body", "match": {}}


NUM = re.compile(r"\d+(?:\.\d+)?")


def _weight(cell):
    nums = NUM.findall(cell or "")
    if not nums:
        return html.escape(cell or "")
    lb = "-".join(f"{float(n) * 2.2046:.0f}" for n in nums[:2])
    return f"{html.escape('-'.join(nums[:2]))} kg / {lb} lb"


def _both_units(cell, unit):
    """'64' (cm) -> '64 cm / 25.2 in'; ranges kept: '115-125' -> '115-125 cm / 45.3-49.2 in'."""
    nums = NUM.findall(cell or "")
    if not nums:
        return html.escape(cell or "")
    if unit == "cm":
        inch = "-".join(f"{float(n) / 2.54:.1f}" for n in nums[:2])
        return f"{html.escape('-'.join(nums[:2]))} cm / {inch} in"
    cm = "-".join(f"{float(n) * 2.54:.0f}" for n in nums[:2])
    return f"{cm} cm / {html.escape('-'.join(nums[:2]))} in"


MARK_START, MARK_END = "<!-- riw-size-chart -->", "<!-- /riw-size-chart -->"


def chart_html(chart):
    """The chart as a table for the product page, measurements in cm and inches."""
    if not chart:
        return ""
    cols = chart["columns"]
    head = "".join(f"<th>{html.escape(c)}</th>" for c in cols)
    ours = {}                                   # the chart's size -> our size name, when we know it
    for mine, theirs in (chart.get("match") or {}).items():
        ours.setdefault(str(theirs).strip().lower(), mine)
    body = ""
    for r in chart["rows"]:
        first = ours.get(r[0].strip().lower(), r[0])
        cells = [html.escape(first)]
        for name, c in zip(cols[1:], r[1:]):
            plain = NUM.search(c or "") and not re.search(r"[A-Za-z]", c or "")
            if plain and re.search(r"weight|kg", name, re.I):
                cells.append(_weight(c))
            elif plain and not re.search(r"\bage\b", name, re.I):
                cells.append(_both_units(c, chart["unit"]))
            else:
                cells.append(html.escape(c or ""))
        body += "<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"
    note = ("Measurements are of the garment laid flat; allow 1-3 cm (about 1 in) difference."
            if chart["measured"] == "garment" else
            "Measurements are body measurements; choose the size that matches your (or your child's) height.")
    return (f"{MARK_START}<h3>Size Chart</h3><table class=\"riw-size-chart\"><thead><tr>{head}</tr></thead>"
            f"<tbody>{body}</tbody></table><p><em>{note}</em></p>{MARK_END}")


def with_chart(description, chart):
    """The description with the size chart added, or replaced if one is there already."""
    description = re.sub(re.escape(MARK_START) + r".*?" + re.escape(MARK_END), "", description or "", flags=re.S).rstrip()
    block = chart_html(chart)
    return description + ("\n" + block if block else "")


def build_chart(api_key, cfg, detail_images, skus, category_paths, title):
    """(chart or None, why): supplier chart first, a standard one for kids, else none."""
    sizes = [v for n, vals in option_values(skus).items() if is_size_attr(n) for v in vals]
    chart = read_chart(api_key, cfg, detail_images, sizes)
    if chart:
        return chart, "supplier chart"
    if is_kids(category_paths, title, skus):
        chart = kids_chart(sizes)
        if chart:
            return chart, "standard kids chart"
    return None, "no size chart from the supplier"


def plan_json(plan):
    return json.dumps(plan, separators=(",", ":"))


# ---------- product details (specs) ----------

AGE_SPEC = re.compile(r"^(age|age ?group|age ?range|recommended ?age|suitable ?age)$", re.I)
SAFETY_AGE = re.compile(r"\d+\s*(\+|years?\s*(and|&)\s*up|and\s*up|y\+)|\b(14|18)\b", re.I)
COLOR_SPEC = re.compile(r"^colou?rs?( options?| available)?$|^colou?r options?$", re.I)
SIZE_SPEC = re.compile(r"^sizes?( options?| available)?$|^size range$", re.I)


def spec_name(spec):
    return str(spec.get("name") or "")


def spec_value(spec):
    v = spec.get("value")
    return str(v if v is not None else ", ".join(spec.get("options") or []))


def clean_specs(specs, option_names=()):
    """The product details worth showing: no supplier safety age ('14+', '18+') and no line that
    repeats an option the shopper picks anyway (a 'Colors' line on a product with a Color choice)."""
    has_color = any(re.search(r"colou?r", n, re.I) for n in option_names)
    has_size = any(is_size_attr(n) for n in option_names)
    out = []
    for spec in specs:
        name = spec_name(spec).strip()
        if AGE_SPEC.match(name) and SAFETY_AGE.search(spec_value(spec)):
            continue
        if has_color and COLOR_SPEC.match(name):
            continue
        if has_size and SIZE_SPEC.match(name):
            continue
        out.append(spec)
    return out
