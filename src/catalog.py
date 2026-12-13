"""The store's own categories and tags, so new products are filed the way the store already files them."""
import difflib
import html
import re

SEP = " > "
_ALIASES = {"dr": "doctor", "mr": "mister", "v": "vs", "&": "and", "mcu": "marvel", "dceu": "dc", "dcu": "dc"}
_FILLER = {"comics", "comic", "universe", "studios", "cinematic", "extended", "entertainment"}
_SAME_TAG = {"huntrx": "huntrix"}          # whole-tag spellings of one name: HUNTR/X is Huntrix
_EMPTY = {"", "none", "na", "nil", "null", "unknown", "other", "various", "generic", "original"}
_SANE = re.compile(r"^[\w .&'’:!+\-]{2,40}$")


def term_name(term):
    """A category's or tag's name as people read it (WooCommerce sends '&' as '&amp;')."""
    return " ".join(html.unescape(str(term.get("name") or "")).split())


# --- categories -------------------------------------------------------------

def _path_key(text):
    parts = [" ".join(p.split()) for p in html.unescape(str(text or "")).split(">")]
    return SEP.join(p for p in parts if p).lstrip("-* ").lower()


def category_paths(categories, never_use=()):
    """{"Men > Topwear > Tshirts": id, ...} for every category a product may be filed under.

    The store has the same name in several places (Men, Women and Kids each have
    "Tshirts"), so a category is always identified by its full path. Left out:
    "Uncategorized", anything listed in never_use (with its sub-categories), and
    stray top-level categories that only repeat the name of a proper sub-category
    (a lone "Keychain" next to "Collectibles > Keychain").
    """
    by_id = {c["id"]: c for c in categories}

    def path(c, depth=0):
        parent = by_id.get(c.get("parent"))
        return (path(parent, depth + 1) + SEP if parent and depth < 10 else "") + term_name(c)

    has_children = {c.get("parent") for c in categories}
    nested_names = {term_name(c).lower() for c in categories if c.get("parent")}
    blocked = {_path_key(n) for n in never_use} | {"uncategorized"}
    out = {}
    for c in categories:
        full = path(c)
        key = full.lower()
        if any(key == b or key.startswith(b + SEP) for b in blocked):
            continue
        if not c.get("parent") and c["id"] not in has_children and key in nested_names:
            continue
        out[full] = c["id"]
    return dict(sorted(out.items()))


def match_categories(names, paths, limit=3):
    """The store's category paths for these names.

    Takes a full path, or a bare name when only one category has that name."""
    by_path = {p.lower(): p for p in paths}
    by_leaf = {}
    for p in paths:
        by_leaf.setdefault(p.split(SEP)[-1].lower(), []).append(p)
    out = []
    for name in names or []:
        key = _path_key(name)
        found = by_path.get(key)
        if not found and len(by_leaf.get(key, [])) == 1:
            found = by_leaf[key][0]
        if not found:
            found = _respelled(key, by_path)
        if found and found not in out:
            out.append(found)
    return out[:limit]


def _respelled(key, by_path):
    """The store path for a full path whose last name is spelled a little differently (a category
    renamed to fix a typo, "Shorts & Pajamans" -> "Shorts & Pajamas"). The parent path must match exactly."""
    parent, _, leaf = key.rpartition(SEP)
    if not parent:
        return None
    near = {p.rpartition(SEP)[2]: real for p, real in by_path.items() if p.rpartition(SEP)[0] == parent}
    hit = difflib.get_close_matches(leaf, list(near), n=1, cutoff=0.9)
    return near[hit[0]] if hit else None


def one_per_branch(paths):
    """Keep the first category picked in each top-level branch (Men, Women, Kids, Collectibles).
    A t-shirt for anyone lands in Men and in Women, not in two corners of Men."""
    out, seen = [], set()
    for p in paths:
        top = p.split(SEP)[0]
        if top not in seen:
            seen.add(top)
            out.append(p)
    return out


def split_categories(text):
    """Category cell from the sheet: one path per line (| or ; also work)."""
    return [p.strip() for p in re.split(r"[\n|;]+", str(text or "")) if p.strip()]


# --- tags -------------------------------------------------------------------

def tag_key(name):
    """One key for every spelling of a tag: 'Spider-Man', 'spiderman' and 'Spider Man' match."""
    words = [_ALIASES.get(w, w) for w in re.findall(r"[a-z0-9]+|&", html.unescape(str(name or "")).lower())]
    if len(words) > 1 and words[0] == "the":
        words = words[1:]
    while len(words) > 1 and words[-1] in _FILLER:     # "Marvel Comics" -> "marvel"
        words.pop()
    key = "".join(words)
    return _SAME_TAG.get(key, key)


def restrict_tags(cfg, names, category_paths, title=""):
    """Drop tags that only belong on some kinds of product (Cosplay: costumes, masks, wigs, props)."""
    rules = (cfg.get("tags") or {}).get("only_for") or {}
    rename = {tag_key(k): v for k, v in ((cfg.get("tags") or {}).get("rename") or {}).items()}
    text = " ".join(category_paths) + " " + (title or "")
    out = []
    for name in names:
        name = rename.get(tag_key(name), name)          # one spelling per character: Dustin -> Dustin Henderson
        pattern = next((pat for tag, pat in rules.items() if tag_key(tag) == tag_key(name)), None)
        if pattern and not re.search(pattern, text, re.I):
            continue
        if tag_key(name) not in {tag_key(o) for o in out}:
            out.append(name)
    return out


def _tidy(name):
    """Capitalise a new tag the way the store writes its tags."""
    if any(ch.isupper() for ch in name):
        return name
    return " ".join(w[:1].upper() + w[1:] for w in name.split())


def canonical_tags(names, store_tags=(), limit=10, never=()):
    """Tags in the store's own spelling where the store already has them (MARVEL, Spiderman,
    X-MEN), tidied where they are new. No duplicates, no empty or blocked ones."""
    known = {}
    for t in store_tags:                                # most used first, so the main spelling wins
        known.setdefault(tag_key(t), t)
    blocked = {tag_key(n) for n in never} | _EMPTY
    out, seen = [], set()
    for name in names or []:
        name = " ".join(html.unescape(str(name or "")).split()).strip(" ,;.#")
        key = tag_key(name)
        if key in seen or key in blocked or len(name) > 40:
            continue
        seen.add(key)
        out.append(known.get(key) or _tidy(name))
    return out[:limit]


def companions(totals, pairs, min_products=10, share=0.6):
    """{tag key: [broader tags]} learned from the store's own products.

    If most products tagged Spiderman are also tagged MARVEL and Avengers, a new Spiderman
    product gets those two as well. Only broader tags count (ones on more products than the
    tag itself), so MARVEL never drags Avengers onto every Marvel product, and a tag needs
    10 products behind it before anything is learned from it."""
    out = {}
    for (a, b), together in pairs.items():
        if totals[a] >= min_products and totals[b] > totals[a] and together / totals[a] >= share:
            out.setdefault(tag_key(a), []).append((totals[b], term_name({"name": b})))
    return {key: [name for _, name in sorted(found, reverse=True)] for key, found in out.items()}


def split_tags(text):
    """Tags cell from the sheet: separated by commas (new lines or ; also work)."""
    return [t.strip() for t in re.split(r"[,\n;|]+", str(text or "")) if t.strip()]


class Catalog:
    """The store's categories and tags, read once per run."""

    def __init__(self, categories, tags, cfg, habits=None):
        rules = cfg.get("categories") or {}
        self.companions = companions(*habits) if habits else {}
        self.paths = category_paths(categories, rules.get("never_use") or [])   # what the AI may choose from
        self.all_paths = category_paths(categories)                              # what you may type in the sheet
        self.category_terms = {c["id"]: c for c in categories}
        self.tag_terms = {}
        for t in tags:                                   # most used first, so the main spelling wins
            self.tag_terms.setdefault(tag_key(t.get("name")), t)
        named = [(term_name(t), t.get("count") or 0) for t in tags]
        never = {tag_key(n) for n in (cfg.get("tags") or {}).get("never") or []}
        self.tags = [n for n, _ in named if n]
        self.tags_in_use = [n for n, count in named if count > 0 and _SANE.match(n) and tag_key(n) not in never]


def show_tags_only(cfg, names, theme_name, known=None):
    """For a show or film whose characters aren't famous on their own (Stranger Things, Minions,
    KPop Demon Hunters), the show's tag replaces its character and group tags. With `known` (the
    store's tags), such a product also gets no tag the store doesn't already have ("Stranger Things
    only": no Funko Pop, Netflix, Party or Retro 80s tags made up for it)."""
    themes = {t["name"].lower(): t for t in (cfg.get("themes") or {}).values()}
    t = themes.get((theme_name or "").lower())
    if not t or t.get("character_tags", True):
        return names
    shows = {tag_key(s) for s in (t.get("shows") or {})}     # Anime: each show keeps its own tag
    if known is not None:
        ok = {tag_key(k) for k in known} | {tag_key(a) for a in (cfg.get("tags") or {}).get("approved_new") or []} | shows
        names = [n for n in names if tag_key(n) in ok or tag_key(n) == tag_key(t["tag"])]
    words = list(t.get("keywords") or []) + list(t.get("also_allowed") or []) + list(t.get("drop_tags") or [])
    for c in t.get("characters") or []:
        words += [w.strip() for w in re.split(r"[/(),]", str(c)) if w.strip()]
    renamed = [v for k, v in ((cfg.get("tags") or {}).get("rename") or {}).items()]
    keys = {tag_key(w) for w in words + renamed} - {tag_key(t["tag"])} - shows
    spell = {tag_key(s): s for s in (t.get("shows") or {})}     # one spelling per show: 'Spy X Family' -> 'Spy x Family'
    out, seen = [], set()
    for n in names:
        if tag_key(n) not in keys and tag_key(n) not in seen:
            seen.add(tag_key(n))
            out.append(spell.get(tag_key(n), n))
    return out if any(tag_key(n) == tag_key(t["tag"]) for n in out) else out + [t["tag"]]


def shows_on(theme, text):
    """The shows of a several-show theme (Anime) whose words are in the text: its tags for the product."""
    text = (text or "").lower()
    # whole words only: "Akatsuki" (Naruto) must not read as "Katsuki" (My Hero Academia)
    return [name for name, words in ((theme or {}).get("shows") or {}).items()
            if any(re.search(rf"(?<![a-z0-9]){re.escape(w.lower())}(?![a-z0-9])", text) for w in [name] + list(words or []))]
