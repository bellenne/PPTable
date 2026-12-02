"""Локальное состояние между запусками: очередь копирования, пропущенные заказы, отправленные уведомления."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path


class State:
    def __init__(self, path: Path):
        self.path = path
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        self.jobs: list[dict] = data.get("jobs", [])
        self.skipped: dict[str, dict] = data.get("skipped", {})
        self.alerts: dict[str, float] = data.get("alerts", {})          # ключ уведомления -> когда отправлено
        self.active_errors: list[str] = data.get("active_errors", [])   # ошибки, которые были в прошлый запуск
        # отправления Ozon, которые нужно «Собрать» после копирования макетов по всем позициям
        self.ship: dict[str, dict] = data.get("ship", {})
        # СГП: что списано по заказу (чтобы не списать дважды), ожидание недоступного СГП, этикетки за час
        self.sgp: dict[str, dict] = data.get("sgp", {})
        self.sgp_wait: dict[str, float] = data.get("sgp_wait", {})
        self.sgp_batch: dict = data.get("sgp_batch", {})

    def add_job(self, **job) -> None:
        if any(j["id"] == job["id"] for j in self.jobs):
            return
        job.setdefault("created", time.time())
        job.setdefault("attempts", 0)
        self.jobs.append(job)

    def note_skipped(self, number: str, reason: str) -> bool:
        """True, если о заказе сообщаем впервые (чтобы не засорять лог каждые 10 минут)."""
        first = number not in self.skipped or self.skipped[number]["reason"] != reason
        self.skipped[number] = {"reason": reason, "ts": time.time()}
        return first

    def save(self) -> None:
        week_ago = time.time() - 7 * 86400
        self.skipped = {k: v for k, v in self.skipped.items() if v["ts"] > week_ago}
        self.alerts = {k: v for k, v in self.alerts.items() if v > week_ago}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"jobs": self.jobs, "skipped": self.skipped, "alerts": self.alerts,
                                   "active_errors": self.active_errors, "ship": self.ship,
                                   "sgp": self.sgp, "sgp_wait": self.sgp_wait, "sgp_batch": self.sgp_batch},
                                  ensure_ascii=False, indent=1),
                       encoding="utf-8")
        os.replace(tmp, self.path)
