from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

SHARE = r"\\192.168.2.99\макеты на печать"


@dataclass
class Rules:
    direction: str = "Маркетплейсы"
    urgent: bool = True
    source_mark_column: str = "S"       # пометка "авто" в Заказах; "" — не ставить
    source_mark_value: str = "авто"
    # устаревшие настройки (до появления типов товаров) — используются как настройки обоев
    wb_categories: list[str] | None = None
    ozon_categories: list[str] | None = None
    product_type: str | None = None
    material: str | None = None
    position_comment: str | None = None


@dataclass
class Files:
    date_folder_format: str = "%d.%m"   # подпапка дня: 11.11
    mark_ready_for_rip: bool = True     # после копирования ставить "Готов к RIP" и дату
    retry_hours: float = 24             # сколько часов повторять, если макета нет в библиотеке
    # устаревшие настройки — используются как настройки обоев
    library_root: str | None = None
    dest_root: str | None = None
    copy_miniature: bool | None = None


@dataclass
class Sgp:
    """Склад готовой продукции: перед записью в таблицу ищем товар на складе."""
    enabled: bool = True
    base_url: str = "https://customcraft-mes.ru"
    reason: str = "Заказ маркетплейса FBS"   # причина списания в истории СГП
    wait_minutes: float = 60                # СГП недоступен: столько ждём, потом пишем в производство


@dataclass
class ProductType:
    """Тип товара: как его узнать в заказе, как заполнить таблицу и откуда/куда копировать макет."""
    key: str
    title: str
    enabled: bool = True
    # товар относится к типу, если категория маркетплейса в списке И артикул подходит под шаблон
    wb_categories: list[str] = field(default_factory=list)
    ozon_categories: list[str] = field(default_factory=list)
    article_regex: str = ""                  # пусто — любой артикул с размером ШxВ
    # что пишется в «Состав заказа поштучно»
    product_type: str = ""                   # L «Вид товара»
    material: str = ""                       # M «Материал»
    position_comment: str = ""               # J «Комментарий к позиции» («М» — нужна миниатюра)
    # размер макета в «Макетах» (E/F) = размер изделия + припуск; None — таблица считает сама
    layout_margin_cm: int | None = None
    # макеты: где искать (по имени артикула) и куда класть для печати
    library_roots: list[str] = field(default_factory=list)
    library_recursive: bool = True           # искать во вложенных папках любой глубины (до 4 уровней)
    dest_root: str = ""
    copy_miniature: bool = False

    def matches_article(self, article: str) -> bool:
        return not self.article_regex or re.search(self.article_regex, article.strip(), re.IGNORECASE) is not None


DEFAULT_TYPES: dict[str, dict] = {
    "wallpaper": dict(
        title="Фотообои", wb_categories=["Фотообои"], ozon_categories=["Фотообои"],
        product_type="Обои", material="Песок", position_comment="М",
        library_roots=[SHARE + r"\WB_FBS\ОБОИ (НОВЫЕ МАКЕТЫ)"], library_recursive=False,
        dest_root=SHARE + r"\ПЕСОК", copy_miniature=True),
    "mesh": dict(
        title="Фотосетка", wb_categories=["Фотосетки для декора"], ozon_categories=["Фотосетка"],
        article_regex=r"^FF-", product_type="Фотосетка", material="Баннерная Сетка",
        library_roots=[SHARE + r"\WB_FBS"], dest_root=SHARE + r"\БАННЕРНАЯ СЕТКА"),
    "painting": dict(
        title="Картины", wb_categories=["Картины"], ozon_categories=["Картина"],
        article_regex=r"^КРТ-", product_type="3D Модульные картины", material="Баннер литой",
        layout_margin_cm=13,
        library_roots=[SHARE + r"\WB_FBS"], dest_root=SHARE + r"\Баннер литой"),
}
TYPE_FIELDS = set(ProductType.__dataclass_fields__) - {"key"}


def build_types(c: dict, rules: Rules, files: Files) -> list[ProductType]:
    """Типы из секций [type_wallpaper], [type_mesh], [type_painting] поверх значений по умолчанию.

    Старые конфиги (обои настраивались в [rules]/[files]) продолжают работать.
    """
    types = []
    for key, defaults in DEFAULT_TYPES.items():
        vals = dict(defaults)
        if key == "wallpaper":
            legacy = {"wb_categories": rules.wb_categories, "ozon_categories": rules.ozon_categories,
                      "product_type": rules.product_type, "material": rules.material,
                      "position_comment": rules.position_comment, "copy_miniature": files.copy_miniature,
                      "dest_root": files.dest_root,
                      "library_roots": [files.library_root] if files.library_root else None}
            vals.update({k: v for k, v in legacy.items() if v is not None})
        section = c.get(f"type_{key}", {})
        vals.update({k: v for k, v in section.items() if k in TYPE_FIELDS})
        if isinstance(vals.get("library_roots"), str):
            vals["library_roots"] = [vals["library_roots"]]
        types.append(ProductType(key=key, **vals))
    return types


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
    notify_channel: str = "vk"           # "vk" | "mattermost" | "none"
    mattermost_webhook: str = ""
    mattermost_channel: str = ""
    mattermost_username: str = ""
    types: list[ProductType] = field(default_factory=list)
    sgp: Sgp = field(default_factory=lambda: Sgp(enabled=False))   # в тестах по умолчанию выключен

    def __post_init__(self):
        if not self.types:   # Config, собранный напрямую (тесты), — типы по умолчанию + старые [rules]/[files]
            self.types = build_types({}, self.rules, self.files)

    def type(self, key: str) -> ProductType:
        for t in self.types:
            if t.key == key:
                return t
        return self.types[0]   # задания из старых версий без типа — обои


def load_config(path: str | Path) -> Config:
    path = Path(path)
    base = path.parent
    with open(path, "rb") as f:
        c = tomllib.load(f)
    g, wb, oz, run = c.get("google", {}), c.get("wb", {}), c.get("ozon", {}), c.get("run", {})
    nt = c.get("notify", {})
    rules = Rules(**{k: v for k, v in c.get("rules", {}).items() if k in Rules.__dataclass_fields__})
    files = Files(**{k: v for k, v in c.get("files", {}).items() if k in Files.__dataclass_fields__})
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
        rules=rules,
        files=files,
        dry_run=run.get("dry_run", True),
        state_file=base / run.get("state_file", "state.json"),
        log_file=base / run.get("log_file", "logs/pptable.log"),
        cache_dir=base / run.get("cache_dir", "cache"),
        formula_buffer_rows=run.get("formula_buffer_rows", 1000),
        chat_webhook=nt.get("chat_webhook", ""),
        chat_repeat_hours=nt.get("repeat_hours", 1),
        vk_token=nt.get("vk_token", ""),
        vk_peers=nt.get("vk_peers", []),
        notify_channel=str(nt.get("channel", "vk")).strip().lower(),
        mattermost_webhook=nt.get("mattermost_webhook", ""),
        mattermost_channel=nt.get("mattermost_channel", ""),
        mattermost_username=nt.get("mattermost_username", ""),
        types=build_types(c, rules, files),
        sgp=Sgp(**{k: v for k, v in c.get("sgp", {}).items() if k in Sgp.__dataclass_fields__}),
    )
