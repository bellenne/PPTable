"""Библиотека готовых макетов на UNC и копирование файлов в папку печати.

Структура библиотеки:
    <корень>/<размер, напр. 300x270>/<АРТИКУЛ>/
        АРТИКУЛ.jpg             — сам макет
        миниатюра АРТИКУЛ.jpg   — миниатюра
        qr АРТИКУЛ.jpg, АРТИКУЛ_наклейка.jpg — не нужны
"""
from __future__ import annotations

import logging
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from .models import norm_article
from .notify import alert

log = logging.getLogger(__name__)

IMAGE_EXT = {".jpg", ".jpeg", ".tif", ".tiff", ".png", ".pdf"}
BAD_CHARS = re.compile(r'[\\/:*?"<>|\r\n\t]')
SUFFIX_RE = re.compile(r"[-_\s]*(new|kk)$", re.IGNORECASE)


@dataclass
class LayoutFiles:
    main: Path
    miniature: Path | None


class Library:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self._dirs: dict[str, Path] | None = None

    def _index(self) -> dict[str, Path]:
        """Артикул -> папка. Строится один раз за запуск (2 уровня каталогов)."""
        if self._dirs is None:
            dirs: dict[str, Path] = {}
            for size_dir in sorted(p for p in self.root.iterdir() if p.is_dir()):
                for art_dir in sorted(p for p in size_dir.iterdir() if p.is_dir()):
                    key = norm_article(art_dir.name)
                    if key in dirs:
                        log.warning("Артикул %s есть в двух папках: %s и %s — беру первую",
                                    art_dir.name, dirs[key], art_dir)
                        continue
                    dirs[key] = art_dir
            self._dirs = dirs
            log.info("Библиотека: %d папок артикулов", len(dirs))
        return self._dirs

    def find(self, article: str) -> LayoutFiles | None:
        idx = self._index()
        folder = idx.get(norm_article(article))
        if folder is None:
            # BR-BFL-01_400x270-KK, GM-015_300x250-NEW лежат в папках без приписки.
            # Точное совпадение важнее: если есть папка именно с -KK, берётся она (выше).
            base = SUFFIX_RE.sub("", article.strip())
            if base != article.strip():
                folder = idx.get(norm_article(base))
        if folder is None:
            return None
        key = norm_article(folder.name)
        mains, minis = [], []
        for f in folder.iterdir():
            if not f.is_file() or f.suffix.lower() not in IMAGE_EXT:
                continue
            low = f.stem.strip().lower()
            if low.startswith("qr ") or "наклейка" in low:
                continue
            (minis if low.startswith("миниатюра") else mains).append(f)
        # макет: файл с именем папки; иначе единственный «основной» файл
        # (бывает «ZN-05_500x270 (исправлено).jpg», «AG-BR-021_400x270_замена.jpg»)
        exact = [f for f in mains if norm_article(f.stem) == key]
        if exact:
            main = exact[0]
        elif len(mains) == 1:
            main = mains[0]
        else:
            if mains:
                log.warning("%s: несколько файлов-кандидатов %s — не знаю, какой макет", folder,
                            [f.name for f in mains], extra=alert(f"ambig:{folder.name}"))
            return None
        mini = minis[0] if len(minis) == 1 else next(
            (f for f in minis if norm_article(f.stem) == norm_article("миниатюра " + folder.name)), None)
        return LayoutFiles(main, mini)


def safe_filename(name: str, max_len: int = 180) -> str:
    name = BAD_CHARS.sub("_", str(name)).strip().rstrip(".")
    return name[:max_len].rstrip()


def copy_file(src: Path, dst: Path) -> bool:
    """Копирует через временный файл. Возвращает False, если такой файл уже лежит в папке."""
    if dst.exists() and dst.stat().st_size == src.stat().st_size:
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".part")
    shutil.copyfile(src, tmp)
    os.replace(tmp, dst)
    return True
