from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Rules:
    # какие категории маркетплейса считать обоями (предмет WB / тип товара Ozon), без учёта регистра
    wb_categories: list[str] = field(default_factory=lambda: ["Фотообои"])
    ozon_categories: list[str] = field(default_factory=lambda: ["Фотообои"])
    product_type: str = "Обои"
    material: str = "Песок"
    position_comment: str = "М"
    direction: str = "Маркетплейсы"
    urgent: bool = True
    source_mark_column: str = "S"       # пометка "авто" в Заказах; "" — не ставить
    source_mark_value: str = "авто"


@dataclass
class Files:
    library_root: str = r"\\192.168.2.99\макеты на печать\WB_FBS\ОБОИ (НОВЫЕ МАКЕТЫ)"
    dest_root: str = r"\\192.168.2.99\макеты на печать\ПЕСОК"
    date_folder_format: str = "%d.%m"   # подпапка дня: 11.11
    copy_miniature: bool = True         # миниатюра как "<заказ> поз N.jpg"
    mark_ready_for_rip: bool = True     # после копирования ставить "Готов к RIP" и дату
    retry_hours: float = 24             # сколько часов повторять, если макета нет в библиотеке


@dataclass
class Config:
    spreadsheet_id: str
    credentials_file: str
    wb_enabled: bool
    wb_token: str
    wb_client_name: str
    wb_lookback_days: float
    wb_statuses: list[str]
    ozon_enabled: bool
    ozon_client_id: str
    ozon_api_key: str
    ozon_client_name: str
    ozon_statuses: list[str]
    ozon_auto_ship: bool
    rules: Rules
    files: Files
    dry_run: bool
    state_file: Path
    log_file: Path
    cache_dir: Path
    formula_buffer_rows: int
    chat_webhook: str = ""
    chat_repeat_hours: float = 1
    vk_token: str = ""
    vk_peers: list = field(default_factory=list)


def load_config(path: str | Path) -> Config:
    path = Path(path)
    base = path.parent
    with open(path, "rb") as f:
        c = tomllib.load(f)
    g, wb, oz, run = c.get("google", {}), c.get("wb", {}), c.get("ozon", {}), c.get("run", {})
    nt = c.get("notify", {})
    return Config(
        spreadsheet_id=g["spreadsheet_id"],
        credentials_file=str(base / g.get("credentials_file", "service-account.json")),
        wb_enabled=wb.get("enabled", True),
        wb_token=wb.get("token", ""),
        wb_client_name=wb.get("client_name", "WB FBS КАСТОМ КРАФТ"),
        wb_lookback_days=wb.get("lookback_days", 3),
        wb_statuses=wb.get("statuses", ["new", "confirm"]),
        ozon_enabled=oz.get("enabled", True),
        ozon_client_id=str(oz.get("client_id", "")),
        ozon_api_key=oz.get("api_key", ""),
        ozon_client_name=oz.get("client_name", "OZON FBS SEBRELLE"),
        ozon_statuses=oz.get("statuses", ["awaiting_packaging"]),
        ozon_auto_ship=oz.get("auto_ship", False),
        rules=Rules(**c.get("rules", {})),
        files=Files(**c.get("files", {})),
        dry_run=run.get("dry_run", True),
        state_file=base / run.get("state_file", "state.json"),
        log_file=base / run.get("log_file", "logs/pptable.log"),
        cache_dir=base / run.get("cache_dir", "cache"),
        formula_buffer_rows=run.get("formula_buffer_rows", 1000),
        chat_webhook=nt.get("chat_webhook", ""),
        chat_repeat_hours=nt.get("repeat_hours", 1),
        vk_token=nt.get("vk_token", ""),
        vk_peers=nt.get("vk_peers", []),
    )
