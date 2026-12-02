import datetime as dt
import logging
from urllib.parse import parse_qs, urlparse

import pytest

from pptable import layout as L
from pptable import sgp as sgpmod
from pptable.importer import Importer
from pptable.models import Order, OrderItem
from pptable.notify import AlertCollector
from pptable.sgp import SgpClient, SgpError, Stock
from pptable.state import State
from tests.test_importer import TODAY, make_cfg, make_sheet

S, M = L.ITEMS.title, L.MAKETY.title
NOON = dt.datetime(2026, 12, 2, 14, 5)


class FakeSgp(SgpClient):
    """СГП в памяти: {артикул: [(номер хранения, ячейка, свободно)]}."""

    def __init__(self, stock):
        super().__init__("https://mes.example")
        self.stock = {a: [list(c) for c in cards] for a, cards in stock.items()}
        self.searches, self.offs = [], []
        self.down = False

    def search(self, article):
        if self.down:
            raise SgpError(0, "network", "нет связи (ConnectionError)")
        self.searches.append(article)
        return [{"storage_number": sn, "storage_cell": cell, "available_qty": q}
                for sn, cell, q in self.stock.get(article.upper(), []) if q > 0]

    def write_off(self, sn, qty, order, reason, comment=""):
        for cards in self.stock.values():
            for c in cards:
                if c[0] == sn:
                    if c[2] < qty:
                        raise SgpError(422, "insufficient_stock", "Недостаточно остатка СГП")
                    c[2] -= qty
                    self.offs.append((sn, qty, order))
                    return {"success": True, "written_off": qty}
        raise SgpError(404, "not_found", "нет такого номера хранения")


def wp(art, qty=1):
    return OrderItem(art, "Фотообои", qty, 1600.0, category="Фотообои")


def run(tmp_path, orders, client, st=None, dry_run=False, now=1000.0, clock=NOON):
    fs = make_sheet()
    cfg = make_cfg(tmp_path, dry_run=dry_run)
    st = st or State(tmp_path / "s.json")
    stock = Stock(client, st, "Заказ маркетплейса FBS", "Маркетплейсы", dry_run, 60, now=now, clock=clock)
    lg = logging.getLogger()
    col = AlertCollector()
    lg.addHandler(col)
    try:
        plan = Importer(fs, cfg, st, today=TODAY, stock=stock).run(orders)
    finally:
        lg.removeHandler(col)
    return fs, st, plan, col.items


def sgp_texts(alerts):
    return [t for k, _, t in alerts if k.startswith("sgp:")]


def labels_in(text):
    """Этикетки из всех ссылок сообщения: [(артикул, заказ, номер хранения, ячейка)]."""
    out = []
    for line in text.splitlines():
        if "/labels/finished-goods?" not in line:
            continue
        q = parse_qs(urlparse(line).query)
        i = 0
        while f"items[{i}][article]" in q:
            out.append((q[f"items[{i}][article]"][0], q[f"items[{i}][order]"][0],
                        q[f"items[{i}][storage_number]"][0], q.get(f"items[{i}][cell]", [""])[0]))
            i += 1
    return out


def test_found_in_stock_is_written_off_and_not_produced(tmp_path):
    client = FakeSgp({"FFO-093_400X270": [(12, "A3", 1)]})
    fs, st, plan, alerts = run(tmp_path, [Order("wb", 111, "WB", [wp("FFO-093_400x270")])], client)
    assert plan.orders == [] and fs.writes == []                 # в производство не пошло
    assert client.offs == [(12, 1, "111")]
    assert st.sgp["111"]["taken"] == [{"article": "FFO-093_400x270", "storage_number": 12, "cell": "A3", "qty": 1}]
    [text] = sgp_texts(alerts)
    assert "Заказ 111: FFO-093_400x270 ×1 — номер хранения 12, ячейка A3" in text
    assert labels_in(text) == [("FFO-093_400x270", "111", "12", "A3")]
    assert "14:00–15:00" in text


def test_ozon_partial_order_produces_only_missing(tmp_path):
    client = FakeSgp({"ZN-03_200X270": [(5, "B1", 3)]})
    o = Order("ozon", "1-1-1", "OZON", [wp("ZN-03_200x270", qty=7), wp("BR-PR-06_300x270")])
    fs, st, plan, alerts = run(tmp_path, [o], client)
    # 3 со склада, 4 + 1 в производство
    assert [(it.article, it.qty) for it in plan.orders[0].items] == [("ZN-03_200x270", 4), ("BR-PR-06_300x270", 1)]
    assert [fs.val(S, "K", r) for r in range(5, 10)] == ["ZN-03_200x270"] * 4 + ["BR-PR-06_300x270"]
    assert [fs.val(S, "G", r) for r in range(5, 10)] == [1, 2, 3, 4, 5]
    assert client.offs == [(5, 3, "1-1-1")]
    assert labels_in(sgp_texts(alerts)[0]) == [("ZN-03_200x270", "1-1-1", "5", "B1")] * 3
    assert st.ship["1-1-1"]["positions"] == 5


def test_stock_shared_between_orders_in_one_run(tmp_path):
    client = FakeSgp({"FFO-093_400X270": [(12, "A3", 1), (15, None, 1)]})
    orders = [Order("wb", n, "WB", [wp("FFO-093_400x270")]) for n in (1, 2, 3)]
    fs, st, plan, alerts = run(tmp_path, orders, client)
    assert client.offs == [(12, 1, "1"), (15, 1, "2")]
    assert [o.number for o in plan.orders] == [3]
    assert client.searches == ["FFO-093_400x270"]               # один поиск на артикул за запуск
    assert "ячейка не назначена" in sgp_texts(alerts)[0]


def test_no_double_write_off_on_rerun(tmp_path):
    client = FakeSgp({"FFO-093_400X270": [(12, "A3", 5)]})
    o = Order("ozon", "2-2-2", "OZON", [wp("FFO-093_400x270", qty=2), wp("BR-PR-06_300x270")])
    fs, st, plan, _ = run(tmp_path, [o], client)
    # запись в таблицу «не удалась» — следующий запуск получает тот же заказ
    st2 = State(tmp_path / "s.json")
    fs2, _, plan2, alerts2 = run(tmp_path, [o], client, st=st2)
    assert client.offs == [(12, 2, "2-2-2")]                     # списано один раз
    assert [(it.article, it.qty) for it in plan2.orders[0].items] == [("BR-PR-06_300x270", 1)]
    assert sgp_texts(alerts2) == []                              # повторно не сообщаем


def test_fully_taken_order_is_not_written_next_run(tmp_path):
    client = FakeSgp({"FFO-093_400X270": [(12, "A3", 5)]})
    o = Order("wb", 7, "WB", [wp("FFO-093_400x270")])
    run(tmp_path, [o], client)
    fs, _, plan, alerts = run(tmp_path, [o], client, st=State(tmp_path / "s.json"))
    assert plan.orders == [] and fs.writes == [] and client.offs == [(12, 1, "7")]


def test_labels_accumulate_within_hour_then_reset(tmp_path):
    client = FakeSgp({"FFO-093_400X270": [(12, "A3", 10)]})
    st = State(tmp_path / "s.json")
    _, st, _, a1 = run(tmp_path, [Order("wb", 1, "WB", [wp("FFO-093_400x270")])], client, st=st,
                       clock=dt.datetime(2026, 12, 2, 14, 5))
    _, st, _, a2 = run(tmp_path, [Order("wb", 2, "WB", [wp("FFO-093_400x270")])], client, st=st,
                       clock=dt.datetime(2026, 12, 2, 14, 50))
    assert [x[1] for x in labels_in(sgp_texts(a2)[0])] == ["1", "2"]   # ссылка со всеми за час
    assert "Заказ 1:" not in sgp_texts(a2)[0]                          # в тексте — только новое
    _, st, _, a3 = run(tmp_path, [Order("wb", 3, "WB", [wp("FFO-093_400x270")])], client, st=st,
                       clock=dt.datetime(2026, 12, 2, 15, 1))
    assert [x[1] for x in labels_in(sgp_texts(a3)[0])] == ["3"]        # новый час — заново
    assert "15:00–16:00" in sgp_texts(a3)[0]


def test_many_labels_split_into_several_links(tmp_path):
    client = FakeSgp({"FFO-093_400X270": [(12, "A3", 30)]})
    _, _, _, alerts = run(tmp_path, [Order("ozon", "3-3-3", "OZON", [wp("FFO-093_400x270", qty=25)])], client)
    text = sgp_texts(alerts)[0]
    assert text.count("/labels/finished-goods?") == 3 and len(labels_in(text)) == 25


def test_not_in_stock_goes_to_production(tmp_path):
    client = FakeSgp({})
    fs, st, plan, alerts = run(tmp_path, [Order("wb", 9, "WB", [wp("FFO-093_400x270")])], client)
    assert [o.number for o in plan.orders] == [9] and sgp_texts(alerts) == []
    assert st.sgp["9"]["taken"] == []


def test_race_insufficient_stock_goes_to_production(tmp_path):
    client = FakeSgp({"FFO-093_400X270": [(12, "A3", 1)]})
    real = client.write_off
    client.write_off = lambda *a, **k: (_ for _ in ()).throw(SgpError(422, "insufficient_stock", "нет"))
    fs, st, plan, alerts = run(tmp_path, [Order("wb", 10, "WB", [wp("FFO-093_400x270")])], client)
    assert [o.number for o in plan.orders] == [10] and sgp_texts(alerts) == []
    client.write_off = real


def test_sgp_down_order_waits_then_goes_to_production(tmp_path):
    client = FakeSgp({"FFO-093_400X270": [(12, "A3", 1)]})
    client.down = True
    o = Order("wb", 11, "WB", [wp("FFO-093_400x270")])
    fs, st, plan, alerts = run(tmp_path, [o], client, now=1000.0)
    assert plan.orders == [] and fs.writes == [] and any(k == "err:sgp" for k, _, _ in alerts)
    st.save()
    fs, st, plan, alerts = run(tmp_path, [o], client, st=State(tmp_path / "s.json"), now=1000.0 + 61 * 60)
    assert [x.number for x in plan.orders] == [11] and client.offs == []


def test_dry_run_does_not_write_off(tmp_path):
    client = FakeSgp({"FFO-093_400X270": [(12, "A3", 1)]})
    fs, st, plan, alerts = run(tmp_path, [Order("wb", 12, "WB", [wp("FFO-093_400x270")])], client, dry_run=True)
    assert client.offs == [] and st.sgp == {} and plan.orders == []
    assert "dry-run" in sgp_texts(alerts)[0]


def test_labels_url_format():
    url = SgpClient("https://mes.example/").labels_url(
        [{"article": "CAT-01", "order": "ORD-1", "direction": "Маркетплейсы", "storage_number": 12, "cell": "A3"}])
    assert url.startswith("https://mes.example/labels/finished-goods?")
    q = parse_qs(urlparse(url).query)
    assert q["items[0][article]"] == ["CAT-01"] and q["items[0][direction]"] == ["Маркетплейсы"]
    assert q["items[0][storage_number]"] == ["12"] and q["items[0][cell]"] == ["A3"]


def test_client_parses_api_errors(monkeypatch):
    class R:
        status_code, text = 422, ""

        def json(self):
            return {"success": False, "error": "insufficient_stock", "message": "Недостаточно остатка СГП: 0"}

    monkeypatch.setattr(sgpmod.requests, "request", lambda *a, **k: R())
    with pytest.raises(SgpError) as e:
        SgpClient("https://mes.example").write_off(12, 1, "1", "r")
    assert e.value.code == "insufficient_stock" and "Недостаточно" in str(e.value)
