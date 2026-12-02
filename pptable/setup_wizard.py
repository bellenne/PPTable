"""Мастер настройки и меню, которые открываются при запуске PPTable.exe двойным щелчком.

Первый запуск: по шагам спрашивает все настройки, сразу проверяет каждый ключ,
сохраняет config.toml, ставит задачу в Планировщик задач Windows.
Повторный запуск: меню (изменить настройки, проверка, тестовое уведомление, пробный прогон,
задача в планировщике, лог).
"""
from __future__ import annotations

import ctypes
import getpass
import json
import os
import re
import shutil
import sys
import tomllib
from pathlib import Path

from . import tasks
from .tomlw import dumps

APP = "PPTable"
DEFAULT_INSTALL = Path(r"C:\PPTable")

DEFAULTS: dict[str, dict] = {
    "google": {"spreadsheet_id": "", "credentials_file": "service-account.json"},
    "wb": {"enabled": True, "token": "", "client_name": "WB FBS КАСТОМ КРАФТ", "lookback_days": 3,
           "statuses": ["new", "confirm"]},
    "ozon": {"enabled": True, "client_id": "", "api_key": "", "client_name": "OZON FBS SEBRELLE",
             "statuses": ["awaiting_packaging"], "auto_ship": True},
    "rules": {"wb_categories": ["Фотообои"], "ozon_categories": ["Фотообои"], "product_type": "Обои",
              "material": "Песок", "position_comment": "М", "direction": "Маркетплейсы", "urgent": True,
              "source_mark_column": "S", "source_mark_value": "авто"},
    "files": {"library_root": r"\\192.168.2.99\макеты на печать\WB_FBS\ОБОИ (НОВЫЕ МАКЕТЫ)",
              "dest_root": r"\\192.168.2.99\макеты на печать\ПЕСОК", "date_folder_format": "%d.%m",
              "copy_miniature": True, "mark_ready_for_rip": True, "retry_hours": 24},
    "run": {"dry_run": True, "interval_minutes": 10, "state_file": "state.json", "log_file": "logs/pptable.log",
            "cache_dir": "cache", "formula_buffer_rows": 1000},
    "sgp": {"enabled": True, "base_url": "https://customcraft-mes.ru", "reason": "Заказ маркетплейса FBS",
            "wait_minutes": 60},
    "notify": {"channel": "vk", "vk_token": "", "vk_peers": [], "mattermost_webhook": "",
               "mattermost_channel": "", "mattermost_username": "PPTable", "chat_webhook": "", "repeat_hours": 1},
}


# ---------- окружение ----------
def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_dir() -> Path:
    return Path(sys.executable).resolve().parent if is_frozen() else Path.cwd()


def ensure_console() -> None:
    """PPTable.exe собран без консоли (чтобы задача из планировщика не мигала окном).
    Для мастера открываем консольное окно сами."""
    if sys.stdout is not None and sys.stdin is not None:
        return
    k = ctypes.windll.kernel32
    if not k.AttachConsole(-1):          # запущено из cmd — пишем туда
        k.AllocConsole()
        k.SetConsoleTitleW(APP)
    k.SetConsoleOutputCP(65001)
    k.SetConsoleCP(65001)
    sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1)
    sys.stderr = sys.stdout
    sys.stdin = open("CONIN$", "r", encoding="utf-8", errors="replace")


# ---------- ввод ----------
def say(text: str = "") -> None:
    print(text, flush=True)


def ask(prompt: str, default: str = "") -> str:
    hint = f" [{default}]" if default else ""
    v = input(f"{prompt}{hint}: ").replace("﻿", "").strip().strip('"').strip("'")
    return v or default


def ask_secret(prompt: str, current: str = "") -> str:
    hint = f" [Enter — оставить …{current[-4:]}]" if current else ""
    try:
        v = getpass.getpass(f"{prompt}{hint} (ввод скрыт, вставка — правый клик или Ctrl+V): ").strip()
    except Exception:
        v = input(f"{prompt}{hint}: ").strip()
    if v:
        say(f"   принято: …{v[-4:]} ({len(v)} символов)")
    return v or current


def ask_yes(prompt: str, default: bool = True) -> bool:
    d = "Д/н" if default else "д/Н"
    while True:
        v = input(f"{prompt} [{d}]: ").replace("﻿", "").strip().lower()
        if not v:
            return default
        if v in ("д", "да", "y", "yes", "l"):     # l — «д» на английской раскладке
            return True
        if v in ("н", "нет", "n", "no", "т"):      # т — «n» на русской раскладке
            return False


def ask_int(prompt: str, default: int, lo: int, hi: int) -> int:
    while True:
        v = ask(prompt, str(default))
        if v.isdigit() and lo <= int(v) <= hi:
            return int(v)
        say(f"   нужно число от {lo} до {hi}")


def pause(msg: str = "Нажмите Enter…") -> None:
    try:
        input(msg)
    except EOFError:
        pass


# ---------- проверки ключей ----------
def check_google(creds: Path, sheet_id: str) -> tuple[bool, str]:
    try:
        from .sheets import GoogleSheets, a1
        gw = GoogleSheets(str(creds), sheet_id)
        row = gw.get([a1("Заказы", "B2:H2")])[0]
        return True, f"таблица открылась, заголовки «Заказов»: {', '.join(map(str, row[0][:3])) if row else '—'}"
    except Exception as e:
        msg = str(e)
        if "403" in msg or "PERMISSION_DENIED" in msg:
            return False, "нет доступа: расшарьте таблицу на email сервисного аккаунта (Редактор)"
        if "404" in msg:
            return False, "таблица не найдена — проверьте ссылку"
        if "Unable to parse range" in msg:
            return False, "в таблице нет вкладки «Заказы»"
        return False, msg[:300]


def check_wb(token: str) -> tuple[bool, str]:
    import requests
    try:
        r = requests.get("https://marketplace-api.wildberries.ru/api/v3/orders/new",
                         headers={"Authorization": token}, timeout=30)
        if r.status_code == 200:
            return True, f"ключ работает, новых сборочных заданий: {len(r.json().get('orders', []))}"
        return False, f"WB ответил {r.status_code}: {r.text[:200]}"
    except Exception as e:
        return False, str(e)[:300]


def check_ozon(client_id: str, api_key: str) -> tuple[bool, str]:
    import requests
    try:
        r = requests.post("https://api-seller.ozon.ru/v3/product/list",
                          headers={"Client-Id": client_id, "Api-Key": api_key},
                          json={"filter": {"visibility": "ALL"}, "last_id": "", "limit": 1}, timeout=30)
        if r.status_code == 200:
            return True, f"ключ работает, товаров в кабинете: {r.json().get('result', {}).get('total', '?')}"
        return False, f"Ozon ответил {r.status_code}: {r.text[:200]}"
    except Exception as e:
        return False, str(e)[:300]


def check_vk(token: str) -> tuple[bool, str]:
    try:
        from .notify import vk_call
        res = vk_call(token, "groups.getById")
        groups = res.get("groups", res) if isinstance(res, dict) else res
        name = groups[0].get("name", "?") if groups else "?"
        return True, f"ключ сообщества «{name}» работает"
    except Exception as e:
        return False, str(e)[:300]


def check_mattermost_url(url: str) -> tuple[bool, str]:
    if not re.fullmatch(r"https?://[^/\s]+(/\S*)?/hooks/[A-Za-z0-9]+/?", url.strip()):
        return False, "ожидается адрес вида https://<сервер>/hooks/<ключ> (Интеграции → Входящие вебхуки)"
    return True, "адрес похож на входящий вебхук — проверьте тестовым уведомлением"


def check_dir(path: str) -> tuple[bool, str]:
    try:
        return (True, "папка доступна") if Path(path).is_dir() else (False, "папка не найдена или нет доступа")
    except OSError as e:
        return False, str(e)[:200]


def report(ok_msg: tuple[bool, str]) -> bool:
    ok, msg = ok_msg
    say(("   ✔ " if ok else "   ✘ ") + msg)
    return ok


# ---------- конфиг ----------
def load_raw(path: Path) -> dict:
    data = {k: dict(v) for k, v in DEFAULTS.items()}
    if path.exists():
        with open(path, "rb") as f:
            for sec, vals in tomllib.load(f).items():
                data.setdefault(sec, {}).update(vals)
    return data


def save_raw(path: Path, data: dict) -> None:
    header = ("Настройки PPTable. Создано мастером — проще менять через PPTable.exe -> «Изменить настройки».\n"
              "Здесь ключи доступа: файл никому не пересылайте.")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(dumps(data, header), encoding="utf-8")
    os.replace(tmp, path)


def parse_sheet_id(v: str) -> str:
    m = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]+)", v)
    return m.group(1) if m else v.strip()


# ---------- шаги мастера ----------
def step_install() -> Path:
    """Копирует PPTable.exe в постоянную папку, чтобы планировщик не ссылался на «Загрузки»."""
    here = app_dir()
    if not is_frozen():
        return here
    if (here / "config.toml").exists() or here == DEFAULT_INSTALL:
        return here
    say(f"Программа запущена из {here}.")
    target = Path(ask("Папка, куда установить программу (там же будут настройки и логи)", str(DEFAULT_INSTALL)))
    if target.resolve() == here:
        return here
    target.mkdir(parents=True, exist_ok=True)
    shutil.copy2(sys.executable, target / Path(sys.executable).name)
    say(f"   ✔ скопирована в {target}")
    return target


def wizard(cfg_path: Path) -> None:
    base = cfg_path.parent
    data = load_raw(cfg_path)
    g, wb, oz, files, run, nt = (data[k] for k in ("google", "wb", "ozon", "files", "run", "notify"))

    say("\n=== 1/6. Google-таблица ===")
    creds = base / g.get("credentials_file", "service-account.json")
    while True:
        cur = str(creds) if creds.exists() else ""
        p = ask("Путь к JSON-ключу сервисного аккаунта Google (можно перетащить файл в окно)", cur)
        src = Path(p)
        if not p or not src.is_file():
            say(f"   ✘ файл не найден: {p}")
            continue
        try:
            info = json.loads(src.read_text(encoding="utf-8-sig"))   # -sig: если файл пересохраняли в Блокноте
            email = info["client_email"]
        except Exception:
            say("   ✘ это не JSON-ключ сервисного аккаунта (нужен файл, скачанный в «Ключах» сервисного аккаунта)")
            continue
        if src.resolve() != creds.resolve():
            shutil.copy2(src, creds)
        g["credentials_file"] = creds.name
        say(f"   ✔ сервисный аккаунт: {email}")
        say(f"     Таблица должна быть расшарена на этот адрес с правом «Редактор».")
        break
    while True:
        g["spreadsheet_id"] = parse_sheet_id(ask("Ссылка на Google-таблицу", g.get("spreadsheet_id", "")))
        if report(check_google(creds, g["spreadsheet_id"])) or not ask_yes("Ввести заново?", True):
            break

    say("\n=== 2/6. Wildberries ===")
    wb["enabled"] = ask_yes("Забирать заказы WB?", wb.get("enabled", True))
    if wb["enabled"]:
        while True:
            wb["token"] = ask_secret("Токен WB (категории «Маркетплейс» и «Контент»)", wb.get("token", ""))
            if report(check_wb(wb["token"])) or not ask_yes("Ввести заново?", True):
                break
        wb["client_name"] = ask("Клиент в таблице для WB", wb.get("client_name", ""))

    say("\n=== 3/6. Ozon ===")
    oz["enabled"] = ask_yes("Забирать заказы Ozon?", oz.get("enabled", True))
    if oz["enabled"]:
        while True:
            oz["client_id"] = ask("Ozon Client-Id", str(oz.get("client_id", "")))
            oz["api_key"] = ask_secret("Ozon API-ключ", oz.get("api_key", ""))
            if report(check_ozon(oz["client_id"], oz["api_key"])) or not ask_yes("Ввести заново?", True):
                break
        oz["client_name"] = ask("Клиент в таблице для Ozon", oz.get("client_name", ""))
        oz["auto_ship"] = ask_yes("После копирования макетов автоматически нажимать «Собрать» "
                                  "(-> «Ожидают отгрузки»)?", oz.get("auto_ship", True))

    say("\n=== 4/6. Папки с макетами ===")
    for key, title in (("library_root", "Библиотека макетов"), ("dest_root", "Куда копировать для печати")):
        while True:
            files[key] = ask(title, files.get(key, ""))
            if report(check_dir(files[key])) or not ask_yes("Ввести заново?", True):
                break

    say("\n=== 5/6. Уведомления ===")
    configured = nt.get("vk_token") or nt.get("mattermost_webhook")
    cur = {"vk": 1, "mattermost": 2}.get(nt.get("channel", "vk"), 0) if configured else 0
    say("   1 — VK (бот сообщества)\n   2 — Mattermost (входящий вебхук)\n   0 — не присылать")
    choice = ask_int("Куда присылать уведомления, когда что-то случилось", cur, 0, 2)
    nt["channel"] = {1: "vk", 2: "mattermost", 0: "none"}[choice]
    if choice == 2:
        while True:
            nt["mattermost_webhook"] = ask_secret("Адрес входящего вебхука Mattermost (https://…/hooks/…)",
                                                  nt.get("mattermost_webhook", ""))
            if report(check_mattermost_url(nt["mattermost_webhook"])) or not ask_yes("Ввести заново?", True):
                break
        nt["mattermost_channel"] = ask("Канал (Enter — канал из настроек вебхука)",
                                       nt.get("mattermost_channel", ""))
    if choice == 1:
        while True:
            nt["vk_token"] = ask_secret("Ключ доступа сообщества (право «Сообщения сообщества»)",
                                        nt.get("vk_token", ""))
            if report(check_vk(nt["vk_token"])) or not ask_yes("Ввести заново?", True):
                break
        cur = ", ".join(map(str, nt.get("vk_peers", [])))
        peers = ask("Кому писать: ссылки на страницы и/или номера бесед через запятую", cur)
        nt["vk_peers"] = [int(p) if re.fullmatch(r"-?\d+", p) else p
                          for p in (x.strip() for x in peers.split(",")) if p]
        say("     Каждый получатель должен один раз написать сообществу (ссылка vk.com/im?sel=-<номер сообщества>).")

    say("\n=== 6/6. Режим и расписание ===")
    sgp = data["sgp"]
    sgp["enabled"] = ask_yes("Сначала искать товар на складе готовой продукции (СГП) и списывать оттуда, "
                             "а в производство — только чего нет?", bool(sgp.get("enabled", True)))
    run["interval_minutes"] = ask_int("Как часто запускаться, минут", int(run.get("interval_minutes", 10)), 2, 120)
    say("Режим работы:\n  1 — тестовый: только пишет в лог, что сделал бы (ничего не записывает, не копирует, "
        "не собирает)\n  2 — боевой")
    run["dry_run"] = ask("Выберите 1 или 2", "1" if run.get("dry_run", True) else "2") != "2"

    save_raw(cfg_path, data)
    say(f"\n✔ Настройки сохранены: {cfg_path}")


# ---------- действия ----------
def run_cmd(cfg_path: Path, *args: str) -> None:
    from .__main__ import main
    try:
        main([*args, "--config", str(cfg_path)])
    except SystemExit as e:
        if e.code not in (0, None):
            say(str(e.code))
    except Exception as e:
        say(f"Ошибка: {e}")


def schedule(cfg_path: Path) -> None:
    data = load_raw(cfg_path)
    interval = int(data["run"].get("interval_minutes", 10))
    if is_frozen():
        command, arguments = sys.executable, f'run --config "{cfg_path}"'
    else:
        command, arguments = sys.executable, f'-m pptable run --config "{cfg_path}"'
    ok, msg = tasks.register(command, arguments, str(cfg_path.parent), interval)
    if ok:
        say(f"✔ Задача «{tasks.TASK_NAME}» в Планировщике задач: каждые {interval} мин и при входе в Windows.")
    else:
        say(f"✘ Не удалось создать задачу: {msg}")


def open_log(cfg_path: Path) -> None:
    data = load_raw(cfg_path)
    log = cfg_path.parent / data["run"].get("log_file", "logs/pptable.log")
    if log.exists():
        os.startfile(log)  # noqa: S606 — открыть в Блокноте/по ассоциации
    else:
        say("Лога пока нет.")


def menu(cfg_path: Path) -> None:
    while True:
        data = load_raw(cfg_path)
        st = tasks.status()
        mode = "ТЕСТОВЫЙ (ничего не пишет)" if data["run"].get("dry_run", True) else "БОЕВОЙ"
        say(f"\n===== {APP} =====")
        say(f"Папка: {cfg_path.parent}")
        say(f"Режим: {mode}")
        say("Планировщик: " + (st.replace("\n", "\n             ") if st else "задачи нет"))
        say("""
 1  Изменить настройки
 2  Проверка (таблица, папки, категории товаров)
 3  Пробный прогон (покажет, что сделал бы)
 4  Тестовое уведомление (VK / Mattermost)
 5  Переключить режим: тестовый / боевой
 6  Поставить / обновить задачу в планировщике
 7  Запустить задачу сейчас
 8  Убрать задачу из планировщика
 9  Открыть лог
 0  Выход""")
        c = input("Выберите пункт: ").strip()
        if c == "1":
            wizard(cfg_path)
            schedule(cfg_path)
        elif c == "2":
            run_cmd(cfg_path, "check")
        elif c == "3":
            run_cmd(cfg_path, "run", "--dry-run")
        elif c == "4":
            run_cmd(cfg_path, "notify-test")
        elif c == "5":
            data["run"]["dry_run"] = not data["run"].get("dry_run", True)
            if not data["run"]["dry_run"] and not ask_yes(
                    "Боевой режим: заказы будут записываться в таблицу, макеты копироваться, Ozon — собираться. "
                    "Включить?", False):
                continue
            save_raw(cfg_path, data)
            say("✔ Режим: " + ("тестовый" if data["run"]["dry_run"] else "боевой"))
        elif c == "6":
            schedule(cfg_path)
        elif c == "7":
            ok, msg = tasks.run_now()
            say("✔ Запущено, результат — в логе" if ok else f"✘ {msg}")
        elif c == "8":
            ok, msg = tasks.unregister()
            say("✔ Задача удалена" if ok else f"✘ {msg}")
        elif c == "9":
            open_log(cfg_path)
        elif c == "0" or c == "":
            return
        if c not in ("9",):
            pause()


def interactive(cfg_path: Path | None = None) -> int:
    ensure_console()
    try:
        say(f"{APP} — автозаполнение таблицы из заказов WB/Ozon FBS")
        if cfg_path is None:
            cfg_path = step_install() / "config.toml"
        if not cfg_path.exists():
            say("Первый запуск: ответьте на вопросы. В квадратных скобках — значение по умолчанию (Enter).")
            wizard(cfg_path)
            run_cmd(cfg_path, "check")
            if load_raw(cfg_path)["notify"].get("channel", "vk") != "none" and ask_yes("Отправить тестовое уведомление?"):
                run_cmd(cfg_path, "notify-test")
            if ask_yes("Поставить задачу в Планировщик задач (автозапуск)?", True):
                schedule(cfg_path)
            if load_raw(cfg_path)["run"].get("dry_run", True):
                say("\nСейчас включён ТЕСТОВЫЙ режим: проверьте лог (пункт 9 меню), затем включите боевой (пункт 5).")
        menu(cfg_path)
        return 0
    except (KeyboardInterrupt, EOFError):
        return 0
    except Exception as e:
        say(f"\nОшибка: {e}")
        pause()
        return 1


if __name__ == "__main__":
    sys.exit(interactive())
