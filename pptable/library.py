"""Библиотека готовых макетов на UNC и копирование файлов в папку печати.

Структура библиотеки обоев (у сетки и картин — любая, ищем рекурсивно):
    <корень>/<размер, напр. 300x270>/<АРТИКУЛ>/
        АРТИКУЛ.jpg             — сам макет
        миниатюра АРТИКУЛ.jpg   — миниатюра
        qr АРТИКУЛ.jpg, АРТИКУЛ_наклейка.jpg — не нужны
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import time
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


def _is_aux(name: str) -> bool:
    low = name.strip().lower()
    return low.startswith("qr ") or low.startswith("миниатюра") or "наклейка" in low


class Library:
    """Поиск макета по артикулу.

    recursive=False — структура обоев: <корень>/<размер>/<АРТИКУЛ>/ (быстро, 2 уровня).
    recursive=True  — ищем во всех вложенных папках (до max_depth) и папку с именем артикула,
                      и файл с именем артикула. Список кешируется на cache_minutes, при промахе
                      пересобирается (вдруг макет только что положили).
    """

    def __init__(self, roots, recursive: bool = False, max_depth: int = 4,
                 cache_file: Path | None = None, cache_minutes: float = 60):
        roots = [roots] if isinstance(roots, (str, Path)) else list(roots)
        self.roots = [Path(r) for r in roots]
        self.root = self.roots[0] if self.roots else Path(".")
        self.recursive, self.max_depth = recursive, max_depth
        self.cache_file, self.cache_minutes = cache_file, cache_minutes
        self._entries: dict[str, Path] | None = None   # ключ артикула -> папка или файл
        self._fresh = False                              # индекс построен в этом запуске

    # --- индекс ---
    def _build(self) -> dict[str, Path]:
        entries: dict[str, Path] = {}
        files: dict[str, Path] = {}
        for root in self.roots:
            if not self.recursive:
                for size_dir in sorted(p for p in root.iterdir() if p.is_dir()):
                    for art_dir in sorted(p for p in size_dir.iterdir() if p.is_dir()):
                        entries.setdefault(norm_article(art_dir.name), art_dir)
                continue
            base_depth = len(root.parts)
            for dirpath, dirnames, filenames in os.walk(root):
                here = Path(dirpath)
                if len(here.parts) - base_depth >= self.max_depth:
                    dirnames[:] = []
                dirnames.sort()
                for d in dirnames:
                    entries.setdefault(norm_article(d), here / d)
                for f in sorted(filenames):
                    p = here / f
                    if p.suffix.lower() in IMAGE_EXT and not _is_aux(p.stem):
                        files.setdefault(norm_article(p.stem), p)
        for k, p in files.items():      # папка артикула важнее одноимённого файла
            entries.setdefault(k, p)
        log.info("Библиотека %s: %d артикулов", ", ".join(map(str, self.roots)), len(entries))
        return entries

    def _index(self, force: bool = False) -> dict[str, Path]:
        if self._entries is not None and not force:
            return self._entries
        if not force and self.cache_file and self.cache_file.exists():
            try:
                data = json.loads(self.cache_file.read_text(encoding="utf-8"))
                if (data.get("roots") == [str(r) for r in self.roots]
                        and time.time() - data.get("ts", 0) < self.cache_minutes * 60):
                    self._entries = {k: Path(v) for k, v in data["entries"].items()}
                    return self._entries
            except (ValueError, KeyError, OSError):
                pass
        self._entries = self._build()
        self._fresh = True
        if self.cache_file:
            try:
                self.cache_file.parent.mkdir(parents=True, exist_ok=True)
                self.cache_file.write_text(json.dumps({"roots": [str(r) for r in self.roots], "ts": time.time(),
                                                       "entries": {k: str(v) for k, v in self._entries.items()}},
                                                      ensure_ascii=False), encoding="utf-8")
            except OSError:
                pass
        return self._entries

    def _lookup(self, article: str, idx: dict[str, Path]) -> Path | None:
        hit = idx.get(norm_article(article))
        if hit is None:
            # BR-BFL-01_400x270-KK, GM-015_300x250-NEW лежат в папках без приписки.
            # Точное совпадение важнее: если есть папка именно с -KK, берётся она (выше).
            base = SUFFIX_RE.sub("", article.strip())
            if base != article.strip():
                hit = idx.get(norm_article(base))
        return hit

    def find(self, article: str) -> LayoutFiles | None:
        hit = self._lookup(article, self._index())
        if (hit is None or not hit.exists()) and not self._fresh and (self.recursive or self.cache_file):
            hit = self._lookup(article, self._index(force=True))   # кеш устарел — пересобираем один раз
        if hit is None:
            return None
        if hit.is_file():
            mini = next((f for f in hit.parent.iterdir() if f.is_file()
                         and norm_article(f.stem) == norm_article("миниатюра " + hit.stem)), None)
            return LayoutFiles(hit, mini)
        folder = hit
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
