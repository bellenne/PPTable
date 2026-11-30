"""Получение новых FBS-заказов Wildberries и Ozon вместе с категорией каждого товара.

Категория берётся из каталога маркетплейса, а не из названия:
  * WB  — предмет карточки (subjectName, например «Фотообои»);
  * Ozon — тип товара (type_name из дерева категорий по type_id товара).
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import time
from collections import Counter
from pathlib import Path

import requests

from .models import Order, OrderItem
from .notify import alert

log = logging.getLogger(__name__)


def _money(v) -> float | None:
    """Цена Ozon: в v4 — {"amount": "1600.00", "currency": "RUB"}, раньше — строка."""
    if isinstance(v, dict):
        v = v.get("amount")
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


class ApiError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _request(method: str, url: str, *, retries: int = 4, **kw) -> dict:
    for attempt in range(retries):
        try:
            r = requests.request(method, url, timeout=60, **kw)
            r.content  # noqa: B018 — дочитываем тело здесь: обрыв на середине тоже повод повторить
        except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError) as e:
            if attempt == retries - 1:
                raise
            log.warning("%s %s: обрыв соединения (%s), повторяю", method, url, type(e).__name__)
            time.sleep(2 ** attempt * 3)
            continue
        if r.status_code in (429, 500, 502, 503, 504) and attempt < retries - 1:
            time.sleep(2 ** attempt * 3)
            continue
        if r.status_code >= 400:
            raise ApiError(r.status_code, f"{method} {url} -> {r.status_code}: {r.text[:500]}")
        return r.json() if r.content else {}
    raise RuntimeError(f"{method} {url}: retries exhausted")


class _FileCache:
    """JSON-кэш с временем жизни, чтобы не дёргать каталоги маркетплейсов каждые 10 минут."""

    VERSION = 2

    def __init__(self, path: Path, hours: float):
        self.path, self.hours = path, hours

    def load(self):
        if not self.path.exists():
            return None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except ValueError:
            return None
        if data.get("v") != self.VERSION or time.time() - data.get("ts", 0) > self.hours * 3600:
            return None
        return data["data"]

    def save(self, data) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"v": self.VERSION, "ts": time.time(), "data": data}, ensure_ascii=False),
                             encoding="utf-8")


class WildberriesClient:
    MARKET = "https://marketplace-api.wildberries.ru"
    CONTENT = "https://content-api.wildberries.ru"

    def __init__(self, token: str, client_name: str, cards_cache: Path, cache_hours: float = 12,
                 lookback_days: float = 3, statuses: tuple[str, ...] = ("new", "confirm")):
        self.h = {"Authorization": token}
        self.client_name = client_name
        self.lookback_days = lookback_days
        self.statuses = statuses
        self.cache = _FileCache(cards_cache, cache_hours)
        self._cards: dict[str, dict] | None = None

    def cards(self) -> dict[str, dict]:
        """Артикул продавца -> {"category": предмет, "title": название}. Все карточки кабинета."""
        if self._cards is not None:
            return self._cards
        cached = self.cache.load()
        if cached is not None:
            self._cards = cached
            return cached
        cards: dict[str, dict] = {}
        cursor: dict = {"limit": 100}
        while True:
            body = {"settings": {"cursor": cursor, "filter": {"withPhoto": -1}}}
            res = _request("POST", f"{self.CONTENT}/content/v2/get/cards/list", headers=self.h, json=body)
            batch = res.get("cards", [])
            for c in batch:
                cards[str(c.get("vendorCode", "")).strip()] = {
                    "category": str(c.get("subjectName", "")).strip(), "title": c.get("title", "")}
            cur = res.get("cursor", {})
            if len(batch) < cursor["limit"]:
                break
            cursor = {"limit": 100, "updatedAt": cur.get("updatedAt"), "nmID": cur.get("nmID")}
            time.sleep(0.7)  # лимит content API
        self.cache.save(cards)
        self._cards = cards
        log.info("WB: загружено %d карточек товаров", len(cards))
        return cards

    def categories(self) -> Counter:
        """Сколько карточек в каждом предмете — для выбора нужных категорий в настройках."""
        return Counter(c["category"] for c in self.cards().values())

    def fetch_new_orders(self) -> list[Order]:
        """Сборочные задания за последние lookback_days дней в статусах new/confirm.

        Берём не только /orders/new: если задание успели подтвердить в ЛК до запуска скрипта,
        оно всё равно попадёт в таблицу. Уже внесённые заказы отсеются по номеру.
        """
        date_from = int(time.time() - self.lookback_days * 86400)
        raw, nxt = [], 0
        while True:
            res = _request("GET", f"{self.MARKET}/api/v3/orders", headers=self.h,
                           params={"limit": 1000, "next": nxt, "dateFrom": date_from})
            batch = res.get("orders", [])
            raw += batch
            nxt = res.get("next", 0)
            if len(batch) < 1000 or not nxt:
                break
        alive: set[int] = set()
        for i in range(0, len(raw), 1000):
            ids = [o["id"] for o in raw[i:i + 1000]]
            st = _request("POST", f"{self.MARKET}/api/v3/orders/status", headers=self.h, json={"orders": ids})
            alive |= {s["id"] for s in st.get("orders", [])
                      if s.get("supplierStatus") in self.statuses and s.get("wbStatus") == "waiting"}
        cards = self.cards() if alive else {}
        orders = []
        for o in raw:
            if o["id"] not in alive:
                continue
            article = str(o.get("article", "")).strip()
            card = cards.get(article, {})
            price = o.get("convertedPrice") or o.get("price")
            orders.append(Order(
                source="wb",
                number=int(o["id"]),
                client=self.client_name,
                items=[OrderItem(article=article, name=card.get("title", ""), qty=1,
                                 price=round(price / 100, 2) if price else None,
                                 category=card.get("category", ""))],
            ))
        log.info("WB: заданий за %s дн. %d, из них в работе (new/confirm) %d", self.lookback_days, len(raw),
                 len(orders))
        return orders


class OzonClient:
    URL = "https://api-seller.ozon.ru"

    def __init__(self, client_id: str, api_key: str, client_name: str, statuses: list[str],
                 cache_dir: Path | None = None, cache_hours: float = 24):
        self.h = {"Client-Id": str(client_id), "Api-Key": api_key}
        self.client_name = client_name
        self.statuses = statuses
        cache_dir = cache_dir or Path("cache")
        self.tree_cache = _FileCache(cache_dir / "ozon_types.json", cache_hours)
        self.products_cache = _FileCache(cache_dir / "ozon_products.json", cache_hours)
        self._types: dict[str, str] | None = None

    # --- справочники ---
    def type_names(self) -> dict[str, str]:
        """type_id -> название типа товара («Фотообои»). Из дерева категорий Ozon."""
        if self._types is not None:
            return self._types
        cached = self.tree_cache.load()
        if cached is None:
            res = _request("POST", f"{self.URL}/v1/description-category/tree", headers=self.h,
                           json={"language": "DEFAULT"})
            cached = {}

            def walk(nodes):
                for n in nodes or []:
                    if n.get("type_id"):
                        cached[str(n["type_id"])] = n.get("type_name", "")
                    walk(n.get("children"))

            walk(res.get("result", []))
            self.tree_cache.save(cached)
        self._types = cached
        return cached

    def product_categories(self, offer_ids: list[str]) -> dict[str, str]:
        """offer_id -> тип товара. Кэшируется; неизвестные артикулы догружаются."""
        known: dict[str, str] = self.products_cache.load() or {}
        missing = [o for o in dict.fromkeys(offer_ids) if o and o not in known]
        if missing:
            types = self.type_names()
            for i in range(0, len(missing), 1000):
                res = _request("POST", f"{self.URL}/v3/product/info/list", headers=self.h,
                               json={"offer_id": missing[i:i + 1000]})
                for it in res.get("items", []):
                    known[str(it.get("offer_id", "")).strip()] = types.get(str(it.get("type_id", "")), "")
            self.products_cache.save(known)
        return {o: known.get(o, "") for o in offer_ids}

    def categories(self) -> Counter:
        """Сколько товаров кабинета в каждом типе — для выбора нужных категорий в настройках."""
        offer_ids, last_id = [], ""
        while True:
            res = _request("POST", f"{self.URL}/v3/product/list", headers=self.h,
                           json={"filter": {"visibility": "ALL"}, "last_id": last_id, "limit": 1000})
            items = res.get("result", {}).get("items", [])
            offer_ids += [str(x.get("offer_id", "")).strip() for x in items]
            last_id = res.get("result", {}).get("last_id", "")
            if len(items) < 1000 or not last_id:
                break
        return Counter(self.product_categories(offer_ids).values())

    # --- сборка ---
    def get_posting(self, posting_number: str) -> dict:
        """Текущее состояние отправления: статус, товары (sku, quantity), требования."""
        res = _request("POST", f"{self.URL}/v3/posting/fbs/get", headers=self.h,
                       json={"posting_number": posting_number, "with": {}})
        return res.get("result", res)

    def ship(self, posting_number: str, packages: list[list[dict]]) -> list[str]:
        """«Собрать» -> статус «Ожидает отгрузки».

        packages: коробки, в каждой [{"product_id": <SKU Ozon>, "quantity": n}]. Несколько коробок —
        Ozon делит отправление на несколько (у каждого своя этикетка). Возвращает номера отправлений.
        """
        # без автоповторов: при сбое следующий запуск сначала перепроверит статус и не соберёт дважды
        res = _request("POST", f"{self.URL}/v4/posting/fbs/ship", headers=self.h, retries=1, json={
            "posting_number": posting_number,
            "packages": [{"products": products} for products in packages],
            "with": {"additional_data": False},
        })
        return [str(x) for x in res.get("result", [])]

    # --- заказы ---
    def fetch_new_orders(self) -> list[Order]:
        """Необработанные FBS-отправления через /v4/posting/fbs/unfulfilled/list.

        v3 отключён Ozon 31.08.2026. Отличия v4: фильтр статусов — список `statuses`
        (старое поле `status` молча игнорируется и возвращаются ВСЕ отправления),
        постраничка через cursor/has_next (не больше 100 за запрос), ответ без обёртки
        `result`, цена — объект {amount, currency}.
        """
        now = dt.datetime.now(dt.timezone.utc)
        fmt = "%Y-%m-%dT%H:%M:%SZ"
        flt = {"cutoff_from": (now - dt.timedelta(days=30)).strftime(fmt),
               "cutoff_to": (now + dt.timedelta(days=30)).strftime(fmt),
               "statuses": list(self.statuses)}
        postings, cursor, seen = [], "", set()
        while True:
            body = {"filter": flt, "limit": 100, "sort_dir": "asc"}
            if cursor:
                body["cursor"] = cursor
            res = _request("POST", f"{self.URL}/v4/posting/fbs/unfulfilled/list", headers=self.h, json=body)
            postings += res.get("postings", [])
            cursor = res.get("cursor") or ""
            if not res.get("has_next") or not cursor or cursor in seen:
                break
            seen.add(cursor)
        # страховка: если Ozon снова поменяет фильтр, лишние статусы всё равно отсекаются здесь
        wanted = set(self.statuses)
        other = [p for p in postings if p.get("status") not in wanted]
        if other:
            log.warning("Ozon вернул %d отправлений в других статусах — фильтр API не сработал, отбрасываю. "
                        "Похоже, Ozon снова поменял API", len(other), extra=alert("warn:ozon-filter", every_hours=24))
            postings = [p for p in postings if p.get("status") in wanted]
        cats = self.product_categories([str(x.get("offer_id", "")).strip()
                                        for p in postings for x in p.get("products", [])]) if postings else {}
        orders = []
        for p in postings:
            items = []
            for x in p.get("products", []):
                art = str(x.get("offer_id", "")).strip()
                items.append(OrderItem(article=art, name=x.get("name", ""), qty=int(x.get("quantity", 1)),
                                       price=_money(x.get("price")),
                                       category=cats.get(art, "")))
            orders.append(Order(source="ozon", number=str(p["posting_number"]), client=self.client_name,
                                items=items))
        log.info("Ozon: отправлений в статусах %s: %d", self.statuses, len(orders))
        return orders
