"""Автоматическое «Собрать» для отправлений Ozon после копирования макетов.

Правила:
  * собираем, только когда скопированы макеты ВСЕХ позиций отправления;
  * если макет хоть одной позиции отклонён или так и не нашёлся — не собираем, пишем в уведомления;
  * прямо перед сборкой перечитываем отправление: если оно уже не «Ожидает сборки»
    (собрали вручную, отменили) — ничего не делаем;
  * если Ozon требует данные для сборки (маркировка, ГТД, страна, вес…) — не собираем, отдаём людям;
  * сборка — поштучно: каждый экземпляр в своей коробке (7 шт. обоев = 7 грузомест/отправлений),
    как позиции в таблице — у каждого экземпляра свой макет и своя этикетка.
"""
from __future__ import annotations

import logging
import time

from .marketplaces import ApiError, OzonClient
from .notify import alert
from .state import State

log = logging.getLogger(__name__)

WAITING = "awaiting_packaging"
STATUS_RU = {"awaiting_deliver": "«Ожидает отгрузки»", "cancelled": "«Отменён»", "delivering": "«Доставляется»",
             "arbitration": "«Арбитраж»", "awaiting_registration": "«Ожидает регистрации»"}


def _requirements(posting: dict) -> list[str]:
    """Что Ozon требует заполнить перед сборкой (непустые списки в requirements)."""
    req = posting.get("requirements") or {}
    names = {
        "products_requiring_mandatory_mark": "маркировка «Честный знак»",
        "products_requiring_gtd": "номер ГТД",
        "products_requiring_country": "страна производства",
        "products_requiring_change_country": "смена страны производства",
        "products_requiring_rnpt": "РНПТ",
        "products_requiring_jw_uin": "УИН ювелирного изделия",
        "products_requiring_imei": "IMEI",
        "products_requiring_weight": "вес",
    }
    return [ru for key, ru in names.items() if req.get(key)]


class Shipper:
    def __init__(self, state: State, client: OzonClient, dry_run: bool, stale_hours: float = 48,
                 now: float | None = None):
        self.state, self.client, self.dry_run, self.stale_hours = state, client, dry_run, stale_hours
        self.now = now

    def run(self) -> None:
        now = self.now or time.time()
        for number, e in list(self.state.ship.items()):
            if e.get("blocked"):
                log.warning("Ozon %s: не собираю автоматически (%s) — проверьте и соберите вручную",
                            number, e["blocked"], extra=alert(f"ship-blocked:{number}"))
                self._drop(number)
                continue
            if len(set(e["done"])) < e["positions"]:
                if now - e["created"] > self.stale_hours * 3600:
                    log.warning("Ozon %s: макеты скопированы не по всем позициям за %d ч — соберите вручную",
                                number, self.stale_hours, extra=alert(f"ship-stale:{number}"))
                    self._drop(number)
                continue
            self._ship(number, e)
        if not self.dry_run:
            self.state.save()

    def _drop(self, number: str) -> None:
        if not self.dry_run:
            self.state.ship.pop(number, None)

    def _ship(self, number: str, e: dict) -> None:
        try:
            posting = self.client.get_posting(number)
            status = posting.get("status")
            if status != WAITING:
                if status == "cancelled":
                    log.warning("Ozon %s отменён, а макет уже скопирован в папку печати — не печатайте его",
                                number, extra=alert(f"ship-cancelled:{number}"))
                else:
                    log.info("Ozon %s уже в статусе %s — собирать не нужно", number, STATUS_RU.get(status, status))
                self._drop(number)
                return
            need = _requirements(posting)
            if need:
                log.warning("Ozon %s: для сборки Ozon требует %s — соберите вручную", number, ", ".join(need),
                            extra=alert(f"ship-req:{number}"))
                self._drop(number)
                return
            packages = [[{"product_id": int(p["sku"]), "quantity": 1}]
                        for p in posting.get("products", []) for _ in range(int(p["quantity"]))]
            if not packages:
                raise ApiError(400, "в отправлении нет товаров")
            if self.dry_run:
                log.info("[dry-run] Ozon %s: собрал бы поштучно, коробок: %d — %s", number, len(packages), packages)
                return
            result = self.client.ship(number, packages)
            log.info("Ozon %s собран -> «Ожидает отгрузки»%s", number,
                     f" (отправления: {', '.join(result)})" if result and result != [number] else "")
            self._drop(number)
        except ApiError as ex:
            e["attempts"] = e.get("attempts", 0) + 1
            e["last_error"] = str(ex)
            if 400 <= ex.status < 500 and ex.status != 429:
                # Ozon отказал по существу (данные/статус) — повтор не поможет
                log.error("Ozon %s: не удалось собрать — %s. Соберите вручную", number, ex,
                          extra=alert(f"ship-fail:{number}"))
                self._drop(number)
            elif e["attempts"] >= 3:
                log.error("Ozon %s: не удалось собрать после %d попыток — %s", number, e["attempts"], ex,
                          extra=alert("err:ship"))
            else:
                log.warning("Ozon %s: ошибка при сборке (%s), повторю", number, ex)
        except Exception as ex:  # сеть и прочее — повторим в следующий запуск
            e["attempts"] = e.get("attempts", 0) + 1
            e["last_error"] = str(ex)
            log.warning("Ozon %s: ошибка при сборке (%s), повторю", number, ex,
                        extra=alert("err:ship") if e["attempts"] >= 3 else {})
