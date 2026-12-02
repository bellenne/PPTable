"""Склад готовой продукции (СГП, customcraft-mes.ru): товар уже есть на складе — не производим.

Перед записью в таблицу каждая позиция (поштучно) ищется в СГП по артикулу:
  * нашлась — списываем остаток СГП, в план производства не пишем, присылаем уведомление:
    заказ, артикул, номер хранения, ячейка + ссылка на этикетки;
  * не нашлась — пишем в таблицу как обычно.
В заказе Ozon на несколько позиций найденные уходят со склада, остальные — в производство.

Что списано, запоминается в state.json по заказу (до записи в таблицу), поэтому повторный запуск
не спишет второй раз. Ссылка на этикетки копится в пределах часа: каждое уведомление за час
содержит все позиции этого часа; со следующего часа — заново.
"""
from __future__ import annotations

import datetime as dt
import logging
import time
from dataclasses import dataclass, replace
from urllib.parse import urlencode

import requests

from .models import Order, norm_order_number
from .notify import alert

log = logging.getLogger(__name__)

LINKS_CHUNK = 10        # позиций в одной ссылке на этикетки: длинные ссылки обрезают мессенджеры
KEEP_DAYS = 45          # сколько помнить списания по заказу (Ozon держит отправления до 30 дней)


class SgpError(RuntimeError):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"СГП: {message}" + (f" [{status}]" if status else ""))
        self.status, self.code = status, code


class SgpClient:
    def __init__(self, base_url: str, timeout: float = 20):
        self.base = base_url.rstrip("/")
        self.timeout = timeout

    def _call(self, method: str, path: str, **kw) -> dict:
        try:
            r = requests.request(method, self.base + path, timeout=self.timeout,
                                 headers={"Accept": "application/json"}, **kw)
        except requests.RequestException as e:
            raise SgpError(0, "network", f"нет связи ({type(e).__name__})") from e
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code >= 400:
            raise SgpError(r.status_code, data.get("error", "http"),
                           data.get("message") or r.text[:300] or f"ошибка {r.status_code}")
        return data

    def search(self, article: str) -> list[dict]:
        """Карточки СГП со свободным остатком по артикулу (по возрастанию номера хранения)."""
        data = self._call("GET", "/api/v1/finished-goods/search", params={"article": article})
        if not data.get("found"):
            return []
        return [x for x in data.get("items", []) if int(x.get("available_qty") or 0) > 0]

    def write_off(self, storage_number: int, qty: int, order_number: str, reason: str, comment: str = "") -> dict:
        return self._call("POST", "/api/v1/finished-goods/write-off", json={
            "storage_number": storage_number, "qty": qty, "order_number": order_number,
            "reason": reason, "comment": comment})

    def labels_url(self, labels: list[dict]) -> str:
        q = []
        for i, lb in enumerate(labels):
            for k in ("article", "order", "direction", "storage_number", "cell"):
                v = lb.get(k)
                if v not in (None, ""):
                    q.append((f"items[{i}][{k}]", str(v)))
        return f"{self.base}/labels/finished-goods?" + urlencode(q)


@dataclass
class Taken:
    article: str
    storage_number: int
    cell: str | None
    qty: int


class Stock:
    """Отбор позиций со склада перед записью в таблицу."""

    def __init__(self, client: SgpClient, state, reason: str, direction: str, dry_run: bool,
                 wait_minutes: float = 60, now: float | None = None, clock: dt.datetime | None = None):
        self.client, self.state, self.reason, self.direction = client, state, reason, direction
        self.dry_run, self.wait_minutes = dry_run, wait_minutes
        self.now = now
        self.clock = clock

    # ---------- главное ----------
    def apply(self, orders: list[Order]) -> list[Order]:
        """Списывает найденное на складе; возвращает заказы с позициями, которые нужно производить."""
        now = self.now or time.time()
        self._purge(now)
        found_cache: dict[str, list[dict]] = {}
        avail: dict[int, int] = {}          # номер хранения -> свободно (с учётом взятого в этом запуске)
        hits: list[tuple[Order, Taken]] = []
        out = []
        for o in orders:
            key = norm_order_number(o.number)
            rec = self.state.sgp.get(key)
            if rec is None:
                try:
                    taken = self._take(o, found_cache, avail)
                except SgpError as e:
                    if self._should_wait(key, now, e):
                        continue
                    taken = []
                self.state.sgp_wait.pop(key, None)
                rec = {"ts": now, "taken": [t.__dict__ for t in taken]}
                if not self.dry_run:
                    self.state.sgp[key] = rec
                    self.state.save()        # списали — запомнили до записи в таблицу
                hits += [(o, t) for t in taken]
            rest = self._remaining(o, [Taken(**t) for t in rec["taken"]])
            if rest.items:
                out.append(rest)
            else:
                log.info("Заказ %s целиком собран со СГП — в план производства не пишу", key)
        if hits:
            self._notify(hits)
        return out

    # ---------- поиск и списание ----------
    def _take(self, o: Order, cache: dict, avail: dict) -> list[Taken]:
        taken: list[Taken] = []
        try:
            self._take_items(o, cache, avail, taken)
        except SgpError as e:
            if not taken:
                raise
            # часть уже списана — запоминаем её, остальное в производство (повтор списал бы дважды)
            log.error("%s — по заказу %s остальные позиции идут в производство без проверки склада",
                      e, norm_order_number(o.number), extra=alert("err:sgp"))
        return taken

    def _take_items(self, o: Order, cache: dict, avail: dict, taken: list[Taken]) -> None:
        key = norm_order_number(o.number)
        for it in o.items:
            art = it.article.strip()
            if art not in cache:
                cache[art] = self.client.search(art)
                for card in cache[art]:
                    avail.setdefault(int(card["storage_number"]), int(card["available_qty"]))
            need = it.qty
            for card in cache[art]:
                sn = int(card["storage_number"])
                n = min(need, avail.get(sn, 0))
                if n <= 0:
                    continue
                if self.dry_run:
                    log.info("[dry-run] СГП: списал бы %s ×%d (номер хранения %d) по заказу %s", art, n, sn, key)
                    got = n
                else:
                    got = self._write_off(sn, n, key, art)
                if got:
                    avail[sn] -= got
                    need -= got
                    taken.append(Taken(art, sn, card.get("storage_cell"), got))
                if need == 0:
                    break

    def _write_off(self, sn: int, n: int, order: str, art: str) -> int:
        try:
            res = self.client.write_off(sn, n, order, self.reason, f"PPTable: {art}")
        except SgpError as e:
            if e.code == "insufficient_stock":
                log.info("СГП: %s (номер хранения %d) уже разобрали — в производство", art, sn)
                return 0
            if e.code == "network" or e.status >= 500 or e.status == 429:
                raise
            log.warning("СГП: не удалось списать %s ×%d (номер хранения %d) по заказу %s: %s — в производство",
                        art, n, sn, order, e, extra=alert(f"sgp-fail:{order}:{sn}"))
            return 0
        got = int(res.get("written_off") or n)
        log.info("СГП: списано %s ×%d (номер хранения %d) по заказу %s", art, got, sn, order)
        return got

    def _should_wait(self, key: str, now: float, e: SgpError) -> bool:
        """СГП недоступен: заказ ждёт следующего запуска, но не дольше wait_minutes."""
        first = self.state.sgp_wait.setdefault(key, now)
        if now - first < self.wait_minutes * 60:
            log.error("%s — заказ %s отложен до следующего запуска", e, key, extra=alert("err:sgp"))
            return True
        log.error("%s — заказ %s ждал СГП %d мин, пишу в производство без проверки склада", e, key,
                  self.wait_minutes, extra=alert(f"sgp-skip:{key}"))
        return False

    @staticmethod
    def _remaining(o: Order, taken: list[Taken]) -> Order:
        pool: dict[str, int] = {}
        for t in taken:
            pool[t.article] = pool.get(t.article, 0) + t.qty
        items = []
        for it in o.items:
            art = it.article.strip()
            use = min(it.qty, pool.get(art, 0))
            pool[art] = pool.get(art, 0) - use
            if it.qty - use > 0:
                items.append(replace(it, qty=it.qty - use))
        return replace(o, items=items)

    def _purge(self, now: float) -> None:
        old = now - KEEP_DAYS * 86400
        self.state.sgp = {k: v for k, v in self.state.sgp.items() if v.get("ts", 0) > old}

    # ---------- уведомление и этикетки ----------
    def _notify(self, hits: list[tuple[Order, Taken]]) -> None:
        clock = self.clock or dt.datetime.now()
        hour = clock.strftime("%Y-%m-%d %H")
        batch = self.state.sgp_batch
        if batch.get("hour") != hour:
            batch = {"hour": hour, "labels": []}
        lines = []
        for o, t in hits:
            num = norm_order_number(o.number)
            lines.append(f"• Заказ {num}: {t.article} ×{t.qty} — номер хранения {t.storage_number}, "
                         f"ячейка {t.cell or 'не назначена'}")
            batch["labels"] += [{"article": t.article, "order": num, "direction": self.direction,
                                 "storage_number": t.storage_number, "cell": t.cell or ""}] * t.qty
        if not self.dry_run:
            self.state.sgp_batch = batch
        labels = batch["labels"]
        h = clock.hour
        text = (f"Есть на складе готовой продукции — в производство НЕ отправлено, остаток СГП списан"
                f"{' (dry-run: не списано)' if self.dry_run else ''}:\n" + "\n".join(lines) +
                f"\n\nЭтикетки за {h:02d}:00–{(h + 1) % 24:02d}:00 (всего {len(labels)} шт.):")
        for i in range(0, len(labels), LINKS_CHUNK):
            text += "\n" + self.client.labels_url(labels[i:i + LINKS_CHUNK])
        log.warning("%s", text, extra=alert(f"sgp:{clock.timestamp()}"))
