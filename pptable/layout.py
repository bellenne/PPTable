"""Раскладка колонок трёх вкладок таблицы.

Скрипт пишет ТОЛЬКО в колонки ручного ввода, перечисленные здесь.
Колонки с формулами не трогаются никогда.
При старте заголовки сверяются с ожидаемыми — если кто-то вставил/сдвинул
колонку, скрипт остановится, а не начнёт писать не туда.
"""
from dataclasses import dataclass, field


@dataclass(frozen=True)
class SheetLayout:
    title: str
    header_row: int
    first_data_row: int
    key_col: str
    # колонки ручного ввода, которые должны быть пустыми в "свободной" строке
    input_cols: tuple[str, ...]
    # ожидаемые заголовки: колонка -> текст (сравнение без учёта регистра/пробелов)
    headers: dict[str, str] = field(default_factory=dict)
    # колонка с формулой, по которой проверяем, что формулы протянуты до строки
    formula_probe_col: str = ""


ORDERS = SheetLayout(
    title="Заказы",
    header_row=2,
    first_data_row=3,
    key_col="B",
    input_cols=("B", "C", "H", "I", "J", "K"),
    headers={
        "B": "Номер заказа",
        "C": "Дата поступления макета на производво",
        "F": "Ускоренный",
        "G": "Рекламация",
        "H": "Клиент",
        "I": "Направление",
    },
    formula_probe_col="A",
)

ITEMS = SheetLayout(
    title="Состав заказа поштучно",
    header_row=3,
    first_data_row=4,
    key_col="F",
    input_cols=("F", "G", "J", "K", "L", "M", "N", "O", "P"),
    headers={
        "F": "Номер заказа",
        "G": "Номер позиции в заказе",
        "J": "Комментарий к позиции",
        "K": "Изображение",
        "L": "Вид товара",
        "M": "Материал",
        "N": "Ширина изд.",
        "O": "Высота изд.",
        "P": "Кол-во макетов",
        "AN": "Цена товара по CRM, руб",
    },
    formula_probe_col="H",
)

MAKETY = SheetLayout(
    title="Макеты",
    header_row=1,
    first_data_row=2,
    key_col="C",
    input_cols=("C", "G", "J", "K"),
    headers={
        "C": "ID товара",
        "E": "Ширина (макета)",
        "F": "Высота (макета)",
        "H": "Название макета",
        "K": "Дата готовности макета",
        "N": "Отклонен",
        "O": "Готов к RIP",
    },
    formula_probe_col="H",
)

# отдельные колонки, которые используются в коде
ORD_NUMBER, ORD_DATE, ORD_URGENT, ORD_CLIENT, ORD_DIRECTION = "B", "C", "F", "H", "I"
ITM_ORDER, ITM_POS, ITM_COMMENT, ITM_ARTICLE, ITM_TYPE = "F", "G", "J", "K", "L"
ITM_MATERIAL, ITM_WIDTH, ITM_HEIGHT, ITM_LAYOUTS, ITM_PRICE = "M", "N", "O", "P", "AN"
MK_ID, MK_NAME, MK_DATE, MK_REJECTED, MK_READY = "C", "H", "K", "N", "O"
MK_WIDTH, MK_HEIGHT = "E", "F"


def col_to_idx(col: str) -> int:
    """'A' -> 1, 'AN' -> 40"""
    n = 0
    for ch in col.upper():
        n = n * 26 + ord(ch) - 64
    return n


def idx_to_col(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def norm_header(s) -> str:
    return " ".join(str(s or "").split()).lower()
