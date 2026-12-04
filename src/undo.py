"""Take back an upload: move the store products made from chosen Review rows to the trash and
put the rows back to NEW, so they can be checked and approved again.

Env: UNDO_FOUND (only rows found on this date, e.g. 2026-12-03), UNDO_KEEP (store product IDs to
leave alone, comma separated), UNDO_APPLY (empty = only list what would happen).
Trashed products can be restored from WooCommerce > Products > Trash for 30 days."""
import re

from .sheet import Sheet
from .util import env
from .woo import Woo


def _day(text):
    """2026-12-03, 12/3/2026 and 3/12/2026-style dates as (year, {month, day}) so the format doesn't matter."""
    nums = [int(x) for x in re.findall(r"\d+", text or "")]
    if len(nums) != 3:
        return None
    year = next((x for x in nums if x > 31), None)
    rest = sorted(x for x in nums if x != year)
    return (year, tuple(rest))


def main():
    sheet = Sheet(env("GOOGLE_SERVICE_ACCOUNT_JSON"), env("SHEET_ID"))
    woo = Woo(env("WC_URL"), env("WC_KEY"), env("WC_SECRET"))
    found = env("UNDO_FOUND")
    keep = {k.strip() for k in (env("UNDO_KEEP", required=False) or "").split(",") if k.strip()}
    apply = bool(env("UNDO_APPLY", required=False))
    picked, dates = [], {}
    want = _day(found)
    from .sheet import COL
    formulas = sheet.review.get_all_values(value_render_option="FORMULA")
    links = {i: (r[COL["Store link"] - 1] if len(r) >= COL["Store link"] else "") for i, r in enumerate(formulas[1:], start=2)}
    for n, row in sheet.rows():
        row = {**row, "Store link": links.get(n, "")}
        if row["Status"].upper().startswith("UPLOADED"):
            dates[row["Found"]] = dates.get(row["Found"], 0) + 1
        if not row["Status"].upper().startswith("UPLOADED") or _day(row["Found"]) != want:
            continue
        m = re.search(r"post=(\d+)", row["Store link"])
        if not m or m.group(1) in keep:
            continue
        picked.append((n, m.group(1), row["Title"]))
    print(f"Uploaded rows by Found date: {dates}")
    print(f"{len(picked)} uploaded rows found on {found} (keeping {sorted(keep)})")
    done = 0
    for n, pid, title in picked:
        print(f"  row {n}: product {pid} {title[:60]}")
        if not apply:
            continue
        try:
            status = woo._req("GET", f"products/{pid}", params={"_fields": "status"}).get("status")
        except Exception:
            status = "gone"
        if status not in ("trash", "gone"):
            try:
                woo._req("DELETE", f"products/{pid}")        # to the trash, not deleted for good
            except Exception as e:
                print(f"    could not trash {pid}: {str(e)[:80]}")
                continue
        sheet.set(n, {"Status": "NEW", "Approve": "FALSE", "Store link": ""})
        done += 1
    if apply:
        sheet.log("undo", f"Moved {done} products found on {found} to the trash; their rows are NEW again")
        print(f"Moved {done} products to the trash; rows set back to NEW")


if __name__ == "__main__":
    main()
