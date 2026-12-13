"""The Google Sheet where suggestions are reviewed and approved."""
import json
import time
from datetime import datetime, timezone

import gspread
from google.oauth2.service_account import Credentials

from .util import dump_debug, sheet_text

HEADERS = [
    "Approve", "Reject", "Claude's call", "Why", "Status", "Image", "Title", "Design", "Variants", "Price", "Cost+Ship", "Margin", "Fit",
    "Orders", "Rating", "Store", "Clean photos", "Brand risk", "AI note",
    "SEO title", "Meta description", "Keyword",
    "AliExpress", "Product ID", "Category", "Tags", "Similar in store", "Store link", "Found", "Data",
]
COL = {h: i + 1 for i, h in enumerate(HEADERS)}
WIDTHS = {"Image": 110, "Title": 260, "Variants": 260, "Claude's call": 95, "Why": 260, "AI note": 220, "SEO title": 260, "Meta description": 340, "Keyword": 160,
          "Category": 240, "Tags": 220, "Similar in store": 150}
# Everything the finder has ever suggested, and what you rejected. Its memory.
HISTORY = ["When (UTC)", "Event", "Product ID", "Title", "AliExpress", "Photo fingerprints", "Photos", "Code"]
# Fingerprints of the photos of the products already in the store (hidden tab).
INDEX = ["Product", "Name", "Link", "Photos", "Fingerprints"]
# Products kept out of a themed list but worth keeping for later; tick Bring back to re-check them.
# Finished rows: uploaded or already in the store. Kept here for reference, out of the Review tab.
DONE = ["Moved (UTC)", "Status", "Title", "Price", "Store link", "AliExpress", "Product ID", "Category", "Tags",
        "Claude's call", "Found"]
# What the owner decided where it differed from Claude's call: the review learns from it.
OVERRIDES = ["When (UTC)", "Product ID", "Title", "Claude's call", "Claude's reason", "Your decision", "Your note (why)"]
ASIDE = ["Bring back", "Image", "Title", "Reason", "AliExpress", "Product ID", "Code", "Set aside (UTC)"]


def _letter(n):
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _width(sheet_id, index, pixels):
    return {"updateDimensionProperties": {
        "range": {"sheetId": sheet_id, "dimension": "COLUMNS", "startIndex": index, "endIndex": index + 1},
        "properties": {"pixelSize": pixels}, "fields": "pixelSize"}}


class Sheet:
    def __init__(self, service_account_json, sheet_id):
        creds = Credentials.from_service_account_info(
            json.loads(service_account_json), scopes=["https://www.googleapis.com/auth/spreadsheets"])
        # Google allows 60 writes a minute; when a run goes faster it waits and retries instead of failing.
        self.book = gspread.authorize(creds, http_client=gspread.BackOffHTTPClient).open_by_key(sheet_id)
        added = self._add_new_columns()
        self.review = self._tab("Review", HEADERS, setup=self._format_review)
        self.logtab = self._tab("Log", ["Time (UTC)", "Job", "Message"])
        self.historytab = self._tab("History", HISTORY)
        if self.historytab.row_values(1) != HISTORY:          # a History tab made before a column was added
            self.historytab.update(values=[HISTORY], range_name="A1")
        self._tidy()
        if added:
            self._tick_boxes()

    def _tab(self, title, headers, setup=None):
        try:
            ws = self.book.worksheet(title)
        except gspread.WorksheetNotFound:
            ws = self.book.add_worksheet(title=title, rows=1000, cols=len(headers))
            ws.update(values=[headers], range_name="A1")
            if setup:
                setup(ws)
            return ws
        if ws.row_values(1)[:len(headers)] != headers:
            ws.update(values=[headers], range_name="A1")
        return ws

    def _add_new_columns(self):
        """A sheet made by an earlier version: insert the columns added since then,
        in place, so the rows already there stay lined up with their headings."""
        try:
            ws = self.book.worksheet("Review")
        except gspread.WorksheetNotFound:
            return
        header = ws.row_values(1)
        if "Product ID" not in header:
            return False
        inserts = []
        for i, name in enumerate(HEADERS):
            if i < len(header) and header[i] == name:
                continue
            if name in header:
                return False                             # columns were moved by hand; leave the sheet alone
            inserts.append({"insertDimension": {
                "range": {"sheetId": ws.id, "dimension": "COLUMNS", "startIndex": i, "endIndex": i + 1},
                "inheritFromBefore": i > 0}})
            header.insert(i, name)
        if inserts:
            # a new column inherits the look of the one before it; it must not inherit tick boxes
            inserts += [{"setDataValidation": {"range": {"sheetId": ws.id, "startRowIndex": 1,
                                                         "startColumnIndex": r["insertDimension"]["range"]["startIndex"],
                                                         "endColumnIndex": r["insertDimension"]["range"]["endIndex"]}}}
                        for r in list(inserts)]
            freeze = {"updateSheetProperties": {
                "properties": {"sheetId": ws.id, "gridProperties": {"frozenColumnCount": COL["Title"]}},
                "fields": "gridProperties.frozenColumnCount"}}
            self.book.batch_update({"requests": inserts + [freeze] + [_width(ws.id, COL[n] - 1, px) for n, px in WIDTHS.items()]})
            ws.update(values=[HEADERS], range_name="A1")
        return bool(inserts)

    def _tick_boxes(self):
        """Give the rows already in the sheet tick boxes in the Approve and Reject columns."""
        used, _ = self._product_rows()
        if used:
            self.book.batch_update({"requests": [{"setDataValidation": {
                "range": {"sheetId": self.review.id, "startRowIndex": 1, "endRowIndex": max(used),
                          "startColumnIndex": COL["Approve"] - 1, "endColumnIndex": COL["Reject"]},
                "rule": {"condition": {"type": "BOOLEAN"}}}}]})

    def _format_review(self, ws):
        sid = ws.id
        data_col = COL["Data"] - 1
        requests_ = [
            {"updateSheetProperties": {"properties": {"sheetId": sid, "gridProperties": {"frozenRowCount": 1, "frozenColumnCount": COL["Title"]}},
                                       "fields": "gridProperties.frozenRowCount,gridProperties.frozenColumnCount"}},
            {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": data_col, "endIndex": data_col + 1},
                                           "properties": {"hiddenByUser": True}, "fields": "hiddenByUser"}},
            {"repeatCell": {"range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": 1},
                            "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                            "fields": "userEnteredFormat.textFormat.bold"}},
            {"repeatCell": {"range": {"sheetId": sid, "startRowIndex": 1},
                            "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP", "verticalAlignment": "MIDDLE"}},
                            "fields": "userEnteredFormat.wrapStrategy,userEnteredFormat.verticalAlignment"}},
        ]
        requests_ += [_width(sid, COL[name] - 1, px) for name, px in WIDTHS.items()]
        self.book.batch_update({"requests": requests_})

    # --- reading -------------------------------------------------------
    def rows(self):
        values = self.review.get_all_values()
        out = []
        for i, row in enumerate(values[1:], start=2):
            row = row + [""] * (len(HEADERS) - len(row))
            out.append((i, dict(zip(HEADERS, row))))
        return out

    def product_ids(self):
        return {r["Product ID"].lstrip("'") for _, r in self.rows() if r["Product ID"]}

    # --- writing -------------------------------------------------------
    def _product_rows(self):
        """Row numbers (1-based) that hold a product, judged by the Product ID column."""
        pid = COL["Product ID"] - 1
        values = self.review.get_all_values()
        return [i for i, r in enumerate(values, start=1) if i > 1 and len(r) > pid and r[pid].strip()], len(values)

    def _tidy(self):
        """Remove blank rows sitting between the header and the products, and the unused default tab."""
        used, total = self._product_rows()
        last = max(used, default=1)
        blank = [i for i in range(2, last) if i not in set(used)]
        if not used and total > 1:
            blank = list(range(2, total + 1))
        spans, start = [], None
        for i in blank:  # merge neighbours into spans
            if start is None:
                start = prev = i
            elif i == prev + 1:
                prev = i
            else:
                spans.append((start, prev))
                start = prev = i
        if start is not None:
            spans.append((start, prev))
        if spans and (self.review.row_count - sum(b - a + 1 for a, b in spans)) < 2:
            self.review.add_rows(2)  # a sheet can't lose all its non-frozen rows
        requests_ = [{"deleteDimension": {"range": {"sheetId": self.review.id, "dimension": "ROWS",
                                                      "startIndex": a - 1, "endIndex": b}}}
                     for a, b in reversed(spans)]
        try:
            default = self.book.worksheet("Sheet1")
            if not any(any(c.strip() for c in row) for row in default.get_all_values()):
                requests_.append({"deleteSheet": {"sheetId": default.id}})
        except gspread.WorksheetNotFound:
            pass
        if requests_:
            self.book.batch_update({"requests": requests_})

    def add_rows(self, rows):
        if not rows:
            return
        used, _ = self._product_rows()
        start = max(used, default=1) + 1
        end = start + len(rows) - 1
        if hasattr(self.review, "title"):                         # the grid may have shrunk since we opened it
            self.review = self.book.worksheet(self.review.title)
        if end > self.review.row_count:
            self.review.add_rows(end - self.review.row_count)
        values = [[r.get(h, "") for h in HEADERS] for r in rows]
        self.review.update(values=values, range_name=f"A{start}", value_input_option="USER_ENTERED")
        sid = self.review.id
        self.book.batch_update({"requests": [
            {"setDataValidation": {"range": {"sheetId": sid, "startRowIndex": start - 1, "endRowIndex": end,
                                             "startColumnIndex": COL["Approve"] - 1, "endColumnIndex": COL["Reject"]},
                                   "rule": {"condition": {"type": "BOOLEAN"}}}},
            {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "ROWS", "startIndex": start - 1, "endIndex": end},
                                           "properties": {"pixelSize": 100}, "fields": "pixelSize"}},
            {"repeatCell": {"range": {"sheetId": sid, "startRowIndex": start - 1, "endRowIndex": end},
                            "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP", "verticalAlignment": "MIDDLE"}},
                            "fields": "userEnteredFormat.wrapStrategy,userEnteredFormat.verticalAlignment"}},
        ]})

    def _room_to_delete(self, count):
        """Google won't delete every row under the header: when all of them go, add a blank one first."""
        ws = self.review
        if count >= ws.row_count - (getattr(ws, "frozen_row_count", 1) or 1):
            ws.add_rows(1)

    def take_rejected(self):
        """The rows you ticked Reject on. They are removed from Review and returned, so the
        caller can note them in History. A row with both boxes ticked is left for you to fix,
        and a product already uploaded stays where it is."""
        taken, unclear = [], []
        for n, r in self.rows():
            if not r["Product ID"] or r["Reject"].upper() != "TRUE":
                continue
            if r["Approve"].upper() == "TRUE":
                unclear.append(n)
            elif not r["Status"].upper().startswith(("UPLOADED", "UPLOADING", "ALREADY IN STORE")):
                taken.append((n, r))
        for n in unclear:
            self.set(n, {"Status": "CHECK: Approve and Reject are both ticked. Untick one."})
        if taken:
            self._room_to_delete(len(taken))
            self.book.batch_update({"requests": [
                {"deleteDimension": {"range": {"sheetId": self.review.id, "dimension": "ROWS",
                                                "startIndex": n - 1, "endIndex": n}}}
                for n, _ in sorted(taken, reverse=True)]})        # bottom-up, so row numbers stay valid
        return [r for _, r in taken]

    # --- Set aside tab --------------------------------------------------
    def _aside(self):
        def setup(ws):
            self.book.batch_update({"requests": [
                {"setDataValidation": {"range": {"sheetId": ws.id, "startRowIndex": 1, "endRowIndex": 5000,
                                                 "startColumnIndex": 0, "endColumnIndex": 1},
                                       "rule": {"condition": {"type": "BOOLEAN"}}}},
                {"updateSheetProperties": {"properties": {"sheetId": ws.id, "gridProperties": {"frozenRowCount": 1}},
                                           "fields": "gridProperties.frozenRowCount"}}]})
        return self._tab("Set aside", ASIDE, setup=setup)

    def add_set_aside(self, items):
        """items: [{"Image", "Title", "Reason", "Product ID", "Code"}]"""
        if not items:
            return
        ws = self._aside()
        stamp = time.strftime("%Y-%m-%d %H:%M", time.gmtime())
        values = [["FALSE", f'=IMAGE("{i["Image"]}")' if i.get("Image") else "", i["Title"], i["Reason"],
                   f'=HYPERLINK("https://www.aliexpress.com/item/{i["Product ID"]}.html","Open")',
                   "'" + str(i["Product ID"]), i.get("Code", ""), stamp] for i in items]
        start = len(ws.get_all_values()) + 1
        if start + len(values) - 1 > ws.row_count:
            ws.add_rows(start + len(values) - 1 - ws.row_count + 100)
        ws.update(values=values, range_name=f"A{start}", value_input_option="USER_ENTERED")
        self.book.batch_update({"requests": [{"setDataValidation": {
            "range": {"sheetId": ws.id, "startRowIndex": start - 1, "endRowIndex": start - 1 + len(values),
                      "startColumnIndex": 0, "endColumnIndex": 1}, "rule": {"condition": {"type": "BOOLEAN"}}}}]})

    def set_aside_rows(self):
        ws = self._aside()
        return [(n, dict(zip(ASIDE, row + [""] * (len(ASIDE) - len(row)))))
                for n, row in enumerate(ws.get_all_values()[1:], start=2) if any(row)]

    def remove_set_aside(self, numbers):
        if not numbers:
            return
        ws = self._aside()
        self.book.batch_update({"requests": [
            {"deleteDimension": {"range": {"sheetId": ws.id, "dimension": "ROWS", "startIndex": n - 1, "endIndex": n}}}
            for n in sorted(numbers, reverse=True)]})

    def move_finished(self):
        """The Review tab keeps only rows that need a decision. Uploaded and already-in-store rows
        go to the Done tab; out-of-stock rows leave (History remembers them, so they're never
        suggested again). Returns (moved to Done, out of stock removed)."""
        values = self.review.get_all_values(value_render_option="FORMULA")
        if len(values) < 2:
            return 0, 0
        idx = {h: i for i, h in enumerate(values[0])}

        def get(r, h):
            i = idx.get(h)
            return r[i] if i is not None and i < len(r) else ""
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
        done, gone, remove = [], [], []
        for n, r in enumerate(values[1:], start=2):
            status = str(get(r, "Status")).strip().upper()
            pid = str(get(r, "Product ID")).lstrip("'")
            if status.startswith(("UPLOADED", "ALREADY IN STORE")):
                done.append([now, get(r, "Status"), str(get(r, "Title")).lstrip("'"), get(r, "Price"), get(r, "Store link"),
                             get(r, "AliExpress"), "'" + pid, get(r, "Category"), get(r, "Tags"),
                             get(r, "Claude's call"), get(r, "Found")])
                remove.append(n)
            elif status.startswith(("OUT OF STOCK", "SKIPPED: OUT OF STOCK")) and pid:
                gone.append({"Event": "OUT OF STOCK", "Product ID": pid, "Title": str(get(r, "Title")).lstrip("'")})
                remove.append(n)
        if done:
            tab = self._tab("Done", DONE)
            # a run stopped between copying and removing must not copy the same rows twice
            have = {(r[6].lstrip("'"), r[2]) for r in tab.get_all_values()[1:] if len(r) > 6}
            done = [d for d in done if (d[6].lstrip("'"), d[2]) not in have]
            if done:
                self._append(tab, done)
        self.add_history(gone)
        self.remove_review_rows(remove)
        return len(done), len(gone)

    def remove_review_rows(self, numbers):
        if numbers:
            self._room_to_delete(len(set(numbers)))
            self.book.batch_update({"requests": [
                {"deleteDimension": {"range": {"sheetId": self.review.id, "dimension": "ROWS",
                                                "startIndex": n - 1, "endIndex": n}}}
                for n in sorted(numbers, reverse=True)]})

    def rename_history_events(self, rename):
        """rename(line) -> new event name or None, for each History line; written in one batch."""
        cells = []
        for n, row in enumerate(self.historytab.get_all_values()[1:], start=2):
            if not any(row):
                continue
            h = dict(zip(HISTORY, row + [""] * (len(HISTORY) - len(row))))
            new = rename(h)
            if new and new != h["Event"]:
                cells.append({"range": f"B{n}", "values": [[new]]})
        for i in range(0, len(cells), 400):
            self.historytab.batch_update(cells[i:i + 400])
        return len(cells)

    # --- memory: History and the store's photo index -------------------
    @staticmethod
    def _append(ws, rows, how="USER_ENTERED"):
        start = len(ws.get_all_values()) + 1
        if start + len(rows) - 1 > ws.row_count:
            ws.add_rows(start + len(rows) - 1 - ws.row_count)
        ws.update(values=rows, range_name=f"A{start}", value_input_option=how)

    def history(self):
        values = self.historytab.get_all_values()[1:]
        return [dict(zip(HISTORY, row + [""] * (len(HISTORY) - len(row)))) for row in values if any(row)]

    def add_history(self, events):
        """events: [{"Event": "SUGGESTED" or "REJECTED", "Product ID", "Title", "Photo fingerprints"}]"""
        if not events:
            return
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
        self._append(self.historytab, [[
            stamp, e["Event"], str(e["Product ID"]), str(e.get("Title", "")),
            f"https://www.aliexpress.com/item/{e['Product ID']}.html", e.get("Photo fingerprints", ""),
            e.get("Photos", ""), e.get("Code", ""),
        ] for e in events], how="RAW")

    def store_index(self):
        """{store product ID: {"key": which photos were fingerprinted, "prints": "... | ..."}}"""
        try:
            values = self.book.worksheet("Store index").get_all_values()[1:]
        except gspread.WorksheetNotFound:
            return {}
        return {row[0]: {"key": row[3], "prints": row[4]} for row in values if len(row) >= 5 and row[0]}

    def save_store_index(self, rows):
        try:
            ws = self.book.worksheet("Store index")
            ws.clear()
        except gspread.WorksheetNotFound:
            ws = self.book.add_worksheet(title="Store index", rows=len(rows) + 1, cols=len(INDEX))
            self.book.batch_update({"requests": [{"updateSheetProperties": {
                "properties": {"sheetId": ws.id, "hidden": True}, "fields": "hidden"}}]})
        if ws.row_count < len(rows) + 1:
            ws.add_rows(len(rows) + 1 - ws.row_count)
        ws.update(values=[INDEX] + rows, range_name="A1", value_input_option="RAW")

    def set_many(self, updates):
        """{row number: {column: value}} in as few writes as Google allows."""
        cells = [{"range": f"{_letter(COL[name])}{n}", "values": [[value]]}
                 for n, fields in updates.items() for name, value in fields.items()]
        for i in range(0, len(cells), 400):
            self.review.batch_update(cells[i:i + 400], value_input_option="USER_ENTERED")

    def plain_columns(self, names):
        """Make sure these columns hold plain text, not tick boxes; clear stray TRUE/FALSE."""
        reqs = [{"setDataValidation": {"range": {"sheetId": self.review.id, "startRowIndex": 1,
                                                 "startColumnIndex": COL[n] - 1, "endColumnIndex": COL[n]}}} for n in names]
        self.book.batch_update({"requests": reqs})
        stray = {}
        for i, row in self.rows():
            for n in names:
                if row.get(n, "").strip().upper() in ("TRUE", "FALSE"):
                    stray.setdefault(i, {})[n] = ""
        if stray:
            self.set_many(stray)

    def rules(self, reset=False):
        """The rulebook: the Rules tab, created with the starting rules the first time."""
        from .rulebook import HEADERS as RULE_HEADERS, START
        try:
            ws = self.book.worksheet("Rules")
            if reset:
                self.book.del_worksheet(ws)
                raise gspread.WorksheetNotFound("Rules")
        except gspread.WorksheetNotFound:
            ws = self.book.add_worksheet(title="Rules", rows=300, cols=len(RULE_HEADERS))
            ws.update(values=[RULE_HEADERS] + [list(r) for r in START], range_name="A1")
            self.book.batch_update({"requests": [_width(ws.id, 0, 110), _width(ws.id, 1, 620), _width(ws.id, 2, 220)]})
        values = ws.get_all_values()[1:]
        from .rulebook import REPLACED
        cells = [{"range": f"B{n}", "values": [[REPLACED[r[1].strip()]]]}
                 for n, r in enumerate(values, start=2) if len(r) > 1 and r[1].strip() in REPLACED]
        if cells:                                   # a rule the owner has since changed
            ws.batch_update(cells)
            values = ws.get_all_values()[1:]
        return [(r[0], r[1]) for r in values if len(r) > 1 and r[1].strip()]

    def update_theme_rules(self, wanted):
        """wanted: theme name -> rule text. A rule the theme settings wrote ('Owner (theme settings)')
        follows the settings when they change (Dec 13: four shows added to Anime). Owner-written rules stay."""
        ws = self.book.worksheet("Rules")
        cells = []
        for n, r in enumerate(ws.get_all_values()[1:], start=2):
            if len(r) > 2 and r[2].strip() == "Owner (theme settings)":
                for name, text in wanted.items():
                    if r[1].startswith(f"{name} theme:") and r[1].strip() != text:
                        cells.append({"range": f"B{n}", "values": [[text]]})
        if cells:
            ws.batch_update(cells)
        return len(cells)

    def add_rules(self, rows):
        """Append rules (area, rule, why, added) to the Rules tab."""
        if rows:
            self.rules()
            self._append(self.book.worksheet("Rules"), [list(r) for r in rows])

    def overrides(self, last=40):
        try:
            ws = self.book.worksheet("Overrides")
        except gspread.WorksheetNotFound:
            return []
        values = ws.get_all_values()[1:]
        return [dict(zip(OVERRIDES, r + [""] * len(OVERRIDES))) for r in values[-last:]]

    def add_overrides(self, rows):
        if rows:
            ws = self._tab("Overrides", OVERRIDES)
            self._append(ws, [[r.get(h, "") for h in OVERRIDES] for r in rows])

    def set(self, row_number, fields):
        """fields: {"Status": "...", "Store link": "..."}"""
        cells = [{"range": f"{_letter(COL[name])}{row_number}", "values": [[value]]}
                 for name, value in fields.items()]
        self.review.batch_update(cells, value_input_option="USER_ENTERED")

    def replace_tab(self, title, rows):
        """Write a small report tab from scratch."""
        try:
            ws = self.book.worksheet(title)
            ws.clear()
        except gspread.WorksheetNotFound:
            ws = self.book.add_worksheet(title=title, rows=max(len(rows) + 10, 50), cols=max(len(rows[0]), 5))
        ws.update(values=rows, range_name="A1")

    def log(self, job, message):
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
        print(f"[{job}] {message}")
        try:
            self.logtab.append_row([stamp, job, message[:1000]], value_input_option="RAW")
        except Exception as e:  # logging must never break a run
            print(f"(could not write log to sheet: {e})")


class DrySheet:
    """Stand-in used by test runs. It reads the real sheet, so a test sees the same products
    and memory a real run would, but nothing is written to Review or History. (The store's
    photo index is still saved: it only describes the store, and saves the next run the work.)"""

    def __init__(self, real=None):
        self.real = real

    def replace_tab(self, title, rows):
        print(f"(test run: {title} tab not written, {len(rows) - 1} lines)")

    def add_set_aside(self, items):
        print(f"(test run: {len(items)} Set aside rows not written)")

    def set_aside_rows(self):
        return self.real.set_aside_rows() if self.real else []

    def remove_set_aside(self, numbers):
        pass

    def remove_review_rows(self, numbers):
        pass

    def move_finished(self):
        return 0, 0

    def rows(self):
        return self.real.rows() if self.real else []

    def product_ids(self):
        return self.real.product_ids() if self.real else set()

    def take_rejected(self):
        return []

    def history(self):
        return self.real.history() if self.real else []

    def add_history(self, events):
        print(f"(test run: {len(events)} History lines not written)")

    def store_index(self):
        return self.real.store_index() if self.real else {}

    def save_store_index(self, rows):
        if self.real:
            self.real.save_store_index(rows)

    def add_rows(self, rows):
        dump_debug("rows", rows)
        for r in rows:
            data = json.loads(r["Data"])
            print("=" * 78)
            for label in ("Title", "Design", "Price", "Cost+Ship", "Margin", "Fit", "Orders", "Rating", "Clean photos",
                          "Brand risk", "AI note", "Category", "Tags", "Similar in store", "Keyword", "SEO title",
                          "Meta description"):
                print(f"{label:17}: {str(r.get(label, '')).lstrip(chr(39)).replace(chr(10), ' | ')}")
            print(f"{'URL slug':17}: {data['seo']['slug']}")
            print(f"{'Short description':17}: {data['seo']['short_description']}")
            print(f"{'Description':17}: {data['seo']['description_html']}")
            for url in data["gallery"][:3]:
                print(f"{'Photo alt text':17}: {data['alts'].get(url, '')}")

    def set_many(self, updates):
        for n, fields in updates.items():
            self.set(n, fields)

    def plain_columns(self, names):
        pass

    def rules(self, reset=False):
        return self.real.rules() if self.real else []

    def overrides(self, last=40):
        return self.real.overrides(last) if self.real else []

    def add_rules(self, rows):
        pass

    def update_theme_rules(self, wanted):
        return 0

    def add_overrides(self, rows):
        print(f"(test run: {len(rows)} overrides would be recorded)")

    def set(self, row_number, fields):
        shown = {k: str(v).lstrip("'")[:110] for k, v in fields.items() if k in ("Status", "Title", "Price", "Tags", "Similar in store", "Claude's call", "Why", "Category")}
        print(f"(test run: row {row_number} would become {shown})")

    def log(self, job, message):
        print(f"[{job}] {message}")
