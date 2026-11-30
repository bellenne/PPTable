import datetime as dt
import logging

from pptable import layout as L
from pptable.importer import Copier, Importer
from pptable.marketplaces import ApiError
from pptable.models import Order, OrderItem
from pptable.ship import Shipper
from pptable.state import State
from tests.fake_sheets import FakeSheets
from tests.test_importer import TODAY, make_cfg, make_library, make_sheet

M = L.MAKETY.title


class FakeOzon:
    def __init__(self, postings):
        self.postings = postings        # номер -> ответ /v3/posting/fbs/get
        self.shipped = []
        self.fail = None

    def get_posting(self, number):
        return self.postings[number]

    def ship(self, number, packages):
        if self.fail:
            raise self.fail
        self.shipped.append((number, packages))
        self.postings[number]["status"] = "awaiting_deliver"
        return [number]


def posting(status="awaiting_packaging", **req):
    return {"status": status, "products": [{"sku": 3645222662, "quantity": 1, "offer_id": "FFO-093_400x270"}],
            "requirements": {k: v for k, v in req.items()}}


def import_ozon(tmp_path, items):
    fs = make_sheet()
    cfg = make_cfg(tmp_path)
    st = State(tmp_path / "s.json")
    o = Order("ozon", "0202182753-0141-5", "OZON FBS SEBRELLE", items)
    Importer(fs, cfg, st, today=TODAY).run([o])
    return fs, cfg, st


def item(art="FFO-093_400x270", qty=1):
    return OrderItem(art, "Фотообои", qty, 1600.0, category="Фотообои")


def test_ship_after_all_positions_copied(tmp_path):
    fs, cfg, st = import_ozon(tmp_path, [item(), item()])
    num = "0202182753-0141-5"
    assert st.ship[num]["positions"] == 2
    lib = make_library(tmp_path)
    fs.set(M, "H", 3, "name 1")       # формула «Название макета» для позиции 1
    # позиция 2 пока без названия -> не скопирована
    Copier(fs, cfg, st, lib, today=TODAY).run()
    oz = FakeOzon({num: posting()})
    Shipper(st, oz, dry_run=False).run()
    assert oz.shipped == []                          # скопирована только одна позиция из двух
    fs.set(M, "H", 4, "name 2")
    Copier(fs, cfg, st, lib, today=TODAY).run()
    Shipper(st, oz, dry_run=False).run()
    assert oz.shipped == [(num, [[{"product_id": 3645222662, "quantity": 1}]])]
    assert st.ship == {}


def test_ship_splits_pieces_into_separate_packages(tmp_path):
    st = State(tmp_path / "s.json")
    st.ship["1-1-1"] = {"positions": 9, "done": list(range(1, 10)), "created": 0, "attempts": 0}
    p = posting()
    p["products"] = [{"sku": 111, "quantity": 7, "offer_id": "FFO-093_400x270"},
                     {"sku": 222, "quantity": 2, "offer_id": "ZN-03_200x270"}]
    oz = FakeOzon({"1-1-1": p})
    Shipper(st, oz, dry_run=False).run()
    assert oz.shipped == [("1-1-1", [[{"product_id": 111, "quantity": 1}]] * 7
                                    + [[{"product_id": 222, "quantity": 1}]] * 2)]


def test_not_shipped_if_already_assembled_manually(tmp_path):
    st = State(tmp_path / "s.json")
    st.ship["1-1-1"] = {"positions": 1, "done": [1], "created": 0, "attempts": 0}
    oz = FakeOzon({"1-1-1": posting(status="awaiting_deliver")})
    Shipper(st, oz, dry_run=False, now=10).run()
    assert oz.shipped == [] and st.ship == {}


def test_cancelled_posting_alerts(tmp_path, caplog):
    st = State(tmp_path / "s.json")
    st.ship["1-1-1"] = {"positions": 1, "done": [1], "created": 0, "attempts": 0}
    with caplog.at_level(logging.WARNING):
        Shipper(st, FakeOzon({"1-1-1": posting(status="cancelled")}), dry_run=False, now=10).run()
    assert "отменён" in caplog.text and st.ship == {}


def test_requirements_block_auto_ship(tmp_path, caplog):
    st = State(tmp_path / "s.json")
    st.ship["1-1-1"] = {"positions": 1, "done": [1], "created": 0, "attempts": 0}
    oz = FakeOzon({"1-1-1": posting(products_requiring_mandatory_mark=[3645222662])})
    with caplog.at_level(logging.WARNING):
        Shipper(st, oz, dry_run=False, now=10).run()
    assert oz.shipped == [] and "маркировка" in caplog.text and st.ship == {}


def test_rejected_layout_blocks_ship(tmp_path, caplog):
    fs, cfg, st = import_ozon(tmp_path, [item()])
    fs.set(M, "H", 3, "x")
    fs.set(M, "N", 3, True)   # дизайнер отклонил макет
    Copier(fs, cfg, st, make_library(tmp_path), today=TODAY).run()
    oz = FakeOzon({"0202182753-0141-5": posting()})
    with caplog.at_level(logging.WARNING):
        Shipper(st, oz, dry_run=False).run()
    assert oz.shipped == [] and "соберите вручную" in caplog.text and st.ship == {}


def test_missing_layout_eventually_blocks_ship(tmp_path):
    fs, cfg, st = import_ozon(tmp_path, [item(art="NEW-001_300x270")])
    fs.set(M, "H", 3, "x")
    created = st.jobs[0]["created"]
    Copier(fs, cfg, st, make_library(tmp_path), today=TODAY, now=created + 25 * 3600).run()
    assert st.ship["0202182753-0141-5"]["blocked"]


def test_ozon_refusal_is_not_retried(tmp_path):
    st = State(tmp_path / "s.json")
    st.ship["1-1-1"] = {"positions": 1, "done": [1], "created": 0, "attempts": 0}
    oz = FakeOzon({"1-1-1": posting()})
    oz.fail = ApiError(400, "INCORRECT_OVH_FOR_POSTING")
    Shipper(st, oz, dry_run=False, now=10).run()
    assert st.ship == {}


def test_transient_error_retried(tmp_path):
    st = State(tmp_path / "s.json")
    st.ship["1-1-1"] = {"positions": 1, "done": [1], "created": 0, "attempts": 0}
    oz = FakeOzon({"1-1-1": posting()})
    oz.fail = ApiError(503, "unavailable")
    Shipper(st, oz, dry_run=False, now=10).run()
    assert st.ship["1-1-1"]["attempts"] == 1
    oz.fail = None
    Shipper(st, oz, dry_run=False, now=20).run()
    assert oz.shipped and st.ship == {}


def test_dry_run_does_not_ship(tmp_path):
    st = State(tmp_path / "s.json")
    st.ship["1-1-1"] = {"positions": 1, "done": [1], "created": 0, "attempts": 0}
    oz = FakeOzon({"1-1-1": posting()})
    Shipper(st, oz, dry_run=True, now=10).run()
    assert oz.shipped == [] and "1-1-1" in st.ship


def test_wb_orders_not_queued_and_flag_off(tmp_path):
    fs = make_sheet()
    cfg = make_cfg(tmp_path)
    st = State(tmp_path / "s.json")
    wb = Order("wb", 6246679571, "WB FBS КАСТОМ КРАФТ", [item()])
    Importer(fs, cfg, st, today=TODAY).run([wb])
    assert st.ship == {}
    cfg.ozon_auto_ship = False
    Importer(fs, cfg, st, today=TODAY).run([Order("ozon", "9-9-9", "OZON FBS SEBRELLE", [item()])])
    assert st.ship == {}


def test_ship_stale_if_never_copied(tmp_path):
    st = State(tmp_path / "s.json")
    st.ship["1-1-1"] = {"positions": 2, "done": [1], "created": 0, "attempts": 0}
    Shipper(st, FakeOzon({}), dry_run=False, stale_hours=48, now=49 * 3600).run()
    assert st.ship == {}
