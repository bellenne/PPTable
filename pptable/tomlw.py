"""Минимальная запись TOML (стандартная библиотека умеет только читать)."""
from __future__ import annotations


def _value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_value(x) for x in v) + "]"
    s = str(v)
    if "\\" in s and "'" not in s and "\n" not in s:
        return "'" + s + "'"          # литеральная строка: удобно для путей \\server\share
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def dumps(data: dict, header: str = "") -> str:
    """{секция: {ключ: значение}} -> текст TOML. Вложенность — один уровень, как в config.toml."""
    out = [f"# {line}" if line else "#" for line in header.splitlines()]
    if out:
        out.append("")
    for section, values in data.items():
        out.append(f"[{section}]")
        for k, v in values.items():
            if v is None:
                continue
            out.append(f"{k} = {_value(v)}")
        out.append("")
    return "\n".join(out)
