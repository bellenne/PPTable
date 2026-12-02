"""Запуск:  PPTable.exe [команда] [--config config.toml] [--dry-run|--live]
   (из исходников: python -m pptable …)

без команды — мастер настройки при первом запуске, дальше меню.
run   — один проход: забрать новые FBS-заказы WB/Ozon, записать в таблицу, скопировать макеты.
check — проверить доступы, заголовки таблицы и библиотеку макетов, ничего не записывая.
notify-test — отправить тестовое уведомление во все настроенные каналы.
vk-peers — показать диалоги и беседы VK-сообщества (номера для vk_peers).
Для работы по расписанию запускайте `run` из Планировщика задач Windows раз в 5–15 минут.
"""
from __future__ import annotations

import argparse
import logging
import logging.handlers
import os
import sys
from pathlib import Path

from .config import load_config
from .importer import Copier, Importer, LayoutError, RowsTakenError
from .library import Library
from .marketplaces import OzonClient, WildberriesClient
from .notify import AlertCollector, Notifier, alert, make_senders, vk_conversations
from .sgp import SgpClient, SgpError, Stock
from .ship import Shipper
from .state import State


_handlers: list[logging.Handler] = []


def setup_logging(log_file: Path) -> None:
    """Лог в файл и (если есть консоль) на экран. Повторный вызов из меню не плодит обработчики."""
    root = logging.getLogger()
    for h in _handlers:
        root.removeHandler(h)
        h.close()
    _handlers.clear()
    log_file.parent.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    fh = logging.handlers.RotatingFileHandler(log_file, maxBytes=5_000_000, backupCount=10, encoding="utf-8")
    fh.setFormatter(fmt)
    _handlers.append(fh)
    if sys.stdout is not None:   # у PPTable.exe, запущенного планировщиком, консоли нет
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(errors="replace")
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s: %(message)s", "%H:%M:%S"))
        _handlers.append(sh)
    root.setLevel(logging.INFO)
    for h in _handlers:
        root.addHandler(h)


class SingleInstance:
    """Не даёт двум запускам по расписанию работать одновременно."""

    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        try:
            self.fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            # «зависший» lock старше часа снимаем
            import time
            if time.time() - self.path.stat().st_mtime > 3600:
                self.path.unlink()
                self.fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            else:
                raise SystemExit("Предыдущий запуск ещё работает — выхожу")
        return self

    def __exit__(self, *exc):
        os.close(self.fd)
        self.path.unlink(missing_ok=True)


def make_wb(cfg) -> WildberriesClient:
    return WildberriesClient(cfg.wb_token, cfg.wb_client_name, cfg.cache_dir / "wb_cards.json",
                             lookback_days=cfg.wb_lookback_days, statuses=tuple(cfg.wb_statuses))


def make_ozon(cfg) -> OzonClient:
    return OzonClient(cfg.ozon_client_id, cfg.ozon_api_key, cfg.ozon_client_name, cfg.ozon_statuses,
                      cache_dir=cfg.cache_dir)


def report_categories(name: str, counts, chosen: list[str], log) -> None:
    chosen_l = {c.strip().lower() for c in chosen}
    log.info("%s — категории товаров кабинета (в работу берутся отмеченные «*»):", name)
    for cat, n in counts.most_common():
        log.info("   %s %-40s %d", "*" if cat.strip().lower() in chosen_l else " ", cat or "(не определена)", n)
    missing = chosen_l - {c.strip().lower() for c in counts}
    if missing:
        log.warning("%s: в настройках указаны категории, которых нет среди товаров: %s", name, sorted(missing))


def make_libraries(cfg) -> dict[str, Library]:
    """Своя библиотека макетов на каждый тип товара. Рекурсивный поиск кешируется в cache_dir."""
    return {t.key: Library(t.library_roots, recursive=t.library_recursive,
                           cache_file=cfg.cache_dir / f"library_{t.key}.json" if t.library_recursive else None)
            for t in cfg.types}


def check_files(cfg, libraries: dict[str, Library], log) -> bool:
    ok = True
    for t in cfg.types:
        if not t.enabled:
            log.info("%s: выключен", t.title)
            continue
        for root in t.library_roots:
            try:
                accessible = Path(root).is_dir()
            except OSError:
                accessible = False
            ok &= accessible
            log.log(logging.INFO if accessible else logging.ERROR, "%s: библиотека макетов %s: %s",
                    t.title, root, "доступна" if accessible else "НЕ ДОСТУПНА")
        if not t.library_roots:
            ok = False
            log.error("%s: не указана библиотека макетов (library_roots)", t.title)
        try:
            dest_ok = bool(t.dest_root) and Path(t.dest_root).is_dir()
        except OSError:
            dest_ok = False
        ok &= dest_ok
        log.log(logging.INFO if dest_ok else logging.ERROR, "%s: папка печати %s: %s", t.title,
                t.dest_root or "(не указана)", "доступна" if dest_ok else "НЕ ДОСТУПНА")
    return ok


def main(argv=None) -> int:
    from .setup_wizard import app_dir, interactive
    ap = argparse.ArgumentParser(prog="pptable")
    ap.add_argument("command", nargs="?", default="setup",
                    choices=["setup", "run", "check", "notify-test", "vk-peers"])
    ap.add_argument("--config", default=None, help="по умолчанию config.toml рядом с программой")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true", help="ничего не записывать и не копировать")
    g.add_argument("--live", action="store_true", help="записывать, даже если в конфиге dry_run = true")
    args = ap.parse_args(argv)

    if args.command == "setup":   # двойной щелчок по PPTable.exe — мастер настройки / меню
        return interactive(Path(args.config) if args.config else None)

    cfg_path = Path(args.config) if args.config else app_dir() / "config.toml"
    if not cfg_path.exists():
        raise SystemExit(f"Нет файла настроек {cfg_path}. Запустите программу без параметров — откроется мастер.")
    cfg = load_config(cfg_path)
    if args.dry_run:
        cfg.dry_run = True
    if args.live:
        cfg.dry_run = False
    setup_logging(cfg.log_file)
    log = logging.getLogger("pptable")

    senders = make_senders(cfg.chat_webhook, cfg.vk_token, cfg.vk_peers, cfg.notify_channel,
                           cfg.mattermost_webhook, cfg.mattermost_channel, cfg.mattermost_username)

    if args.command == "notify-test":
        if not senders:
            log.error("Уведомления не настроены: в [notify] выберите channel = \"vk\" (vk_token, vk_peers) "
                      "или channel = \"mattermost\" (mattermost_webhook)")
            return 1
        ok = Notifier(senders, State(cfg.state_file)).send("PPTable\n\n✅ Тестовое сообщение: уведомления настроены")
        log.info("Тестовое сообщение %s (%s)", "отправлено" if ok else "НЕ отправлено",
                 ", ".join(s.name for s in senders))
        return 0 if ok else 1

    if args.command == "vk-peers":
        if not cfg.vk_token:
            log.error("Заполните vk_token в [notify]")
            return 1
        log.info("Диалоги сообщества (peer_id — кто):")
        for peer, title in vk_conversations(cfg.vk_token):
            log.info("   %-12s %s", peer, title)
        log.info("Нужные peer_id впишите в vk_peers. Беседы — числа от 2000000001")
        return 0

    from .sheets import GoogleSheets
    gw = GoogleSheets(cfg.credentials_file, cfg.spreadsheet_id)
    state = State(cfg.state_file)
    libraries = make_libraries(cfg)
    sgp_client = SgpClient(cfg.sgp.base_url) if cfg.sgp.enabled else None
    stock = Stock(sgp_client, state, cfg.sgp.reason, cfg.rules.direction, cfg.dry_run,
                  cfg.sgp.wait_minutes) if sgp_client else None
    importer = Importer(gw, cfg, state, stock=stock)

    if args.command == "check":
        ok = True
        try:
            importer.check_headers()
            log.info("Заголовки таблицы в порядке")
            log.info("Заказов в таблице: %d", len(importer.existing_orders()))
        except Exception as e:
            ok = False
            log.error("Google-таблица: %s", e)
        ok &= check_files(cfg, libraries, log)
        if sgp_client:
            try:
                sgp_client.search("__probe__")
                log.info("Склад готовой продукции %s: доступен", cfg.sgp.base_url)
            except SgpError as e:
                ok = False
                log.error("Склад готовой продукции %s: НЕ ДОСТУПЕН (%s)", cfg.sgp.base_url, e)
        else:
            log.info("Проверка склада готовой продукции выключена ([sgp] enabled = false)")
        if cfg.wb_enabled:
            try:
                report_categories("WB", make_wb(cfg).categories(), 
                                  [c for t in cfg.types if t.enabled for c in t.wb_categories], log)
            except Exception:
                log.exception("WB: не удалось получить категории")
        if cfg.ozon_enabled:
            try:
                report_categories("Ozon", make_ozon(cfg).categories(), 
                                  [c for t in cfg.types if t.enabled for c in t.ozon_categories], log)
            except Exception:
                log.exception("Ozon: не удалось получить категории")
        log.info("Проверка завершена: %s", "всё в порядке" if ok else "есть проблемы (см. выше)")
        return 0 if ok else 1

    lock = cfg.state_file.with_suffix(".lock")
    with SingleInstance(lock):
        collector = AlertCollector()
        logging.getLogger().addHandler(collector)
        notifier = Notifier(senders, state, cfg.chat_repeat_hours, enabled=not cfg.dry_run)
        try:
            run_once(cfg, gw, state, libraries, importer, log)
        except Exception:
            log.exception("Запуск упал с ошибкой", extra=alert("err:crash"))
        finally:
            notifier.flush(collector.items)
            if not cfg.dry_run:
                state.save()
            logging.getLogger().removeHandler(collector)
    return 0


def run_once(cfg, gw, state, libraries, importer, log) -> None:
    log.info("=== запуск%s ===", " (dry-run)" if cfg.dry_run else "")
    fetched = []
    if cfg.wb_enabled:
        try:
            fetched += make_wb(cfg).fetch_new_orders()
        except Exception:
            log.exception("WB: не удалось получить заказы", extra=alert("err:wb"))
    if cfg.ozon_enabled:
        try:
            fetched += make_ozon(cfg).fetch_new_orders()
        except Exception:
            log.exception("Ozon: не удалось получить заказы", extra=alert("err:ozon"))
    plan = None
    try:
        plan = importer.run(fetched)
    except RowsTakenError as e:
        log.info("%s", e)
    except LayoutError as e:
        log.error("%s", e, extra=alert("err:layout"))
    except Exception:
        log.exception("Не удалось записать заказы в таблицу", extra=alert("err:sheets"))
    if not cfg.dry_run:
        state.save()  # запоминаем пропущенные заказы, чтобы не повторять предупреждения каждый запуск
    if cfg.dry_run and plan:
        try:
            for j in plan.jobs:
                t = cfg.type(j.get("type", ""))
                found = libraries[t.key].find(j["article"])
                log.info("[dry-run] %s %s (%s): макет %s", j["id"], j["article"], t.title,
                         found.main if found else "НЕ НАЙДЕН в библиотеке")
        except OSError as e:
            log.error("Библиотека макетов недоступна: %s", e)
    try:
        Copier(gw, cfg, state, libraries).run()
        copied_ok = True
    except Exception:
        log.exception("Ошибка при копировании макетов", extra=alert("err:copy"))
        copied_ok = False
    # «Собрать» на Ozon — только после успешного прохода копирования (и записи «Готов к RIP»)
    if copied_ok and cfg.ozon_enabled and state.ship:
        try:
            Shipper(state, make_ozon(cfg), cfg.dry_run, stale_hours=cfg.files.retry_hours * 2).run()
        except Exception:
            log.exception("Ошибка автосборки отправлений Ozon", extra=alert("err:ship"))
    log.info("=== готово ===")


if __name__ == "__main__":
    sys.exit(main())
