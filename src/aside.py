"""The Set aside tab: products kept out of a themed list but worth keeping for later.

ASIDE_ACTION=migrate  move the products rejected only for missing the theme (rejected after
                      ASIDE_SINCE, a UTC time) from "rejected" to "set aside", and list them.
ASIDE_ACTION=bring    re-check every row ticked "Bring back" and add those that pass to Review."""
import json
import re

from . import ai
from .dedupe import history_line, row_code
from .util import env

# Shown first: what suits the store; other franchises go to the bottom.
STORE_STYLE = re.compile(r"marvel|avenger|spider|iron man|hulk|thor|loki|captain america|x-men|wolverine|deadpool|"
                         r"venom|magneto|gambit|thanos|doctor strange|black panther|groot|dc\\b|batman|superman|joker|"
                         r"harley|wonder woman|flash|aquaman|justice league|shield|infinity", re.I)


# The 19 products that qualified for Doomsday on 4 Dec: if you rejected any, that was your call.
DOOMSDAY_LIST = ['Magneto Action Figure with Cape and Purp', 'Thor Action Figure with Black Cape and G', 'Shang-Chi Action Figure, 1/10 Scale with', 'Bucky Barnes Action Figure Black Tactica', 'Beast Action Figure 1/10 Scale Avengers', 'Captain America Action Figure, 1/10 Scal', 'Thor Action Figure with Black Armor and', 'Gambit Action Figure 1/10 Scale with Tre', 'Doctor Doom Action Figure with Green Cap', 'Magneto Action Figure Avengers Doomsday', 'Doctor Doom Mask with Green Hood, Silver', 'Doctor Doom T-Shirt Oversized Black Tee', 'Doctor Doom T-Shirt Oversized Black Tee', 'Doctor Doom Hoodie Washed Oversized with', 'Doctor Doom Mask Silver Riveted Armor Pl', 'Doctor Doom Action Figure 34cm with Silv', 'Doctor Doom Canvas Print Retro Avengers', 'Doctor Doom Minifigure with Green Cloak', 'Doctor Doom Action Figure with Green Ene']


def migrate(sheet, since):
    history = sheet.history()
    photos = {}
    for h in history:
        if h["Event"] == "SUGGESTED" and h.get("Photos"):
            photos.setdefault(h["Product ID"].lstrip("'"), h["Photos"].split()[0])
    # Your own rejections of products that did qualify stay rejected.
    keep = [t.lower()[:30] for t in DOOMSDAY_LIST]
    picked = [h for h in history if h["Event"] == "REJECTED" and h["When (UTC)"] >= since
              and not any(h["Title"].lstrip("'").lower().startswith(k) for k in keep)]
    if not picked:
        print("Nothing to move")
        return
    marks = {(h["When (UTC)"], h["Product ID"]) for h in picked}
    renamed = sheet.rename_history_events(
        lambda h: "SET ASIDE" if h["Event"] == "REJECTED" and (h["When (UTC)"], h["Product ID"]) in marks else None)
    items = [{"Image": photos.get(h["Product ID"].lstrip("'"), ""), "Title": h["Title"].lstrip("'"),
              "Reason": "Not Doomsday (theme rule, 4 Dec)", "Product ID": h["Product ID"].lstrip("'"),
              "Code": h.get("Code", "")} for h in picked]
    seen, unique = set(), []
    for i in items:                                   # one row per design
        key = (i["Product ID"], i["Code"] or i["Title"])
        if key not in seen:
            seen.add(key)
            unique.append(i)
    unique.sort(key=lambda i: (not STORE_STYLE.search(i["Title"]), i["Title"]))
    sheet.add_set_aside(unique)
    print(f"{renamed} History lines changed to SET ASIDE; {len(unique)} rows listed in the Set aside tab "
          f"({sum(1 for i in unique if STORE_STYLE.search(i['Title']))} Marvel/DC first)")
    sheet.log("set aside", f"{len(unique)} products rejected only for the Doomsday theme are now in the Set aside tab")


def bring_back(cfg, sheet, ae, catalog, memory, api_key):
    from .scout import evaluate
    action = env("ASIDE_ACTION", required=False) or ""
    match = action.split(":", 1)[1] if ":" in action else ""   # "bring:<words>": also rows whose title matches
    pattern = re.compile(match, re.I) if match else None
    ticked = [(n, r) for n, r in sheet.set_aside_rows()
              if r["Bring back"].upper() == "TRUE" or (pattern and pattern.search(r["Title"]))]
    if not ticked:
        print("No rows ticked Bring back")
        return
    listings = {}
    for n, r in ticked:
        listings.setdefault(r["Product ID"].lstrip("'"), []).append(n)
    added, failed = [], []
    for pid in listings:
        try:
            rows = evaluate(ae, cfg, {"product_id": pid, "title": "", "rating": None, "orders": None},
                            catalog, memory, api_key, 0, set())
        except Exception as e:
            failed.append((pid, str(e)[:120]))
            continue
        if rows:
            sheet.add_rows(rows)
            added += rows
        else:
            failed.append((pid, "didn't pass the checks now (price, stock, shipping or photos)"))
    sheet.add_history([history_line("BROUGHT BACK", r["Product ID"].lstrip("'"), r["Title"],
                                    json.loads(r["Data"])["photos"], row_code(r)) for r in added])
    done = [n for pid, ns in listings.items() if pid not in {f[0] for f in failed} for n in ns]
    sheet.remove_set_aside(done)
    print(f"Brought back {len(added)} rows to Review from {len(listings)} products; {len(failed)} didn't pass:")
    for pid, why in failed:
        print(f"  {pid}: {why}")
    sheet.log("set aside", f"Brought back {len(added)} rows to Review; {len(failed)} products didn't pass now. "
                           f"AI cost about ${ai.cost_usd():.2f}")
