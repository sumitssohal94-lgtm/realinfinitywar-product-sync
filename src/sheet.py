"""The Google Sheet where suggestions are reviewed and approved."""
import json
from datetime import datetime, timezone

import gspread
from google.oauth2.service_account import Credentials

from .util import dump_debug

HEADERS = [
    "Approve", "Status", "Image", "Title", "Price", "Cost+Ship", "Margin", "Fit",
    "Orders", "Rating", "Store", "Clean photos", "Brand risk", "AI note",
    "SEO title", "Meta description", "Keyword",
    "AliExpress", "Product ID", "Category", "Tags", "Store link", "Found", "Data",
]
COL = {h: i + 1 for i, h in enumerate(HEADERS)}
WIDTHS = {"Image": 110, "Title": 260, "AI note": 220, "SEO title": 260, "Meta description": 340, "Keyword": 160,
          "Category": 240, "Tags": 220}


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
        self.book = gspread.authorize(creds).open_by_key(sheet_id)
        self._add_new_columns()
        self.review = self._tab("Review", HEADERS, setup=self._format_review)
        self.logtab = self._tab("Log", ["Time (UTC)", "Job", "Message"])
        self._tidy()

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
            return
        inserts = []
        for i, name in enumerate(HEADERS):
            if i < len(header) and header[i] == name:
                continue
            if name in header:
                return                                   # columns were moved by hand; leave the sheet alone
            inserts.append({"insertDimension": {
                "range": {"sheetId": ws.id, "dimension": "COLUMNS", "startIndex": i, "endIndex": i + 1},
                "inheritFromBefore": i > 0}})
            header.insert(i, name)
        if inserts:
            self.book.batch_update({"requests": inserts + [_width(ws.id, COL[n] - 1, px) for n, px in WIDTHS.items()]})
            ws.update(values=[HEADERS], range_name="A1")

    def _format_review(self, ws):
        sid = ws.id
        data_col = COL["Data"] - 1
        requests_ = [
            {"updateSheetProperties": {"properties": {"sheetId": sid, "gridProperties": {"frozenRowCount": 1, "frozenColumnCount": 4}},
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
        if end > self.review.row_count:
            self.review.add_rows(end - self.review.row_count)
        values = [[r.get(h, "") for h in HEADERS] for r in rows]
        self.review.update(values=values, range_name=f"A{start}", value_input_option="USER_ENTERED")
        sid = self.review.id
        self.book.batch_update({"requests": [
            {"setDataValidation": {"range": {"sheetId": sid, "startRowIndex": start - 1, "endRowIndex": end,
                                             "startColumnIndex": 0, "endColumnIndex": 1},
                                   "rule": {"condition": {"type": "BOOLEAN"}}}},
            {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "ROWS", "startIndex": start - 1, "endIndex": end},
                                           "properties": {"pixelSize": 100}, "fields": "pixelSize"}},
            {"repeatCell": {"range": {"sheetId": sid, "startRowIndex": start - 1, "endRowIndex": end},
                            "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP", "verticalAlignment": "MIDDLE"}},
                            "fields": "userEnteredFormat.wrapStrategy,userEnteredFormat.verticalAlignment"}},
        ]})

    def set(self, row_number, fields):
        """fields: {"Status": "...", "Store link": "..."}"""
        cells = [{"range": f"{_letter(COL[name])}{row_number}", "values": [[value]]}
                 for name, value in fields.items()]
        self.review.batch_update(cells, value_input_option="USER_ENTERED")

    def log(self, job, message):
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
        print(f"[{job}] {message}")
        try:
            self.logtab.append_row([stamp, job, message[:1000]], value_input_option="RAW")
        except Exception as e:  # logging must never break a run
            print(f"(could not write log to sheet: {e})")


class DrySheet:
    """Stand-in used by test runs: nothing is written to Google Sheets."""

    def rows(self):
        return []

    def product_ids(self):
        return set()

    def add_rows(self, rows):
        dump_debug("rows", rows)
        for r in rows:
            data = json.loads(r["Data"])
            print("=" * 78)
            for label in ("Title", "Price", "Cost+Ship", "Margin", "Fit", "Orders", "Rating", "Clean photos",
                          "Brand risk", "AI note", "Category", "Tags", "Keyword", "SEO title", "Meta description"):
                print(f"{label:17}: {str(r.get(label, '')).lstrip(chr(39)).replace(chr(10), ' | ')}")
            print(f"{'URL slug':17}: {data['seo']['slug']}")
            print(f"{'Short description':17}: {data['seo']['short_description']}")
            print(f"{'Description':17}: {data['seo']['description_html']}")
            for url in data["gallery"][:3]:
                print(f"{'Photo alt text':17}: {data['alts'].get(url, '')}")

    def set(self, row_number, fields):
        pass

    def log(self, job, message):
        print(f"[{job}] {message}")
