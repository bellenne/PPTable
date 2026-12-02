"""Запись новых заказов в «Заказы», «Состав заказа поштучно» и «Макеты».

Правила, защищающие ручной ввод:
  * существующие строки никогда не меняются — только новые строки внизу;
  * заказ, номер которого уже есть в «Заказах» (внесён вручную или раньше), пропускается;
  * пишем только в колонки ручного ввода, формулы не трогаем;
  * строка считается свободной, только если ВСЕ её колонки ручного ввода пустые
    (недописанная вручную строка будет пропущена);
  * прямо перед записью свободность строк проверяется ещё раз;
  * все три вкладки пишутся одним запросом — заказ не может записаться частично.
"""
from __future__ import annotations

import datetime as dt
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import layout as L
from .config import Config
from .layout import SheetLayout
from .library import Library, copy_file, safe_filename
from .models import Order, norm_order_number
from .notify import alert
from .sheets import SheetGateway, a1, column_values
from .state import State

log = logging.getLogger(__name__)


class LayoutError(RuntimeError):
    pass


class RowsTakenError(LayoutError):
    """Строки заняли вручную, пока готовились к записи. Не сбой — просто повторим в следующий запуск."""


def serial_date(d: dt.date) -> int:
    return (d - dt.date(1899, 12, 30)).days


@dataclass
class Plan:
    orders: list[Order] = field(default_factory=list)
    cells: list[tuple[str, str, int, object]] = field(default_factory=list)
    blocks: dict[str, tuple[int, int]] = field(default_factory=dict)   # лист -> (первая, последняя строка)
    jobs: list[dict] = field(default_factory=list)


class Importer:
    def __init__(self, gw: SheetGateway, cfg: Config, state: State, today: dt.date | None = None, stock=None):
        """stock: sgp.Stock — сначала берём со склада готовой продукции, остальное в производство."""
        self.gw, self.cfg, self.state = gw, cfg, state
        self.today = today or dt.date.today()
        self.stock = stock

    # ---------- проверки ----------
    def check_headers(self) -> None:
        for lay in (L.ORDERS, L.ITEMS, L.MAKETY):
            cols = sorted(lay.headers, key=L.col_to_idx)
            last = cols[-1]
            row = self.gw.get([a1(lay.title, f"A{lay.header_row}:{last}{lay.header_row}")])[0]
            row = row[0] if row else []
            for col, expected in lay.headers.items():
                i = L.col_to_idx(col) - 1
                actual = row[i] if i < len(row) else ""
                if L.norm_header(actual) != L.norm_header(expected):
                    raise LayoutError(f"«{lay.title}» {col}{lay.header_row}: ожидался заголовок "
                                      f"«{expected}», а там «{actual}». Раскладка колонок изменилась — "
                                      f"обновите pptable/layout.py")

    # ---------- отбор заказов ----------
    def existing_orders(self) -> set[str]:
        lay = L.ORDERS
        col = self.gw.get([a1(lay.title, f"{lay.key_col}{lay.first_data_row}:{lay.key_col}")])[0]
        return {norm_order_number(v) for v in column_values(col, lay.first_data_row).values()}

    def item_type(self, source: str, category: str, article: str):
        """Тип товара, к которому относится позиция: категория маркетплейса + формат артикула."""
        cat = category.strip().lower()
        for t in self.cfg.types:
            if not t.enabled:
                continue
            cats = t.wb_categories if source == "wb" else t.ozon_categories
            if cat in {c.strip().lower() for c in cats} and t.matches_article(article):
                return t
        return None

    def reject_reason(self, o: Order) -> tuple[str, bool] | None:
        """(причина, обычная ли ситуация) или None, если все позиции подходят.

        Попутно проставляет каждой позиции её тип (it.ptype). «Обычная» — товар не из тех,
        что ведёт сервис (футболки, пазлы, другие картины): о таких в чат не пишем.
        """
        if not o.items:
            return "нет товаров", False
        for it in o.items:
            if not it.article:
                return "нет артикула", False
            if not it.category:
                return f"{it.article}: не удалось определить категорию товара", False
            t = self.item_type(o.source, it.category, it.article)
            if t is None:
                return f"{it.article}: «{it.category}» — этот товар сервис не ведёт", True
            if it.size is None:
                return f"{it.article}: в артикуле нет размера ШxВ", False
            if it.qty < 1:
                return f"{it.article}: количество {it.qty}", False
            it.ptype = t.key
        return None

    def select(self, fetched: list[Order]) -> list[Order]:
        existing = self.existing_orders()
        out, seen = [], set()
        for o in fetched:
            key = norm_order_number(o.number)
            if key in existing or key in seen:
                continue  # уже в таблице (в т.ч. внесён вручную) — не трогаем
            rejected = self.reject_reason(o)
            if rejected:
                reason, normal = rejected
                if self.state.note_skipped(key, reason):
                    # товар, который сервис не ведёт, — обычная ситуация, в чат не шлём; остальные причины — шлём
                    log.warning("Заказ %s (%s) пропущен, внесите вручную при необходимости: %s",
                                key, o.source, reason, extra={} if normal else alert(f"skip:{key}"))
                continue
            seen.add(key)
            out.append(o)
        return out

    # ---------- поиск места ----------
    def _input_rows_free(self, lay: SheetLayout, start: int, end: int) -> list[bool]:
        ranges = [a1(lay.title, f"{c}{start}:{c}{end}") for c in lay.input_cols]
        res = self.gw.get(ranges)
        free = [True] * (end - start + 1)
        for colvals in res:
            for i, r in enumerate(colvals):
                if r and r[0] not in ("", None):
                    free[i] = False
        return free

    def find_block(self, lay: SheetLayout, n: int) -> int:
        """Первая строка после последнего заказа, с которой идут n полностью пустых строк."""
        key = self.gw.get([a1(lay.title, f"{lay.key_col}{lay.first_data_row}:{lay.key_col}")])[0]
        filled = column_values(key, lay.first_data_row)
        start = max(filled, default=lay.first_data_row - 1) + 1
        window = n + 200
        while True:
            free = self._input_rows_free(lay, start, start + window - 1)
            run = 0
            for i, ok in enumerate(free):
                run = run + 1 if ok else 0
                if run == n:
                    return start + i - n + 1
            start += window - run  # продолжаем с начала текущей пустой серии
            if start > 2_000_000:
                raise LayoutError(f"«{lay.title}»: не нашёл {n} свободных строк")

    def ensure_formulas(self, lay: SheetLayout, last_needed: int) -> None:
        """Проверяет, что формулы протянуты до нужной строки; если нет — протягивает с запасом."""
        probe = self.gw.get([a1(lay.title, f"{lay.formula_probe_col}{lay.first_data_row}:{lay.formula_probe_col}")],
                            formulas=True)[0]
        last_f = max((lay.first_data_row + i for i, r in enumerate(probe)
                      if r and isinstance(r[0], str) and r[0].startswith("=")), default=0)
        if last_f >= last_needed:
            if last_f - last_needed < self.cfg.formula_buffer_rows // 5:
                log.warning("«%s»: формулы протянуты до строки %d, осталось мало запаса", lay.title, last_f,
                            extra=alert(f"warn:formulas:{lay.title}", every_hours=24))
            return
        if last_f == 0:
            raise LayoutError(f"«{lay.title}»: не нашёл строк с формулами в колонке {lay.formula_probe_col}")
        if not all(self._input_rows_free(lay, last_f, last_f)):
            raise LayoutError(f"«{lay.title}»: последняя строка с формулами {last_f} заполнена — "
                              f"протяните формулы вручную")
        upto = last_needed + self.cfg.formula_buffer_rows
        if self.cfg.dry_run:
            log.info("[dry-run] «%s»: протянул бы формулы со строки %d до %d", lay.title, last_f, upto)
            return
        self.gw.extend_with_row(lay.title, last_f, upto)

    # ---------- план записи ----------
    def build_plan(self, orders: list[Order]) -> Plan:
        plan = Plan(orders=orders)
        if not orders:
            return plan
        r = self.cfg.rules
        n_orders = len(orders)
        # каждый экземпляр — отдельная позиция: 3 шт. одного артикула = позиции 1, 2, 3,
        # у каждой своя строка в «Составе» и в «Макетах» и свой файл на печать
        n_items = sum(it.qty for o in orders for it in o.items)

        ro = self.find_block(L.ORDERS, n_orders)
        ri = self.find_block(L.ITEMS, n_items)
        rm = self.find_block(L.MAKETY, n_items)
        plan.blocks = {L.ORDERS.title: (ro, ro + n_orders - 1), L.ITEMS.title: (ri, ri + n_items - 1),
                       L.MAKETY.title: (rm, rm + n_items - 1)}
        today = serial_date(self.today)
        c = plan.cells
        for o in orders:
            T = L.ORDERS.title
            c += [(T, L.ORD_NUMBER, ro, o.number), (T, L.ORD_DATE, ro, today), (T, L.ORD_URGENT, ro, r.urgent),
                  (T, L.ORD_CLIENT, ro, o.client), (T, L.ORD_DIRECTION, ro, r.direction)]
            if r.source_mark_column:
                c.append((T, r.source_mark_column, ro, r.source_mark_value))
            ro += 1
            pos = 0
            for it in o.items:
                t = self.cfg.type(it.ptype)
                w, h = it.size
                for _ in range(it.qty):  # поштучно: позиция на каждый экземпляр
                    pos += 1
                    T = L.ITEMS.title
                    c += [(T, L.ITM_ORDER, ri, o.number), (T, L.ITM_POS, ri, pos),
                          (T, L.ITM_ARTICLE, ri, it.article),
                          (T, L.ITM_TYPE, ri, t.product_type), (T, L.ITM_MATERIAL, ri, t.material),
                          (T, L.ITM_WIDTH, ri, w), (T, L.ITM_HEIGHT, ri, h), (T, L.ITM_LAYOUTS, ri, 1)]
                    if t.position_comment:
                        c.append((T, L.ITM_COMMENT, ri, t.position_comment))
                    if it.price is not None:
                        c.append((T, L.ITM_PRICE, ri, it.price))
                    ri += 1
                    item_id = f"{norm_order_number(o.number)}-{pos}"   # = формула H «Состава»: F&"-"&G
                    T = L.MAKETY.title
                    c.append((T, L.MK_ID, rm, item_id))
                    if t.layout_margin_cm is not None:
                        # для картин размер макета таблица не считает — дизайнеры вписывают его вручную
                        # (изделие + припуск: 70x110 -> 83x123); делаем так же
                        c += [(T, L.MK_WIDTH, rm, w + t.layout_margin_cm), (T, L.MK_HEIGHT, rm, h + t.layout_margin_cm)]
                    plan.jobs.append({"id": item_id, "order": norm_order_number(o.number), "pos": pos,
                                      "article": it.article, "type": t.key})
                    rm += 1
        return plan

    def apply(self, plan: Plan) -> None:
        if not plan.orders:
            return
        for lay in (L.ORDERS, L.ITEMS, L.MAKETY):
            self.ensure_formulas(lay, plan.blocks[lay.title][1])
        # повторная проверка прямо перед записью: вдруг кто-то начал вводить в эти строки
        for lay in (L.ORDERS, L.ITEMS, L.MAKETY):
            s, e = plan.blocks[lay.title]
            if not all(self._input_rows_free(lay, s, e)):
                raise RowsTakenError(f"«{lay.title}» строки {s}-{e} успели заполнить вручную — "
                                  f"пропускаю запись, повторю в следующий запуск")
        if self.cfg.dry_run:
            log.info("[dry-run] записал бы %d заказов: %s", len(plan.orders), plan.blocks)
            for cell in plan.cells:
                log.debug("[dry-run]   %s!%s%d = %r", *cell)
            return
        self.gw.write(plan.cells)
        for j in plan.jobs:
            self.state.add_job(**j)
        if self.cfg.ozon_auto_ship:
            for o in plan.orders:
                if o.source == "ozon":
                    # «Собрать» — когда скопированы макеты всех позиций (см. Shipper)
                    self.state.ship[norm_order_number(o.number)] = {
                        "positions": sum(it.qty for it in o.items), "done": [], "created": time.time(), "attempts": 0}
        self.state.save()
        log.info("Записано заказов: %d (%s)", len(plan.orders),
                 ", ".join(f"{k}: {s}-{e}" for k, (s, e) in plan.blocks.items()))

    def run(self, fetched: list[Order]) -> Plan:
        self.check_headers()
        orders = self.select(fetched)
        if self.stock is not None and orders:
            orders = self.stock.apply(orders)
        log.info("Новых заказов к записи: %d", len(orders))
        plan = self.build_plan(orders)
        self.apply(plan)
        return plan


# ---------- копирование макетов ----------
class _Retry(Exception):
    pass


class Copier:
    """Копирует макет и миниатюру из библиотеки в папку печати и отмечает «Готов к RIP».

    Работает по очереди заданий из state.json, поэтому переживает перезапуски:
    если файла ещё нет в библиотеке, попытки повторяются retry_hours часов.
    """

    def __init__(self, gw: SheetGateway, cfg: Config, state: State, libraries: "dict[str, Library] | Library",
                 today: dt.date | None = None, now: float | None = None):
        """libraries: {тип товара: Library}; одна Library — для всех типов (удобно в тестах)."""
        self.gw, self.cfg, self.state, self.libraries = gw, cfg, state, libraries
        self.today = today or dt.date.today()
        self.now = now

    def _lib(self, type_key: str) -> Library:
        if isinstance(self.libraries, dict):
            return self.libraries[self.cfg.type(type_key).key]
        return self.libraries

    def _ship_progress(self, job: dict, copied: bool, reason: str = "") -> None:
        entry = self.state.ship.get(job["order"])
        if entry is None:
            return
        if copied:
            if job["pos"] not in entry["done"]:
                entry["done"].append(job["pos"])
        else:
            entry["blocked"] = reason

    def _locate(self) -> dict[str, tuple[int, object, object, object]]:
        """ID товара -> (строка, Название макета, Отклонен, Готов к RIP) для строк из очереди."""
        lay = L.MAKETY
        ids = column_values(self.gw.get([a1(lay.title, f"{L.MK_ID}{lay.first_data_row}:{L.MK_ID}")])[0],
                            lay.first_data_row)
        wanted = {j["id"] for j in self.state.jobs}
        rows: dict[str, int] = {}
        for row, v in ids.items():
            k = str(v).strip()
            if k in wanted:
                rows.setdefault(k, row)
        if not rows:
            return {}
        ranges = []
        for row in rows.values():
            ranges += [a1(lay.title, f"{c}{row}") for c in (L.MK_NAME, L.MK_REJECTED, L.MK_READY)]
        res = self.gw.get(ranges)
        val = lambda x: x[0][0] if x and x[0] else None  # noqa: E731
        out = {}
        for i, (k, row) in enumerate(rows.items()):
            out[k] = (row, val(res[3 * i]), val(res[3 * i + 1]), val(res[3 * i + 2]))
        return out

    def run(self) -> None:
        if not self.state.jobs:
            return
        now = self.now or time.time()
        f = self.cfg.files
        day = self.today.strftime(f.date_folder_format)
        info = self._locate()
        lay = L.MAKETY
        cells, keep = [], []
        for job in self.state.jobs:
            job["attempts"] += 1
            try:
                if job["id"] not in info:
                    raise _Retry(f"строка {job['id']} не найдена в «Макетах»")
                row, name, rejected, ready = info[job["id"]]
                if rejected is True:
                    log.info("%s: макет отклонён — не копирую", job["id"])
                    self._ship_progress(job, False, "макет отклонён")
                    continue
                if not name:
                    raise _Retry(f"«Название макета» в строке {row} пустое")
                t = self.cfg.type(job.get("type", ""))
                files = self._lib(t.key).find(job["article"])
                if files is None:
                    raise _Retry(f"макет {job['article']} не найден в библиотеке")
                dest = Path(t.dest_root) / day
                main_dst = dest / (safe_filename(name) + files.main.suffix.lower())
                mini_dst = None
                if t.copy_miniature and files.miniature is not None:
                    mini_dst = dest / (safe_filename(f"{job['order']} поз {job['pos']}")
                                       + files.miniature.suffix.lower())
                if self.cfg.dry_run:
                    log.info("[dry-run] %s -> %s", files.main, main_dst)
                    if mini_dst:
                        log.info("[dry-run] %s -> %s", files.miniature, mini_dst)
                    keep.append(job)
                    continue
                copy_file(files.main, main_dst)
                if mini_dst:
                    copy_file(files.miniature, mini_dst)
                elif t.copy_miniature:
                    log.warning("%s: в папке %s нет миниатюры", job["id"], files.main.parent,
                                extra=alert(f"mini:{job['id']}"))
                if f.mark_ready_for_rip and ready is not True:
                    cells += [(lay.title, L.MK_READY, row, True),
                              (lay.title, L.MK_DATE, row, serial_date(self.today))]
                log.info("%s: скопирован «%s»", job["id"], main_dst.name)
                self._ship_progress(job, True)
            except _Retry as e:
                job["last_error"] = str(e)
                if now - job["created"] > f.retry_hours * 3600:
                    log.error("%s: бросаю попытки — %s. Макет нужно подготовить вручную", job["id"], e,
                              extra=alert(f"mk-drop:{job['id']}"))
                    self._ship_progress(job, False, f"позиция {job['pos']}: {e}")
                else:
                    if job["attempts"] == 1:
                        # в чат — только «нет макета в библиотеке»: остальное обычно проходит само
                        log.warning("%s: %s — повторю позже", job["id"], e,
                                    extra=alert(f"mk:{job['id']}") if "библиотеке" in str(e) else {})
                    keep.append(job)
            except OSError as e:
                job["last_error"] = str(e)
                log.error("%s: ошибка копирования: %s", job["id"], e, extra=alert("err:copy"))
                keep.append(job)
        if self.cfg.dry_run:
            return
        if cells:
            self.gw.write(cells)
        self.state.jobs = keep
        self.state.save()
