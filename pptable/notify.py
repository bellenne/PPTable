"""Уведомления «когда что-то случилось»: VK-бот сообщества или Mattermost (переключатель channel),
плюс, по желанию, Google Chat.

Код помечает важные записи лога ключом:  log.error(..., extra=alert("err:wb"))
Обработчик собирает их за запуск, в конце уходит ОДНО сообщение в чат.

  * ключи "err:*" — сбои (API, таблица, шара). Повтор той же ошибки — не чаще раза в
    repeat_hours; когда сбой прошёл, приходит «снова работает».
  * остальные ключи — разовые события (заказ надо внести вручную, нет макета):
    по каждому ключу сообщение приходит один раз.
"""
from __future__ import annotations

import logging
import random
import re
import time

import requests

from .state import State

log = logging.getLogger(__name__)

ERROR_LABELS = {
    "err:wb": "получение заказов WB",
    "err:ozon": "получение заказов Ozon",
    "err:sheets": "запись в Google-таблицу",
    "err:layout": "проверка раскладки таблицы",
    "err:copy": "копирование макетов на шару",
    "err:crash": "запуск сервиса",
    "err:ship": "автосборка отправлений Ozon",
}
MAX_LEN = 15000  # общий предел сообщения; VK режется на части по VK_PART (лимит VK ~4096)
VK_PART = 3800
VK_API = "https://api.vk.com/method"
VK_VERSION = "5.199"


def alert(key: str, every_hours: float | None = None) -> dict:
    """extra для записи лога, которая должна уйти в чат."""
    return {"alert": key, "alert_every": every_hours}


class AlertCollector(logging.Handler):
    def __init__(self):
        super().__init__(logging.INFO)
        self.items: list[tuple[str, float | None, str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        key = getattr(record, "alert", None)
        if not key:
            return
        text = record.getMessage()
        if record.exc_info and record.exc_info[1] is not None:
            text += f"\n{type(record.exc_info[1]).__name__}: {str(record.exc_info[1])[:300]}"
        self.items.append((key, getattr(record, "alert_every", None), text))


class GoogleChatSender:
    name = "Google Chat"

    def __init__(self, webhook: str):
        self.webhook = webhook

    def send(self, text: str) -> bool:
        try:
            r = requests.post(self.webhook, json={"text": text}, timeout=20)
        except requests.RequestException as e:
            log.error("Google Chat: не удалось отправить уведомление: %s", e)
            return False
        if r.status_code >= 400:
            log.error("Google Chat ответил %s: %s", r.status_code, r.text[:300])
            return False
        return True


class MattermostSender:
    """Входящий вебхук Mattermost: POST {"text": …} на адрес вида https://<сервер>/hooks/<ключ>.

    channel/username — необязательно: переопределить канал и имя отправителя (если сервер это разрешает).
    """
    name = "Mattermost"

    def __init__(self, webhook: str, channel: str = "", username: str = ""):
        self.webhook, self.channel, self.username = webhook.strip(), channel.strip(), username.strip()

    def send(self, text: str) -> bool:
        payload = {"text": text}
        if self.channel:
            payload["channel"] = self.channel
        if self.username:
            payload["username"] = self.username
        try:
            r = requests.post(self.webhook, json=payload, timeout=20)
        except requests.RequestException as e:
            log.error("Mattermost: не удалось отправить уведомление: %s", e)
            return False
        if r.status_code >= 400:
            hint = " (вебхук не найден — проверьте адрес)" if r.status_code in (400, 404) else ""
            log.error("Mattermost ответил %s: %s%s", r.status_code, r.text[:300], hint)
            return False
        return True


class VkError(RuntimeError):
    pass


def vk_call(token: str, method: str, **params) -> dict | list:
    """Вызов VK API с ключом сообщества. Ключ передаётся в теле POST, а не в адресе."""
    data = {k: v for k, v in params.items() if v is not None}
    data.update(access_token=token, v=VK_VERSION)
    r = requests.post(f"{VK_API}/{method}", data=data, timeout=20)
    res = r.json()
    if "error" in res:
        e = res["error"]
        raise VkError(f"{method}: [{e.get('error_code')}] {e.get('error_msg')}")
    return res["response"]


VK_HINTS = {
    901: "пользователь не разрешил сообщения от сообщества — пусть напишет сообществу любое сообщение",
    917: "у бота нет доступа к беседе — добавьте сообщество в беседу и дайте доступ к сообщениям",
    7: "у ключа нет права «Сообщения сообщества»",
    5: "ключ доступа неверный или отозван",
}


class VkSender:
    """Бот сообщества ВКонтакте: messages.send получателям из peer_ids.

    Получатели в настройках: числовой peer_id, короткое имя страницы («example_user»)
    или ссылка на неё («https://vk.ru/example_user»). Человек должен разрешить сообщения
    от сообщества (достаточно один раз написать сообществу). Беседа —
    2000000000 + номер беседы, в которую добавлено сообщество (см. `python -m pptable vk-peers`).
    """
    name = "VK"

    def __init__(self, token: str, peers: list):
        self.token, self.peers = token, list(peers)
        self._ids: list[int] | None = None

    def peer_ids(self) -> list[int]:
        if self._ids is None:
            ids = []
            for p in self.peers:
                s = str(p).strip().rstrip("/")
                s = re.sub(r"^(https?://)?(m\.)?(vk\.(com|ru))/", "", s)
                if re.fullmatch(r"-?\d+", s):
                    ids.append(int(s))
                    continue
                obj = vk_call(self.token, "utils.resolveScreenName", screen_name=s)
                if not obj or obj.get("type") != "user":
                    raise VkError(f"«{p}» — не страница пользователя ВКонтакте")
                ids.append(int(obj["object_id"]))
            self._ids = ids
        return self._ids

    def send(self, text: str) -> bool:
        parts = split_text(text, VK_PART)
        return all([self._send(p) for p in parts])

    def _send(self, text: str) -> bool:
        try:
            ids = self.peer_ids()
            res = vk_call(self.token, "messages.send", peer_ids=",".join(map(str, ids)),
                          random_id=random.getrandbits(31), message=text)
        except (requests.RequestException, ValueError, VkError) as e:
            m = re.search(r"\[(\d+)\]", str(e))
            hint = VK_HINTS.get(int(m.group(1))) if m else None
            log.error("VK: не удалось отправить уведомление: %s%s", e, f" ({hint})" if hint else "")
            return False
        ok = 0
        for item in res if isinstance(res, list) else [{"peer_id": ids[0]}]:
            if "error" in item:
                code = item["error"].get("code") or item["error"].get("error_code")
                log.error("VK: не доставлено %s: %s%s", item.get("peer_id"), item["error"].get("description")
                          or item["error"].get("error_msg"), f" ({VK_HINTS[code]})" if code in VK_HINTS else "")
            else:
                ok += 1
        return ok > 0


def split_text(text: str, limit: int) -> list[str]:
    """Режет длинное сообщение по строкам (ссылки не разрываются, если короче limit)."""
    parts, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(line[:limit])
            line = line[limit:]
        if cur and len(cur) + 1 + len(line) > limit:
            parts.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        parts.append(cur)
    return parts or [""]


def vk_conversations(token: str) -> list[tuple[int, str]]:
    """Диалоги сообщества: (peer_id, кто это) — чтобы узнать номер беседы для настроек."""
    res = vk_call(token, "messages.getConversations", count=200, extended=1)
    names = {p["id"]: f'{p.get("first_name", "")} {p.get("last_name", "")}'.strip()
             for p in res.get("profiles", [])}
    out = []
    for it in res.get("items", []):
        conv = it["conversation"]
        peer = conv["peer"]
        if peer["type"] == "chat":
            title = "беседа «" + conv.get("chat_settings", {}).get("title", "") + "»"
        elif peer["type"] == "user":
            title = names.get(peer["id"], "пользователь")
        else:
            title = peer["type"]
        out.append((peer["id"], title))
    return out


CHANNELS = ("vk", "mattermost", "none")


def make_senders(chat_webhook: str = "", vk_token: str = "", vk_peers=(), channel: str = "vk",
                 mattermost_webhook: str = "", mattermost_channel: str = "", mattermost_username: str = "") -> list:
    """channel — куда слать: "vk", "mattermost" или "none". Google Chat — дополнительно, если задан."""
    senders = []
    channel = (channel or "vk").strip().lower()
    if channel == "vk" and vk_token and vk_peers:
        senders.append(VkSender(vk_token, list(vk_peers)))
    elif channel == "mattermost" and mattermost_webhook:
        senders.append(MattermostSender(mattermost_webhook, mattermost_channel, mattermost_username))
    if chat_webhook:
        senders.append(GoogleChatSender(chat_webhook))
    return senders


class Notifier:
    def __init__(self, senders: list, state: State, repeat_hours: float = 1, title: str = "PPTable",
                 enabled: bool = True):
        self.senders, self.state, self.repeat_hours, self.title = senders, state, repeat_hours, title
        self.enabled = enabled and bool(senders)

    def build(self, items: list[tuple[str, float | None, str]], now: float | None = None) -> str | None:
        """Решает, что из собранного отправить, и обновляет state. Возвращает текст или None."""
        now = now or time.time()
        problems, seen_errors = [], set()
        for key, every, text in items:
            is_error = key.startswith("err:")
            if is_error:
                seen_errors.add(key)
            last = self.state.alerts.get(key)
            if last is not None:
                period = (every or self.repeat_hours) if is_error else every
                if period is None or now - last < period * 3600:
                    continue  # уже сообщали
            self.state.alerts[key] = now
            problems.append(("🔴 " if is_error else "📦 " if key.startswith("sgp:") else "⚠️ ") + text)
        recovered = [k for k in self.state.active_errors if k not in seen_errors]
        self.state.active_errors = sorted(seen_errors)
        lines = list(problems)
        for k in recovered:
            self.state.alerts.pop(k, None)
            lines.append(f"✅ Снова работает: {ERROR_LABELS.get(k, k)}")
        if not lines:
            return None
        text = f"{self.title}\n\n" + "\n\n".join(lines)
        if len(text) > MAX_LEN:
            text = text[:MAX_LEN] + "\n… (подробности в logs/pptable.log)"
        return text

    def send(self, text: str) -> bool:
        """True, если сообщение дошло хотя бы по одному каналу."""
        if not self.enabled:
            log.info("[уведомление не отправлено — каналы не настроены или dry-run]\n%s", text)
            return False
        results = [s.send(text) for s in self.senders]
        return any(results)

    def flush(self, items) -> None:
        saved = (dict(self.state.alerts), list(self.state.active_errors))
        text = self.build(items)
        if text and not self.send(text):
            # не доставили — не считаем отправленным, попробуем в следующий запуск
            self.state.alerts, self.state.active_errors = saved
