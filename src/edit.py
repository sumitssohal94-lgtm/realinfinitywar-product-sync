"""Change cells in the Review tab from chat: SHEET_EDITS='{"2": {"Reject": "TRUE"}, "3": {"Price": "16.99"}}'.

Each row is identified by its row number and, to be safe, the product it must hold
(SHEET_EXPECT='{"2": "1005012801359229"}'): a row that holds something else is left alone."""
import json

from .sheet import COL, Sheet, _letter
from .util import env


def main():
    edits = json.loads(env("SHEET_EDITS"))
    expect = json.loads(env("SHEET_EXPECT", required=False) or "{}")
    sheet = Sheet(env("GOOGLE_SERVICE_ACCOUNT_JSON"), env("SHEET_ID"))
    rows = dict(sheet.rows())
    if edits.get("dump"):        # read-only: print the Review rows (no Data column) so chat can build a file
        for n, r in rows.items():
            try:
                photo = (json.loads(r.get("Data") or "{}").get("gallery") or [""])[0]
            except ValueError:
                photo = ""
            print("DUMP " + json.dumps({"row": n, "photo": photo, **{k: v for k, v in r.items() if k not in ("Data", "Image")}}))
        return
    done, cells = [], []
    resolved = {}
    for key, fields in edits.items():
        if key.startswith("status:"):       # the rows whose Status starts with this text, wherever they are now
            hits = [n for n, r in rows.items() if r.get("Status", "").startswith(key[7:])]
            print(f"{key!r} matches rows {hits}")
            resolved.update({str(n): fields for n in hits})
        else:
            resolved[key] = fields
    for n, fields in resolved.items():
        n = int(n)
        unknown = [c for c in fields if c not in COL]
        if unknown:
            raise SystemExit(f"Row {n}: no such column {unknown}")
        holds = (rows.get(n) or {}).get("Product ID", "").lstrip("'")
        if str(n) in expect and holds != expect[str(n)]:
            print(f"Row {n} holds {holds or 'nothing'}, not {expect[str(n)]}: left alone")
            continue
        cells += [{"range": f"{_letter(COL[name])}{n}", "values": [[value]]} for name, value in fields.items()]
        done.append(f"row {n}: " + ", ".join(f"{k} = {v}" for k, v in fields.items()))
        print("Changed " + done[-1])
    for i in range(0, len(cells), 400):              # one write per 400 cells: stays inside Google's rate limit
        sheet.review.batch_update(cells[i:i + 400], value_input_option="USER_ENTERED")
    if done:
        sheet.log("edit", f"Changed by Claude on your request: {len(done)} rows. " + "; ".join(done)[:40000])


if __name__ == "__main__":
    main()
