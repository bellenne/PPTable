from dataclasses import dataclass, field
import re

SIZE_RE = re.compile(r"(\d{2,3})\s*[xхXХ]\s*(\d{2,3})")


@dataclass
class OrderItem:
    article: str          # артикул продавца (vendorCode / offer_id)
    name: str             # название товара на маркетплейсе
    qty: int
    price: float | None = None
    category: str = ""    # предмет WB / тип товара Ozon
    ptype: str = ""       # тип товара в сервисе (wallpaper / mesh / painting) — ставит Importer

    @property
    def size(self) -> tuple[int, int] | None:
        """Ширина и высота из артикула: BR-FLW-25_500x270 -> (500, 270)."""
        m = SIZE_RE.search(self.article)
        return (int(m.group(1)), int(m.group(2))) if m else None


@dataclass
class Order:
    source: str           # "wb" | "ozon"
    number: str | int     # как пишем в таблицу: WB — число, Ozon — строка
    client: str
    items: list[OrderItem] = field(default_factory=list)


def norm_order_number(v) -> str:
    """Приводит номер заказа к строке для сравнения.

    В таблице номера WB лежат числом (5633347306 / 5.633347306E9),
    Ozon — строкой (0113683613-0066-1). Ведущие нули Ozon сохраняем.
    """
    if v is None:
        return ""
    if isinstance(v, bool):
        return ""
    if isinstance(v, (int, float)):
        return str(int(v))
    s = str(v).strip()
    if re.fullmatch(r"\d+(\.0+)?", s):
        return str(int(float(s)))
    return s


def norm_article(a: str) -> str:
    """Ключ для сопоставления артикула с папкой библиотеки.

    В библиотеке встречаются OP_500х270_016 (подчёркивание, кириллическая х)
    и «NF-DET-02 _400x270» (пробел) — всё это считаем одним артикулом.
    """
    return a.strip().lower().replace("х", "x").replace("_", "-").replace(" ", "")
