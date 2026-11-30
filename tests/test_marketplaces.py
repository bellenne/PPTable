import json

from pptable import marketplaces as mp


def test_wb_filters_by_status_and_takes_category_from_card(tmp_path, monkeypatch):
    calls = []

    def fake(method, url, **kw):
        calls.append((method, url))
        if url.endswith("/api/v3/orders"):
            return {"next": 0, "orders": [
                {"id": 6246679571, "article": " FFO-093_400x270", "convertedPrice": 459700},
                {"id": 6246679572, "article": "FFO-093_400x270", "price": 100000},
                {"id": 6246679573, "article": "FFO-093_400x270", "price": 100000},
                {"id": 6246679574, "article": "UNKNOWN", "price": 100000},
            ]}
        if url.endswith("/api/v3/orders/status"):
            return {"orders": [
                {"id": 6246679571, "supplierStatus": "new", "wbStatus": "waiting"},
                {"id": 6246679572, "supplierStatus": "cancel", "wbStatus": "canceled"},
                {"id": 6246679573, "supplierStatus": "complete", "wbStatus": "sorted"},
                {"id": 6246679574, "supplierStatus": "confirm", "wbStatus": "waiting"},
            ]}
        if "cards/list" in url:
            return {"cards": [{"vendorCode": "FFO-093_400x270", "subjectName": "Фотообои", "title": "Цветы"}],
                    "cursor": {}}
        raise AssertionError(url)

    monkeypatch.setattr(mp, "_request", fake)
    c = mp.WildberriesClient("t", "WB FBS КАСТОМ КРАФТ", tmp_path / "cards.json")
    orders = c.fetch_new_orders()
    assert [o.number for o in orders] == [6246679571, 6246679574]
    it = orders[0].items[0]
    assert (it.article, it.price, it.category, it.name) == ("FFO-093_400x270", 4597.0, "Фотообои", "Цветы")
    assert orders[1].items[0].category == ""   # карточки нет — категория не определена
    assert c.categories() == {"Фотообои": 1}
    # кэш карточек сохранён и используется повторно
    assert json.loads((tmp_path / "cards.json").read_text(encoding="utf-8"))["data"]
    n_cards = sum("cards/list" in u for _, u in calls)
    mp.WildberriesClient("t", "x", tmp_path / "cards.json").fetch_new_orders()
    assert sum("cards/list" in u for _, u in calls) == n_cards


def test_ozon_takes_type_from_category_tree(tmp_path, monkeypatch):
    calls = []

    def fake(method, url, **kw):
        calls.append(url)
        if url.endswith("/v4/posting/fbs/unfulfilled/list"):
            body = kw["json"]
            assert body["filter"]["statuses"] == ["awaiting_packaging"] and "status" not in body["filter"]
            assert body["limit"] <= 100
            if not body.get("cursor"):   # первая страница
                return {"has_next": True, "cursor": "c1", "count": 2, "postings": [{
                    "posting_number": "0202182753-0141-5", "status": "awaiting_packaging",
                    "products": [
                        {"offer_id": "ZN-03_200x270", "name": "Фотообои флизелиновые", "quantity": 2,
                         "price": {"amount": "1600.00", "currency": "RUB"}},
                        {"offer_id": "KRT-1", "name": "Обои-картина", "quantity": 1, "price": "900"},
                    ]}]}
            assert body["cursor"] == "c1"
            return {"has_next": False, "cursor": "", "count": 2, "postings": [
                # если API проигнорирует фильтр — такое отправление должно отсеяться
                {"posting_number": "111-1", "status": "delivering",
                 "products": [{"offer_id": "ZN-03_200x270", "name": "x", "quantity": 1}]}]}
        if url.endswith("/v3/product/info/list"):
            assert sorted(kw["json"]["offer_id"]) == ["KRT-1", "ZN-03_200x270"]
            return {"items": [{"offer_id": "ZN-03_200x270", "type_id": 970}, {"offer_id": "KRT-1", "type_id": 555}]}
        if url.endswith("/v1/description-category/tree"):
            return {"result": [{"description_category_id": 1, "category_name": "Ремонт", "children": [
                {"description_category_id": 2, "category_name": "Обои", "children": [
                    {"type_id": 970, "type_name": "Фотообои", "children": []}]},
                {"description_category_id": 3, "category_name": "Декор", "children": [
                    {"type_id": 555, "type_name": "Картина", "children": []}]}]}]}
        raise AssertionError(url)

    monkeypatch.setattr(mp, "_request", fake)
    client = mp.OzonClient("1", "k", "OZON FBS SEBRELLE", ["awaiting_packaging"], cache_dir=tmp_path)
    orders = client.fetch_new_orders()
    assert [o.number for o in orders] == ["0202182753-0141-5"]
    a, b = orders[0].items
    assert (a.article, a.qty, a.price, a.size, a.category) == ("ZN-03_200x270", 2, 1600.0, (200, 270), "Фотообои")
    assert b.category == "Картина"
    # повторный запуск: справочники из кэша
    n = len(calls)
    mp.OzonClient("1", "k", "x", ["awaiting_packaging"], cache_dir=tmp_path).fetch_new_orders()
    assert calls[n:] == ["https://api-seller.ozon.ru/v4/posting/fbs/unfulfilled/list"] * 2


def test_request_retries_on_broken_connection(monkeypatch):
    import requests

    class Resp:
        status_code = 200
        content = b'{"ok": 1}'

        def json(self):
            return {"ok": 1}

    attempts = []

    def flaky(method, url, **kw):
        attempts.append(1)
        if len(attempts) < 3:
            raise requests.exceptions.ChunkedEncodingError("IncompleteRead")
        return Resp()

    monkeypatch.setattr(mp.requests, "request", flaky)
    monkeypatch.setattr(mp.time, "sleep", lambda s: None)
    assert mp._request("POST", "https://x") == {"ok": 1}
    assert len(attempts) == 3


def test_ozon_ship_sends_one_package_per_box(monkeypatch):
    sent = {}

    def fake(method, url, **kw):
        sent.update(url=url, body=kw["json"])
        return {"result": ["1-1-1-1", "1-1-1-2"]}

    monkeypatch.setattr(mp, "_request", fake)
    oz = mp.OzonClient("id", "key", "OZON", ["awaiting_packaging"])
    box = [{"product_id": 111, "quantity": 1}]
    assert oz.ship("1-1-1", [box, box]) == ["1-1-1-1", "1-1-1-2"]
    assert sent["url"].endswith("/v4/posting/fbs/ship")
    assert sent["body"]["packages"] == [{"products": box}, {"products": box}]
