"""Имитация Google Sheets в памяти для тестов."""
import re

from pptable.layout import col_to_idx, idx_to_col

A1 = re.compile(r"^'(?P<t>(?:[^']|'')+)'!(?P<c1>[A-Z]+)(?P<r1>\d+)(?::(?P<c2>[A-Z]+)(?P<r2>\d*))?$")


class FakeSheets:
    def __init__(self, row_counts=None):
        self.cells: dict[str, dict[tuple[int, str], object]] = {}
        self.formula_rows: dict[str, int] = {}   # лист -> до какой строки протянуты формулы
        self.row_counts = row_counts or {}
        self.writes: list[list] = []
        self.extended: list[tuple] = []
        self.before_write = None  # хук для имитации «гонки» с человеком

    def set(self, sheet, col, row, val):
        self.cells.setdefault(sheet, {})[(row, col)] = val

    def val(self, sheet, col, row):
        return self.cells.get(sheet, {}).get((row, col))

    def _max_row(self, sheet):
        rows = [r for (r, _) in self.cells.get(sheet, {})]
        return max(rows + [self.formula_rows.get(sheet, 0), 1])

    def get(self, ranges, formulas=False):
        out = []
        for rng in ranges:
            m = A1.match(rng)
            assert m, rng
            t = m["t"].replace("''", "'")
            c1, r1 = m["c1"], int(m["r1"])
            c2 = m["c2"] or c1
            r2 = int(m["r2"]) if m["r2"] else (r1 if not m["c2"] else self._max_row(t))
            rows = []
            for r in range(r1, r2 + 1):
                row = []
                for ci in range(col_to_idx(c1), col_to_idx(c2) + 1):
                    col = idx_to_col(ci)
                    v = self.val(t, col, r)
                    if formulas and v is None and r <= self.formula_rows.get(t, 0) and col == self.probe.get(t):
                        v = "=FORMULA()"
                    row.append("" if v is None else v)
                while row and row[-1] == "":
                    row.pop()
                rows.append(row)
            while rows and not rows[-1]:
                rows.pop()
            out.append(rows)
        return out

    probe = {"Заказы": "A", "Состав заказа поштучно": "H", "Макеты": "H"}

    def write(self, cells):
        if self.before_write:
            self.before_write()
        self.writes.append(cells)
        for sheet, col, row, v in cells:
            self.set(sheet, col, row, v)

    def row_count(self, sheet):
        return self.row_counts.get(sheet, 1000)

    def extend_with_row(self, sheet, src_row, upto_row):
        self.extended.append((sheet, src_row, upto_row))
        self.formula_rows[sheet] = upto_row
