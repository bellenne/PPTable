import datetime as dt
from pathlib import Path

import pytest

from pptable import layout as L
from pptable.config import Config, Files, Rules
from pptable.importer import Copier, Importer, LayoutError, serial_date
from pptable.library import Library
from pptable.models import Order, OrderItem, norm_order_number
from pptable.state import State
from tests.fake_sheets import FakeSheets

Z, S, M = L.ORDERS.title, L.ITEMS.title, L.MAKETY.title
TODAY = dt.date(2026, 11, 11)


def make_cfg(tmp_path, dry_run=False, **files):
    return Config(
        spreadsheet_id="x", credentials_file="x", wb_enabled=True, wb_token="", wb_client_name="WB FBS КАСТОМ КРАФТ",
        wb_lookback_days=3, wb_statuses=["new", "confirm"], ozon_enabled=True, ozon_client_id="", ozon_api_key="",
        ozon_client_name="OZON FBS SEBRELLE", ozon_statuses=["awaiting_packaging"], ozon_auto_ship=True, rules=Rules(),
        files=Files(library_root=str(tmp_path / "lib"), dest_root=str(tmp_path / "dest"), **files),
        dry_run=dry_run, state_file=tmp_path / "state.json", log_file=tmp_path / "log.txt",
        cache_dir=tmp_path / "cache", formula_buffer_rows=100)


def make_sheet():
    fs = FakeSheets()
    for lay in (L.ORDERS, L.ITEMS, L.MAKETY):
        for col, text in lay.headers.items():
            fs.set(lay.title, col, lay.header_row, text)
        fs.formula_rows[lay.title] = 500
    # уже есть: заказ WB (числом) и ручной заказ Ozon
    fs.set(Z, "B", 3, 5633347306.0)
    fs.set(Z, "H", 3, "WB FBS КАСТОМ КРАФТ")
    fs.set(Z, "B", 4, "0113683613-0066-1")
    # недописанная вручную строка 5: номер ещё не введён, но клиент уже есть
    fs.set(Z, "H", 5, "ИП Иванов")
    fs.set(S, "F", 4, 5633347306.0)
    fs.set(S, "G", 4, 1)
    fs.set(M, "C", 2, "5633347306-1")
    return fs


def wb(num, art="FFO-093_400x270", cat="Фотообои"):
    return Order("wb", num, "WB FBS КАСТОМ КРАФТ", [OrderItem(art, "Фотообои Цветы", 1, 4597.0, category=cat)])


def test_norm_order_number():
    assert norm_order_number(5.633347306e9) == "5633347306"
    assert norm_order_number("5633347306") == "5633347306"
    assert norm_order_number("0113683613-0066-1") == "0113683613-0066-1"
    assert norm_order_number(None) == ""


def test_size_from_article():
    assert OrderItem("BR-FLW-25_500x270", "", 1).size == (500, 270)
    assert OrderItem("OP-400x270_008", "", 1).size == (400, 270)
    assert OrderItem("NM2-BR02-002_200х170", "", 1).size == (200, 170)   # кириллическая х
    assert OrderItem("КРТ-ТЕСТ", "", 1).size is None


def test_existing_and_manual_orders_are_not_touched(tmp_path):
    fs = make_sheet()
    imp = Importer(fs, make_cfg(tmp_path), State(tmp_path / "s.json"), today=TODAY)
    fetched = [wb(5633347306),                                    # уже есть числом
               Order("ozon", "0113683613-0066-1", "OZON FBS SEBRELLE",
                     [OrderItem("ZN-03_200x270", "Фотообои", 1, category="Фотообои")]),  # внесён вручную
               wb(6246679571)]
    plan = imp.run(fetched)
    assert [o.number for o in plan.orders] == [6246679571]
    # строка 5 частично заполнена человеком — её пропускаем, пишем в 6
    assert fs.val(Z, "B", 6) == 6246679571
    assert fs.val(Z, "H", 5) == "ИП Иванов" and fs.val(Z, "B", 5) is None
    assert fs.val(Z, "C", 6) == serial_date(TODAY)
    assert fs.val(Z, "F", 6) is True
    assert fs.val(Z, "I", 6) == "Маркетплейсы"
    assert fs.val(Z, "S", 6) == "авто"
    # старые строки не переписывались
    written_rows = {(sh, r) for batch in fs.writes for sh, _, r, _ in batch}
    assert (Z, 3) not in written_rows and (Z, 4) not in written_rows and (Z, 5) not in written_rows
    # состав и макеты
    assert [fs.val(S, c, 5) for c in "FGJKLMNOP"] == [6246679571, 1, "М", "FFO-093_400x270", "Обои", "Песок",
                                                      400, 270, 1]
    assert fs.val(S, "AN", 5) == 4597.0
    assert fs.val(M, "C", 3) == "6246679571-1"
    assert len(fs.writes) == 1  # всё одним запросом


def test_ozon_quantities_expand_per_piece(tmp_path):
    fs = make_sheet()
    imp = Importer(fs, make_cfg(tmp_path), State(tmp_path / "s.json"), today=TODAY)
    o = Order("ozon", "0202182753-0141-5", "OZON FBS SEBRELLE",
              [OrderItem("ZN-03_200x270", "Фотообои флизелиновые", 2, category="Фотообои"),
               OrderItem("BR-PR-06_300x270", "Обои", 1, category="Фотообои")])
    imp.run([o])
    assert [(fs.val(S, "G", r), fs.val(S, "K", r)) for r in (5, 6, 7)] == [
        (1, "ZN-03_200x270"), (1, "ZN-03_200x270"), (2, "BR-PR-06_300x270")]
    assert fs.val(M, "C", 3) == "0202182753-0141-5-1" and fs.val(M, "C", 4) == "0202182753-0141-5-2"
    assert fs.val(M, "C", 5) is None


def test_non_wallpaper_order_is_skipped_entirely(tmp_path):
    fs = make_sheet()
    imp = Importer(fs, make_cfg(tmp_path), State(tmp_path / "s.json"), today=TODAY)
    mixed = Order("ozon", "1-1-1", "OZON FBS SEBRELLE",
                  [OrderItem("ZN-03_200x270", "Фотообои", 1, category="Фотообои"),
                   OrderItem("КРТ-10_70x110", "Модульная картина", 1, category="Картины")])
    no_category = wb(777, cat="")
    # название «обои», но категория другая — не берём
    sticker = wb(778, cat="Наклейки интерьерные")
    plan = imp.run([mixed, no_category, sticker])
    assert plan.orders == [] and fs.writes == []


def test_category_match_is_case_insensitive_and_per_marketplace(tmp_path):
    fs = make_sheet()
    cfg = make_cfg(tmp_path)
    cfg.rules.ozon_categories = ["Обои флизелиновые"]
    imp = Importer(fs, cfg, State(tmp_path / "s.json"), today=TODAY)
    oz_ok = Order("ozon", "5-5-5", "OZON FBS SEBRELLE", [OrderItem("ZN-03_200x270", "x", 1, category="обои ФЛИЗЕЛИНОВЫЕ")])
    oz_bad = Order("ozon", "6-6-6", "OZON FBS SEBRELLE", [OrderItem("ZN-03_200x270", "x", 1, category="Фотообои")])
    plan = imp.run([wb(1, cat="ФОТООБОИ"), oz_ok, oz_bad])
    assert [o.number for o in plan.orders] == [1, "5-5-5"]


def test_header_change_stops_everything(tmp_path):
    fs = make_sheet()
    fs.set(S, "K", 3, "Что-то другое")
    imp = Importer(fs, make_cfg(tmp_path), State(tmp_path / "s.json"), today=TODAY)
    with pytest.raises(LayoutError):
        imp.run([wb(1)])
    assert fs.writes == []


def test_rows_taken_by_human_before_write(tmp_path):
    fs = make_sheet()
    imp = Importer(fs, make_cfg(tmp_path), State(tmp_path / "s.json"), today=TODAY)
    imp.check_headers()
    plan = imp.build_plan(imp.select([wb(42)]))
    fs.set(S, "F", 5, "ручной")  # человек занял строку, пока мы готовились
    with pytest.raises(LayoutError):
        imp.apply(plan)
    assert fs.writes == []


def test_formulas_extended_when_running_out(tmp_path):
    fs = make_sheet()
    fs.formula_rows[S] = 5
    imp = Importer(fs, make_cfg(tmp_path), State(tmp_path / "s.json"), today=TODAY)
    o = Order("ozon", "9-9-9", "OZON FBS SEBRELLE", [OrderItem("ZN-03_200x270", "Фотообои", 3, category="Фотообои")])
    imp.run([o])
    assert fs.extended == [(S, 5, 7 + 100)]


def test_dry_run_writes_nothing(tmp_path):
    fs = make_sheet()
    st = State(tmp_path / "s.json")
    imp = Importer(fs, make_cfg(tmp_path, dry_run=True), st, today=TODAY)
    plan = imp.run([wb(1)])
    assert plan.orders and fs.writes == [] and st.jobs == []


# ---------- копирование ----------
def make_library(tmp_path):
    d = tmp_path / "lib" / "400x270" / "FFO-093_400x270"
    d.mkdir(parents=True)
    (d / "FFO-093_400x270.jpg").write_bytes(b"MAIN")
    (d / "миниатюра FFO-093_400x270.jpg").write_bytes(b"MINI")
    (d / "qr FFO-093_400x270.jpg").write_bytes(b"QR")
    return Library(tmp_path / "lib")


def test_copy_layout_and_mark_ready(tmp_path):
    fs = make_sheet()
    cfg = make_cfg(tmp_path)
    st = State(tmp_path / "s.json")
    Importer(fs, cfg, st, today=TODAY).run([wb(6246679571)])
    assert st.jobs and st.jobs[0]["id"] == "6246679571-1"
    # формула «Название макета» в таблице:
    name = "6246679571 поз 1 WB FBS КАСТОМ КРАФТ Обои FFO-093_400x270 400х270 Песок ID экз 337377 М"
    fs.set(M, "H", 3, name)
    Copier(fs, cfg, st, make_library(tmp_path), today=TODAY).run()
    day = tmp_path / "dest" / "11.11"
    assert (day / (name + ".jpg")).read_bytes() == b"MAIN"
    assert (day / "6246679571 поз 1.jpg").read_bytes() == b"MINI"
    assert sorted(p.name for p in day.iterdir()) == sorted([name + ".jpg", "6246679571 поз 1.jpg"])
    assert fs.val(M, "O", 3) is True and fs.val(M, "K", 3) == serial_date(TODAY)
    assert st.jobs == []


def test_missing_layout_is_retried_then_dropped(tmp_path):
    fs = make_sheet()
    cfg = make_cfg(tmp_path)
    st = State(tmp_path / "s.json")
    Importer(fs, cfg, st, today=TODAY).run([wb(5, art="NEW-001_300x270")])
    fs.set(M, "H", 3, "5 поз 1 ...")
    lib = make_library(tmp_path)
    created = st.jobs[0]["created"]
    Copier(fs, cfg, st, lib, today=TODAY, now=created + 3600).run()
    assert len(st.jobs) == 1 and "не найден" in st.jobs[0]["last_error"]
    assert fs.val(M, "O", 3) is None
    Copier(fs, cfg, st, lib, today=TODAY, now=created + 25 * 3600).run()
    assert st.jobs == []


def test_rejected_layout_not_copied(tmp_path):
    fs = make_sheet()
    cfg = make_cfg(tmp_path)
    st = State(tmp_path / "s.json")
    Importer(fs, cfg, st, today=TODAY).run([wb(6246679571)])
    fs.set(M, "H", 3, "x")
    fs.set(M, "N", 3, True)
    Copier(fs, cfg, st, make_library(tmp_path), today=TODAY).run()
    assert not (tmp_path / "dest").exists() and st.jobs == []


def test_library_tolerates_naming_variants(tmp_path):
    root = tmp_path / "lib"
    cases = {
        "500x270/OP_500х270_016": ["OP_500х270_016.jpg", "qr OP_500х270_016.jpg", "миниатюра OP_500х270_016.jpg",
                                   "OP_500х270_016_наклейка.jpg"],
        "500x270/ZN-05_500x270": ["ZN-05_500x270 (исправлено).jpg", "ZN-05_500x270_наклейка.jpg",
                                  "миниатюра ZN-05_500x270.jpg"],
        "400x270/NF-DET-02 _400x270": ["NF-DET-02 _400x270.jpg"],
        "400x270/BAD-1_400x270": ["a.jpg", "b.jpg"],
    }
    for d, files in cases.items():
        (root / d).mkdir(parents=True)
        for f in files:
            (root / d / f).write_bytes(b"x")
    lib = Library(root)
    f = lib.find("OP-500x270_016")
    assert f.main.name == "OP_500х270_016.jpg" and f.miniature.name == "миниатюра OP_500х270_016.jpg"
    f = lib.find("ZN-05_500x270")
    assert f.main.name == "ZN-05_500x270 (исправлено).jpg" and f.miniature is not None
    assert lib.find("NF-DET-02_400x270").miniature is None
    assert lib.find("BAD-1_400x270") is None          # неоднозначно — отдаём дизайнеру
    assert lib.find("FFO-181_500x270") is None
    # приписки -NEW / -KK: макет лежит в папке без приписки
    assert lib.find("ZN-05_500x270-NEW").main.name == "ZN-05_500x270 (исправлено).jpg"
    assert lib.find("OP-500x270_016-KK").main.name == "OP_500х270_016.jpg"
    # но если есть папка именно с припиской — берётся она
    (root / "500x270" / "ZN-05_500x270-KK").mkdir()
    (root / "500x270" / "ZN-05_500x270-KK" / "ZN-05_500x270-KK.jpg").write_bytes(b"x")
    lib = Library(root)
    assert lib.find("ZN-05_500x270-KK").main.name == "ZN-05_500x270-KK.jpg"


def test_filename_sanitized(tmp_path):
    from pptable.library import safe_filename
    assert safe_filename('a/b:c*d?"e<f>g|h. ') == "a_b_c_d__e_f_g_h"
    assert Path(safe_filename("x" * 300)).name == "x" * 180
