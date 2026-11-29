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
    "AliExpress", "Product ID", "Category", "Store link", "Found", "Data",
]
COL = {h: i + 1 for i, h in enumerate(HEADERS)}
WIDTHS = {"Image": 110, "Title": 260, "AI note": 220, "SEO title": 260, "Meta description": 340, "Keyword": 160}


def _letter(n):
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


class Sheet:
    def __init__(self, service_account_json, sheet_id):
        creds = Credentials.from_service_account_info(
            json.loads(service_account_json), scopes=["https://www.googleapis.com/auth/spreadsheets"])
        self.book = gspread.authorize(creds).open_by_key(sheet_id)
        self.review = self._tab("Review", HEADERS, setup=self._format_review)
        self.logtab = self._tab("Log", ["Time (UTC)", "Job", "Message"])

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

    def _format_review(self, ws):
        sid = ws.id

        def width(index, pixels):
            return {"updateDimensionProperties": {
                "range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": index, "endIndex": index + 1},
                "properties": {"pixelSize": pixels}, "fields": "pixelSize"}}

        data_col = COL["Data"] - 1
        requests_ = [
            {"updateSheetProperties": {"properties": {"sheetId": sid, "gridProperties": {"frozenRowCount": 1, "frozenColumnCount": 4}},
                                       "fields": "gridProperties.frozenRowCount,gridProperties.frozenColumnCount"}},
            {"setDataValidation": {"range": {"sheetId": sid, "startRowIndex": 1, "endRowIndex": 1000,
                                             "startColumnIndex": 0, "endColumnIndex": 1},
                                   "rule": {"condition": {"type": "BOOLEAN"}}}},
            {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "ROWS", "startIndex": 1, "endIndex": 1000},
                                           "properties": {"pixelSize": 100}, "fields": "pixelSize"}},
            {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": data_col, "endIndex": data_col + 1},
                                           "properties": {"hiddenByUser": True}, "fields": "hiddenByUser"}},
            {"repeatCell": {"range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": 1},
                            "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                            "fields": "userEnteredFormat.textFormat.bold"}},
            {"repeatCell": {"range": {"sheetId": sid, "startRowIndex": 1, "endRowIndex": 1000},
                            "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP", "verticalAlignment": "MIDDLE"}},
                            "fields": "userEnteredFormat.wrapStrategy,userEnteredFormat.verticalAlignment"}},
        ]
        requests_ += [width(COL[name] - 1, px) for name, px in WIDTHS.items()]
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
    def add_rows(self, rows):
        if not rows:
            return
        values = [[r.get(h, "") for h in HEADERS] for r in rows]
        self.review.append_rows(values, value_input_option="USER_ENTERED", table_range="A1")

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
                          "Brand risk", "AI note", "Category", "Keyword", "SEO title", "Meta description"):
                print(f"{label:17}: {str(r.get(label, '')).lstrip(chr(39))}")
            print(f"{'URL slug':17}: {data['seo']['slug']}")
            print(f"{'Tags':17}: {', '.join(data['seo']['tags'])}")
            print(f"{'Short description':17}: {data['seo']['short_description']}")
            print(f"{'Description':17}: {data['seo']['description_html']}")
            for url in data["gallery"][:3]:
                print(f"{'Photo alt text':17}: {data['alts'].get(url, '')}")

    def set(self, row_number, fields):
        pass

    def log(self, job, message):
        print(f"[{job}] {message}")
