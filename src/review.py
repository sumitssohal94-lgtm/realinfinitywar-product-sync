"""Claude's review of new suggestions, before the owner sees them.

Every row without a call yet is checked against the rulebook (the sheet's Rules tab). What can be
fixed is fixed (title, category, tags); each row then gets a call in the "Claude's call" column:
  Approve   meets every rule: its Approve box is ticked for the owner's final review
  Reject    breaks a rule that can't be fixed: left unticked and kept in the sheet until the owner
            has seen it (an upload request settles it: see settle())
  Your call the owner decides: a new tag or category, high brand risk, price or margin outside the
            rules, a price well above similar products, or anything uncertain
A brief of what was found and fixed goes to the Log tab and the job log.

REVIEW_ALL=1 reviews every waiting row again, not only new ones."""
import html
import json
import re
import statistics
from collections import Counter
from datetime import datetime, timezone

from . import ai
from .catalog import (Catalog, canonical_tags, match_categories, restrict_tags, show_tags_only, shows_on,
                      split_categories, split_tags, tag_key)
from .util import env, load_config, sheet_text, to_float

DONE = ("UPLOADED", "UPLOADING", "ALREADY IN STORE", "OUT OF STOCK", "DROPPED")
CALLS = {"approve": "Approve", "reject": "Reject", "your_call": "Your call"}
BATCH = 6

REVIEW_PROMPT = """You are the quality reviewer for an online store. Before the owner sees new product
suggestions you check each one against the store's rulebook, fix what can be fixed, and recommend a decision.

STORE: {store}

RULEBOOK:
{rules}

{learned}
STORE CATEGORIES (copy a whole line exactly when you change a category):
{categories}

Judge the product itself. Whether a tag or category is new does NOT change your call: the owner
approves new tags and categories separately (still fix wrong tags and categories).
These are never a reason for "your_call" or "reject", because the system handles them:
- tag problems (a character tag on a show-only theme, a wrong or new tag): put them in remove_tags
- how many photos are clean: the owner accepts few photos; only clean ones are uploaded
- a missing size chart: the upload reads the supplier's chart or holds the product itself

For each product (its main photo follows its text) decide:
- call: "approve" (meets every rule and would sell here), "reject" (breaks a rule that can't be fixed:
  off theme, wrong or poor product, misleading, not what the title says), or "your_call" (the owner
  should judge, or you are not sure)
- reason: one short sentence a busy owner understands
- other_brand: true only if the photo or title shows another company's brand (a Funko, Hasbro, LEGO,
  Bandai or Hot Toys box, logo or name); a character on its own is not a brand, and neither is the
  name or logo of the studio that owns the theme (Marvel, DC, Netflix for Stranger Things,
  Illumination or Universal for Minions)
- fixes: ONLY what must change, else {{}}:
    "title": the corrected title (character + plain product type first, then what tells it apart: colour,
             design, size, pieces; 40-70 characters; no supplier wording). Leave a good title alone.
    "category": the right category line(s) from the list, separated by " | "
    "add_tags": [existing store tags that are missing], "remove_tags": [tags that break a rule]

Reply with JSON only:
{{"products": [{{"row": 12, "call": "approve", "reason": "...", "other_brand": false, "fixes": {{}}}}]}}"""


def waiting(row, again=False):
    status = row["Status"].strip().upper()
    if not row.get("Data") or status.startswith(DONE) or row["Reject"].upper() == "TRUE":
        return False
    return again or not row.get("Claude's call", "").strip()


def price_medians(woo, catalog):
    """{category path: median price} for categories with at least 5 products."""
    by_id = woo.price_points()
    out = {}
    for path, cid in catalog.all_paths.items():
        prices = by_id.get(cid) or []
        if len(prices) >= 5:
            out[path] = statistics.median(prices)
    return out


def hard_checks(cfg, row, data, medians, catalog):
    """Reasons this row must go to the owner, whatever the AI thinks."""
    reasons = []
    status = row["Status"].strip().upper()
    if status.startswith("NEEDS CATEGORY"):
        reasons.append("needs a new category")
    if status.startswith("NEW (NEW TAGS"):
        rename = {tag_key(k): v for k, v in ((cfg.get("tags") or {}).get("rename") or {}).items()}
        pending = [rename.get(tag_key(t), t.strip()) for t in row["Status"].split(":", 1)[1].split(")")[0].split(",") if t.strip()]
        ok = {tag_key(t) for t in catalog.tags} | {tag_key(t) for t in (cfg.get("tags") or {}).get("approved_new") or []}
        pending = [t for t in pending if t in show_tags_only(cfg, pending, data.get("theme"), catalog.tags)]
        if any(tag_key(t) not in ok for t in pending):
            reasons.append("new tags to approve")
    if status.startswith("NEEDS SIZE CHART"):
        reasons.append("no size chart from the supplier")
    price = to_float(str(row.get("Price", "")).replace("$", ""))
    base = to_float(row.get("Cost+Ship"))
    if price and base and (price - base) / price < cfg["pricing"]["min_margin"]:
        reasons.append(f"margin under {cfg['pricing']['min_margin']:.0%}")
    paths = match_categories(split_categories(row.get("Category")), catalog.all_paths, 10)
    near = [medians[p] for p in paths if p in medians]
    if price and near:
        typical = max(near)
        if price > typical * 1.5 and price - typical > 10:
            reasons.append(f"priced ${price:.2f}, similar products in the store sell around ${typical:.0f}")
    if "Looks like one you have" in str(row.get("Similar in store", "")):
        reasons.append("may be a product you already sell")
    return reasons


def _photo(url):
    loaded = ai.load_photos([url], max_side=420) if url else []
    return loaded[0] if loaded else None


def ask(api_key, cfg, rules, learned, catalog, batch):
    rule_text = "\n".join(f"- [{area}] {rule}" for area, rule in rules)
    learned_text = ""
    if learned:
        key = "Claude's call"
        learned_text = ("PAST DECISIONS WHERE THE OWNER DISAGREED WITH YOU (learn from them):\n"
                        + "\n".join(f"- {o['Title'][:70]}: you said {o[key]}, he {o['Your decision']}"
                                    + (f" because {o['Your note (why)']}" if o.get("Your note (why)") else "")
                                    for o in learned) + "\n\n")
    content = [{"type": "text", "text": REVIEW_PROMPT.format(
        store=ai._store(cfg), rules=rule_text, learned=learned_text,
        categories="\n".join(catalog.paths))}]
    for n, row, data in batch:
        seo = data.get("seo") or {}
        text = (f"ROW {n}\nTheme of its list: {data.get('theme') or 'none'}\n"
                f"Title: {row['Title'].lstrip(chr(39))}\nDesign: {row.get('Design', '')}\n"
                f"Options: {row.get('Variants', '') or 'none'}\nPrice: ${row.get('Price')} (cost+shipping ${row.get('Cost+Ship')}, "
                f"margin {row.get('Margin')})\nCategory: {row.get('Category', '').replace(chr(10), ' | ')}\n"
                f"Tags: {row.get('Tags', '')}\nStatus: {row['Status']}\nFinder's note: {row.get('AI note', '')}\n"
                f"Clean photos: {row.get('Clean photos', '')}\n"
                f"Short description: {re.sub(r'<[^>]+>', ' ', seo.get('short_description', ''))[:300]}")
        content.append({"type": "text", "text": text})
        ph = _photo((data.get("gallery") or [""])[0])
        if ph:
            content.append({"type": "image", "source": {"type": "base64", "media_type": ph["media"], "data": ph["data"]}})
    raw = ai._ask_json(api_key, cfg["ai"]["copy_model"], content, max_tokens=4000, think=False)
    return {int(p.get("row", 0)): p for p in raw.get("products") or [] if isinstance(p, dict)}


def apply_fixes(cfg, row, data, fixes, catalog, theme):
    """The sheet cells to change, and a note of what was fixed."""
    cells, notes = {}, []
    title = " ".join(str(fixes.get("title") or "").split())
    if title and title != row["Title"].lstrip("'"):
        if len(title) > 70:
            title = title[:71].rsplit(" ", 1)[0]
        keywords = (theme or {}).get("keywords") or []
        if not keywords or any(k.lower() in title.lower() for k in keywords):
            cells["Title"] = sheet_text(title)
            notes.append(f"title -> '{title}'")
    cats = [c.strip() for c in re.split(r"\s*\|\s*|\n", str(fixes.get("category") or "")) if c.strip()]
    valid = [c for c in cats if c in catalog.all_paths]
    if valid and set(valid) != set(split_categories(row.get("Category"))):
        cells["Category"] = "\n".join(valid)
        notes.append(f"category -> {' | '.join(valid)}")
    tags = split_tags(row.get("Tags"))
    known = {tag_key(t) for t in catalog.tags} | {tag_key(t) for t in (cfg.get("tags") or {}).get("approved_new") or []}
    add = [t for t in fixes.get("add_tags") or [] if tag_key(t) in known and tag_key(t) not in {tag_key(x) for x in tags}]
    # a tag named for removal goes only if that exact spelling is the store's own: asking to drop
    # 'HUNTR/X' means respell it as Huntrix, not lose the tag
    spelled = {tag_key(t): t for t in canonical_tags(tags, catalog.tags, 50)}
    remove = {tag_key(t) for t in fixes.get("remove_tags") or []
              if spelled.get(tag_key(t), "").lower() == str(t).strip().lower()}
    # a several-show theme (Anime): the show the product is from keeps its tag, whatever the AI says
    shows = shows_on(theme, " ".join(str(x) for x in (title, row.get("Title"), row.get("Design"), row.get("Keyword"))))
    remove -= {tag_key(s) for s in shows}
    new = [t for t in tags if tag_key(t) not in remove] + add
    new += [s for s in shows if tag_key(s) not in {tag_key(x) for x in new}]
    paths = match_categories(split_categories(cells.get("Category") or row.get("Category")), catalog.all_paths, 10)
    new = canonical_tags(show_tags_only(cfg, restrict_tags(cfg, new, paths, cells.get("Title") or row["Title"]),
                                        data.get("theme"), catalog.tags), catalog.tags,
                         (cfg.get("tags") or {}).get("max", 10), (cfg.get("tags") or {}).get("never") or [])
    if [tag_key(t) for t in new] != [tag_key(t) for t in tags]:
        cells["Tags"] = sheet_text(", ".join(new))
        gone = [t for t in tags if tag_key(t) not in {tag_key(x) for x in new}]
        added = [t for t in new if tag_key(t) not in {tag_key(x) for x in tags}]
        notes.append("tags" + (f" +{', +'.join(added)}" if added else "") + (f" -{', -'.join(gone)}" if gone else ""))
    return cells, notes


def _norm_title(t):
    return re.sub(r"[^a-z0-9]+", " ", (t or "").lower().lstrip("'")).strip()


def duplicates(all_rows, todo):
    """{row: the row it duplicates}: the same main photo as another waiting or uploaded row.
    Of two waiting rows the one with fewer orders (then the lower rating) is the duplicate."""
    def score(r):
        return (to_float(r.get("Orders")) or 0, to_float(r.get("Rating")) or 0)
    seen_photo, out = {}, {}
    waiting_rows = {n for n, _, _ in todo}
    ordered = sorted(((n, r) for n, r in all_rows if r.get("Data")),
                     key=lambda nr: (nr[0] in waiting_rows, tuple(-x for x in score(nr[1]))))
    for n, r in ordered:                     # uploaded rows first, then the best waiting ones
        try:
            photo = (json.loads(r["Data"]).get("gallery") or [""])[0]
        except ValueError:
            photo = ""
        first = seen_photo.get(photo) if photo else None     # titles can match without being the same item
        if first and n in waiting_rows and r["Status"].strip().upper() != "UPLOADED (LIVE)":
            out[n] = first
            continue
        if photo:
            seen_photo.setdefault(photo, n)
    return out


def mix_note(rows):
    """'31 of 60 are Action Figures' when one product type is more than 40% of the list."""
    leaves = Counter()
    for _, row, _ in rows:
        cats = split_categories(row.get("Category"))
        if cats:
            leaves[cats[0].split(" > ")[-1]] += 1
    if not leaves or sum(leaves.values()) < 10:
        return ""
    leaf, n = leaves.most_common(1)[0]
    total = sum(leaves.values())
    return f"{n} of {total} are {leaf} ({n / total:.0%})" if n / total > 0.4 else ""


def retag(cfg, sheet, all_rows, catalog):
    """Rows of a several-show theme (Anime) waiting for a decision: each keeps its show's tag, spelled
    one way. Free (no AI); undoes an earlier review that dropped show tags. Prints one line per row
    and the rows per show for the brief."""
    themes = {t["name"].lower(): t for t in (cfg.get("themes") or {}).values() if t.get("shows")}
    updates, per_show = {}, Counter()
    for n, row in all_rows:
        status = row["Status"].strip().upper()
        if not row.get("Data") or status.startswith(DONE) or row["Reject"].upper() == "TRUE":
            continue
        try:
            data = json.loads(row["Data"])
        except ValueError:
            continue
        theme = themes.get(str(data.get("theme") or "").lower())
        if not theme:
            continue
        tags = split_tags(row.get("Tags"))
        text = " ".join(str(row.get(c) or "") for c in ("Title", "Design", "Keyword", "SEO title"))
        shows = shows_on(theme, text)
        if not shows and not any(tag_key(t) in {tag_key(s) for s in theme["shows"]} for t in tags):
            first = row["Status"].split(":", 1)[1].split(")")[0].split(",") if ":" in row["Status"] else []
            shows = [s for s in theme["shows"] if tag_key(s) in {tag_key(t) for t in first}]
        if shows:        # the shows the product names are its shows; another show's tag goes (Akatsuki is not Katsuki)
            keys = {tag_key(s) for s in theme["shows"]} - {tag_key(s) for s in shows}
            kept = [t for t in tags if tag_key(t) not in keys]
        else:
            kept = tags
        new = show_tags_only(cfg, kept + [s for s in shows if tag_key(s) not in {tag_key(t) for t in kept}],
                             data.get("theme"), catalog.tags)
        on = [s for s in theme["shows"] if tag_key(s) in {tag_key(t) for t in new}]
        per_show[" + ".join(on) or "no show"] += 1
        if new != tags:
            back = [t for t in new if tag_key(t) not in {tag_key(x) for x in tags}]
            why = row.get("Why") or ""
            if "Fixed:" in why:                # the earlier "Fixed: tags -One Piece" no longer holds
                head, fixed = why.rsplit("Fixed:", 1)
                notes = []
                for note in fixed.strip().rstrip(".").split(";"):
                    note = note.strip()
                    if note.startswith("tags "):
                        items = [i.strip() for i in note[5:].split(",")
                                 if i.strip() and i.strip().lstrip("+-").lower() not in {b.lower() for b in back}]
                        note = "tags " + ", ".join(items) if items else ""
                    if note:
                        notes.append(note)
                why = head.rstrip() + (" Fixed: " + "; ".join(notes) + "." if notes else "")
            updates[n] = {"Tags": sheet_text(", ".join(new)), "Why": sheet_text(why)}
        call = row.get("Claude's call") or "-"
        print(f"  row {n} | {call} | {', '.join(on) or 'NO SHOW'} | "
              f"{row['Status'][:40]} | {row.get('Category', '').replace(chr(10), ' / ')[:60]} | "
              f"${row.get('Price')} {row.get('Margin')} | risk {row.get('Brand risk')} | {row['Title'][:80]} | "
              f"{(updates.get(n, {}).get('Why') or row.get('Why') or '')[:300]}")
    if updates:
        sheet.set_many(updates)
    if per_show:
        print(f"[retag] {len(updates)} rows got their show tag back or respelled. Rows per show: "
              + ", ".join(f"{k} {v}" for k, v in per_show.most_common()))
    return per_show


def review(cfg, sheet, woo, api_key, again=False):
    from .scout import current_theme
    catalog = Catalog(woo.categories(), woo.tags(), cfg)
    rules = sheet.rules(reset=bool(env("RULES_RESET", required=False)))
    # rules added to the starting set since the tab was made, and every theme's rule
    from .rulebook import START
    texts = {r.strip() for _, r in rules}
    missing = [r for r in START if r[1].strip() not in texts and r[2].startswith("Claude")]
    wanted = {}
    for t in (cfg.get("themes") or {}).values():
        who = ", ".join(c for c in t["characters"] if "logo" not in c.lower())
        wanted[t["name"]] = f"{t['name']} theme: {who}." + (" Nothing from another franchise may be on the product."
                                                           if t.get("exclusive") else "")
        if not any(f"{t['name'].lower()} theme" in r.lower() for _, r in rules):
            missing.append(("Theme", wanted[t["name"]], "Owner (theme settings)",
                            datetime.now(timezone.utc).strftime("%Y-%m-%d")))
    if sheet.update_theme_rules(wanted):
        rules = sheet.rules()
    if missing:
        sheet.add_rules(missing)
        rules += [(a, r) for a, r, _, _ in missing]
    learned = [o for o in sheet.overrides(30) if o.get("Your decision")]
    theme = current_theme(cfg)
    sheet.plain_columns(["Claude's call", "Why"])
    moved, gone = sheet.move_finished()          # Review keeps only rows that need a decision
    if moved or gone:
        print(f"[tidy] {moved} finished rows moved to the Done tab, {gone} out-of-stock rows removed")
    from .dedupe import note_review
    note_review(sheet)                           # rows the owner ticked Reject leave Review and are remembered
    todo = []
    all_rows = sheet.rows()
    retag(cfg, sheet, all_rows, catalog)
    all_rows = sheet.rows()
    print(f"{len(all_rows)} rows in Review; statuses: "
          + str(Counter(r["Status"].split(":")[0].split(" (")[0][:20] for _, r in all_rows).most_common(8))
          + "; calls: " + str(Counter(r.get("Claude's call", "")[:15] for _, r in all_rows).most_common(5)))
    for n, row in all_rows:
        if waiting(row, again):
            try:
                todo.append((n, row, json.loads(row["Data"])))
            except ValueError:
                continue
    if not todo:
        print("[review] nothing new to review")
        return ""
    medians = price_medians(woo, catalog)
    dupes = duplicates(all_rows, todo)
    updates, calls, fixed, flagged, waiting_ok = {}, Counter(), [], Counter(), []
    themes = {t["name"].lower(): t for t in (cfg.get("themes") or {}).values()}
    for i in range(0, len(todo), BATCH):
        batch = todo[i:i + BATCH]
        try:
            answers = ask(api_key, cfg, rules, learned, catalog, batch)
        except Exception as e:
            print(f"  review failed for rows {[n for n, _, _ in batch]}: {e}")
            answers = {}
        for n, row, data in batch:
            a = answers.get(n) or {"call": "your_call", "reason": "I couldn't review this one; please check it"}
            call = CALLS.get(str(a.get("call", "")).lower(), "Your call")
            row_theme = themes.get((data.get("theme") or "").lower()) or theme
            fixes = {} if call == "Reject" else (a.get("fixes") or {})     # no point polishing a reject
            cells, notes = apply_fixes(cfg, row, data, fixes, catalog, row_theme)
            why = str(a.get("reason") or "").strip()
            hard = hard_checks(cfg, {**row, **cells}, data, medians, catalog)
            if a.get("other_brand") is True:
                hard.append("shows another company's brand")
            if n in dupes:                          # the same product twice in the sheet: keep the better one
                call, why = "Reject", f"Same product as row {dupes[n]}, which has more orders or a better rating. " + why
                hard = []
            only_okays = hard and all(h in ("new tags to approve", "needs a new category") for h in hard)
            if call == "Approve" and only_okays:
                call = "Your call"
                why = "Approve once you OK the " + " and ".join(
                    "new tags" if h.startswith("new tags") else "new category" for h in hard) + ". " + why
                waiting_ok.append(n)
            elif hard:
                if call == "Approve":
                    call = "Your call"
                why = "; ".join(hard) + (". " + why if why else "")
            flagged.update(hard)
            if notes:
                why += " Fixed: " + "; ".join(notes) + "."
                fixed.append(f"row {n}: " + "; ".join(notes))
            cells.update({"Claude's call": call, "Why": sheet_text(why[:480]),
                          "Approve": "TRUE" if call == "Approve" else "FALSE"})
            updates[n] = cells
            calls[call] += 1
            print(f"Row {n}: {call} - {why[:160]}")
    sheet.set_many(updates)
    mix = mix_note(todo)
    new_tags, new_cats = Counter(), Counter()
    rename = {tag_key(k): v for k, v in ((cfg.get("tags") or {}).get("rename") or {}).items()}
    approved = {tag_key(t) for t in catalog.tags} | {tag_key(t) for t in (cfg.get("tags") or {}).get("approved_new") or []}
    for n, row, data in todo:
        status = row["Status"]
        if status.upper().startswith("NEW (NEW TAGS"):
            names = [rename.get(tag_key(t), t.strip()) for t in status.split(":", 1)[1].split(")")[0].split(",")]
            names = show_tags_only(cfg, [t for t in names if t], data.get("theme"), catalog.tags)
            new_tags.update(t for t in names if tag_key(t) not in approved)
        if status.upper().startswith("NEEDS CATEGORY"):
            new_cats[status.split(":", 1)[1].split("(")[0].strip()] += 1
    brief = (f"Reviewed {len(todo)} products: {calls['Approve']} approved, {calls['Reject']} rejected, "
             f"{calls['Your call']} for your call. Fixed {len(fixed)}"
             + (": " + " | ".join(fixed[:25]) if fixed else "") + ". "
             + ("Sent to you because of: " + ", ".join(f"{k} ({v})" for k, v in flagged.most_common(8)) + ". " if flagged else "")
             + (f"{len(waiting_ok)} would be approved once you OK " +
                ", ".join(filter(None, ["new tags " + ", ".join(t for t, _ in new_tags.most_common()) if new_tags else "",
                                        "new categories " + ", ".join(c for c, _ in new_cats.most_common()) if new_cats else ""]))
                + ". " if waiting_ok else "")
             + (f"Lopsided list: {mix}. " if mix else "")
             + f"AI cost about ${ai.cost_usd():.2f}")
    print("[review] " + brief)
    sheet.log("review", brief[:45000])
    return brief


def settle(sheet, only=None):
    """When the owner asks for an upload he has seen the list: every row he decided on is compared
    with Claude's call (the Overrides tab, which the review learns from), and Claude's rejects he
    left alone are rejected for good. With `only` (product IDs), rows added since his review are
    left for him to see."""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
    overrides, updates = [], {}
    for n, row in sheet.rows():
        if only is not None and row.get("Product ID", "").strip().lstrip("'") not in only:
            continue
        call = row.get("Claude's call", "").strip()
        if call not in ("Approve", "Reject", "Your call"):
            continue
        approved, rejected = row["Approve"].upper() == "TRUE", row["Reject"].upper() == "TRUE"
        decision = "Reject" if rejected else "Approve" if approved else "Left"
        if call == "Reject" and decision == "Left":
            updates[n] = {"Reject": "TRUE", "Claude's call": "Reject - settled"}
            continue
        if call == "Your call" and decision == "Left":
            continue                                        # still waiting for him
        if decision != call:
            overrides.append({"When (UTC)": now, "Product ID": row["Product ID"], "Title": row["Title"].lstrip("'"),
                              "Claude's call": call, "Claude's reason": row.get("Why", "")[:300],
                              "Your decision": {"Left": "held back", "Approve": "approved", "Reject": "rejected"}[decision]})
        updates[n] = {"Claude's call": f"{call} - settled"}
    sheet.add_overrides(overrides)
    sheet.set_many(updates)
    print(f"[settle] {len(overrides)} of your decisions differed from mine; "
          f"{sum(1 for u in updates.values() if u.get('Reject') == 'TRUE')} of my rejects confirmed")
    return overrides


def main():
    from .sheet import Sheet
    from .woo import Woo
    cfg = load_config()
    sheet = Sheet(env("GOOGLE_SERVICE_ACCOUNT_JSON"), env("SHEET_ID"))
    woo = Woo(env("WC_URL"), env("WC_KEY"), env("WC_SECRET"))
    review(cfg, sheet, woo, env("ANTHROPIC_API_KEY"), again=bool(env("REVIEW_ALL", required=False)))


if __name__ == "__main__":
    main()
