"""Доступ к Google Sheets. Интерфейс узкий, чтобы его было легко подменить в тестах."""
from __future__ import annotations

import logging
from typing import Protocol

from .layout import col_to_idx

log = logging.getLogger(__name__)


def a1(sheet: str, rng: str) -> str:
    return "'" + sheet.replace("'", "''") + "'!" + rng


class SheetGateway(Protocol):
    def get(self, ranges: list[str], formulas: bool = False) -> list[list[list]]: ...
    def write(self, cells: list[tuple[str, str, int, object]]) -> None: ...
    def row_count(self, sheet: str) -> int: ...
    def extend_with_row(self, sheet: str, src_row: int, upto_row: int) -> None: ...


def group_cells(cells: list[tuple[str, str, int, object]]) -> list[dict]:
    """(лист, колонка, строка, значение) -> диапазоны по колонкам из подряд идущих строк."""
    by_col: dict[tuple[str, str], dict[int, object]] = {}
    for sheet, col, row, val in cells:
        by_col.setdefault((sheet, col), {})[row] = val
    data = []
    for (sheet, col), rows in by_col.items():
        ordered = sorted(rows)
        start = prev = ordered[0]
        block = [rows[start]]
        for r in ordered[1:]:
            if r == prev + 1:
                block.append(rows[r])
            else:
                data.append({"range": a1(sheet, f"{col}{start}:{col}{prev}"), "values": [[v] for v in block]})
                start, block = r, [rows[r]]
            prev = r
        data.append({"range": a1(sheet, f"{col}{start}:{col}{prev}"), "values": [[v] for v in block]})
    return data


class GoogleSheets:
    def __init__(self, credentials_file: str, spreadsheet_id: str):
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        creds = service_account.Credentials.from_service_account_file(
            credentials_file, scopes=["https://www.googleapis.com/auth/spreadsheets"])
        self.api = build("sheets", "v4", credentials=creds, cache_discovery=False).spreadsheets()
        self.id = spreadsheet_id

    def _props(self) -> dict[str, dict]:
        meta = self.api.get(spreadsheetId=self.id, fields="sheets.properties").execute(num_retries=5)
        return {s["properties"]["title"]: s["properties"] for s in meta["sheets"]}

    def get(self, ranges: list[str], formulas: bool = False) -> list[list[list]]:
        res = self.api.values().batchGet(
            spreadsheetId=self.id, ranges=ranges,
            valueRenderOption="FORMULA" if formulas else "UNFORMATTED_VALUE",
            dateTimeRenderOption="SERIAL_NUMBER",
        ).execute(num_retries=5)
        return [vr.get("values", []) for vr in res.get("valueRanges", [])]

    def write(self, cells: list[tuple[str, str, int, object]]) -> None:
        if not cells:
            return
        # один запрос на всю пачку: заказ не может записаться "наполовину"
        body = {"valueInputOption": "RAW", "data": group_cells(cells)}
        self.api.values().batchUpdate(spreadsheetId=self.id, body=body).execute(num_retries=5)

    def row_count(self, sheet: str) -> int:
        return self._props()[sheet]["gridProperties"]["rowCount"]

    def extend_with_row(self, sheet: str, src_row: int, upto_row: int) -> None:
        """Протягивает строку-образец (формулы, проверки, формат) на строки src_row+1..upto_row.

        Вызывается только когда src_row — последняя строка с формулами и ниже неё нет данных.
        """
        p = self._props()[sheet]
        sid, rows, cols = p["sheetId"], p["gridProperties"]["rowCount"], p["gridProperties"]["columnCount"]
        reqs = []
        if rows < upto_row:
            reqs.append({"appendDimension": {"sheetId": sid, "dimension": "ROWS", "length": upto_row - rows}})
        reqs.append({"copyPaste": {
            "source": {"sheetId": sid, "startRowIndex": src_row - 1, "endRowIndex": src_row,
                       "startColumnIndex": 0, "endColumnIndex": cols},
            "destination": {"sheetId": sid, "startRowIndex": src_row, "endRowIndex": upto_row,
                            "startColumnIndex": 0, "endColumnIndex": cols},
            "pasteType": "PASTE_NORMAL",
        }})
        self.api.batchUpdate(spreadsheetId=self.id, body={"requests": reqs}).execute(num_retries=5)
        log.info("%s: формулы протянуты со строки %d до %d", sheet, src_row, upto_row)


def column_values(rows: list[list], first_row: int) -> dict[int, object]:
    """Значения одной колонки из ответа API -> {номер строки: значение} (пустые пропущены)."""
    out = {}
    for i, r in enumerate(rows):
        if r and r[0] not in ("", None):
            out[first_row + i] = r[0]
    return out


__all__ = ["SheetGateway", "GoogleSheets", "a1", "group_cells", "column_values", "col_to_idx"]
