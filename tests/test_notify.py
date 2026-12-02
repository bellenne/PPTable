import logging

import pytest

from pptable import notify
from pptable.notify import AlertCollector, Notifier, VkSender, alert, make_senders, vk_conversations
from pptable.state import State


class FakeSender:
    name = "fake"

    def __init__(self, results=None):
        self.sent, self.results = [], list(results or [])

    def send(self, text):
        self.sent.append(text)
        return self.results.pop(0) if self.results else True


def collect(fn):
    lg = logging.getLogger("test.notify")
    c = AlertCollector()
    lg.addHandler(c)
    try:
        fn(lg)
    finally:
        lg.removeHandler(c)
    return c.items


def test_only_tagged_records_are_collected():
    items = collect(lambda lg: (lg.warning("обычное"), lg.error("WB упал", extra=alert("err:wb"))))
    assert [(k, t) for k, _, t in items] == [("err:wb", "WB упал")]


def test_exception_text_included():
    def f(lg):
        try:
            raise RuntimeError("404 page not found")
        except RuntimeError:
            lg.exception("Ozon: не удалось получить заказы", extra=alert("err:ozon"))
    (_, _, text), = collect(f)
    assert "RuntimeError: 404 page not found" in text


def test_error_throttled_then_recovery(tmp_path):
    n = Notifier([FakeSender()], State(tmp_path / "s.json"), repeat_hours=1)
    err = [("err:ozon", None, "Ozon упал")]
    t0 = 1_000_000.0
    assert "🔴 Ozon упал" in n.build(err, now=t0)
    assert n.build(err, now=t0 + 600) is None            # через 10 минут — молчим
    assert "Ozon упал" in n.build(err, now=t0 + 3700)    # через час — напоминаем
    msg = n.build([], now=t0 + 4000)                     # ошибки больше нет
    assert "✅ Снова работает: получение заказов Ozon" in msg
    assert n.build([], now=t0 + 5000) is None            # и только один раз


def test_one_off_events_sent_once(tmp_path):
    n = Notifier([FakeSender()], State(tmp_path / "s.json"))
    ev = [("mk:123-1", None, "макет не найден")]
    assert "⚠️ макет не найден" in n.build(ev, now=1.0)
    assert n.build(ev, now=1.0 + 86400 * 3) is None
    w = [("warn:formulas:Заказы", 24, "мало формул")]   # периодическое — раз в сутки
    assert n.build(w, now=10.0)
    assert n.build(w, now=10.0 + 3600) is None
    assert n.build(w, now=10.0 + 25 * 3600)


def test_failed_send_is_retried_next_run(tmp_path):
    st = State(tmp_path / "s.json")
    s = FakeSender(results=[False, True])
    n = Notifier([s], st)
    items = [("err:wb", None, "WB упал")]
    n.flush(items)
    assert st.alerts == {} and st.active_errors == []   # не доставлено — не считаем отправленным
    n.flush(items)
    assert len(s.sent) == 2 and "err:wb" in st.alerts


def test_delivered_if_any_channel_works(tmp_path):
    st = State(tmp_path / "s.json")
    bad, good = FakeSender([False]), FakeSender([True])
    Notifier([bad, good], st).flush([("err:wb", None, "x")])
    assert "err:wb" in st.alerts and bad.sent == good.sent


def test_disabled_notifier_does_not_send(tmp_path):
    st = State(tmp_path / "s.json")
    Notifier([], st).flush([("err:wb", None, "x")])
    s = FakeSender()
    Notifier([s], st, enabled=False).flush([("err:wb", None, "x")])
    assert st.alerts == {} and s.sent == []


def test_long_message_truncated(tmp_path):
    n = Notifier([FakeSender()], State(tmp_path / "s.json"))
    text = n.build([(f"skip:{i}", None, "x" * 200) for i in range(100)], now=1.0)
    assert len(text) <= notify.MAX_LEN + 100 and "logs/pptable.log" in text


def test_vk_long_message_split_by_lines():
    lines = [f"https://x/{i}?" + "a" * 900 for i in range(10)]
    parts = notify.split_text("\n".join(lines), notify.VK_PART)
    assert all(len(p) <= notify.VK_PART for p in parts) and len(parts) == 3
    assert "\n".join(parts).split("\n") == lines           # ссылки не разорваны


# ---------- VK ----------
class Resp:
    def __init__(self, data, code=200):
        self.data, self.status_code, self.text = data, code, ""

    def json(self):
        return self.data


@pytest.fixture
def vk_api(monkeypatch):
    calls = []
    handlers = {}

    def post(url, data=None, json=None, timeout=None):
        method = url.rsplit("/", 1)[-1]
        calls.append((method, data))
        return Resp(handlers[method](data))

    monkeypatch.setattr(notify.requests, "post", post)
    return calls, handlers


def test_vk_resolves_profile_link_and_sends(vk_api):
    calls, h = vk_api
    h["utils.resolveScreenName"] = lambda d: {"response": {"type": "user", "object_id": 777}}
    h["messages.send"] = lambda d: {"response": [{"peer_id": int(p), "message_id": 1}
                                                 for p in d["peer_ids"].split(",")]}
    s = VkSender("TOKEN", ["https://vk.ru/example_user", 2000000001])
    assert s.send("привет")
    assert calls[0] == ("utils.resolveScreenName",
                        {"screen_name": "example_user", "access_token": "TOKEN", "v": notify.VK_VERSION})
    method, data = calls[1]
    assert method == "messages.send" and data["peer_ids"] == "777,2000000001" and data["message"] == "привет"
    assert isinstance(data["random_id"], int)
    s.send("ещё")  # имя не резолвим повторно
    assert [c[0] for c in calls].count("utils.resolveScreenName") == 1


def test_vk_permission_error_reported(vk_api, caplog):
    calls, h = vk_api
    h["messages.send"] = lambda d: {"error": {"error_code": 901, "error_msg": "Can't send messages"}}
    with caplog.at_level(logging.ERROR):
        assert not VkSender("T", [123]).send("x")
    assert "напишет сообществу" in caplog.text


def test_vk_partial_delivery_counts(vk_api):
    _, h = vk_api
    h["messages.send"] = lambda d: {"response": [
        {"peer_id": 1, "message_id": 5},
        {"peer_id": 2, "error": {"code": 901, "description": "no permission"}}]}
    assert VkSender("T", [1, 2]).send("x")


def test_vk_conversations_listing(vk_api):
    _, h = vk_api
    h["messages.getConversations"] = lambda d: {"response": {
        "items": [{"conversation": {"peer": {"id": 2000000001, "type": "chat"},
                                    "chat_settings": {"title": "Производство"}}},
                  {"conversation": {"peer": {"id": 777, "type": "user"}}}],
        "profiles": [{"id": 777, "first_name": "Иван", "last_name": "Петров"}]}}
    assert vk_conversations("T") == [(2000000001, "беседа «Производство»"), (777, "Иван Петров")]


def test_make_senders():
    assert make_senders() == []
    assert [s.name for s in make_senders("https://hook", "T", ["x"])] == ["VK", "Google Chat"]
    assert [s.name for s in make_senders(vk_token="T")] == []   # без получателей VK не включаем


def test_channel_switch_picks_one_sender():
    from pptable.notify import MattermostSender
    kw = dict(vk_token="T", vk_peers=[1], mattermost_webhook="https://mm.example/hooks/abc")
    assert [s.name for s in make_senders(channel="vk", **kw)] == ["VK"]
    assert [s.name for s in make_senders(channel="mattermost", **kw)] == ["Mattermost"]
    assert make_senders(channel="none", **kw) == []
    assert make_senders(channel="mattermost", vk_token="T", vk_peers=[1]) == []   # вебхук не задан
    assert isinstance(make_senders(channel="Mattermost", **kw)[0], MattermostSender)


def test_mattermost_posts_text_to_webhook(monkeypatch, caplog):
    from pptable.notify import MattermostSender
    sent = []

    class R:
        def __init__(self, code, text="ok"):
            self.status_code, self.text = code, text

    codes = [200, 404]
    monkeypatch.setattr(notify.requests, "post",
                        lambda url, json, timeout: (sent.append((url, json)), R(codes.pop(0)))[1])
    s = MattermostSender(" https://mm.example/hooks/abc ", channel="pptable", username="PPTable")
    assert s.send("привет")
    assert sent == [("https://mm.example/hooks/abc", {"text": "привет", "channel": "pptable", "username": "PPTable"})]
    with caplog.at_level(logging.ERROR):
        assert not s.send("x")
    assert "вебхук не найден" in caplog.text


def test_mattermost_url_check():
    from pptable.setup_wizard import check_mattermost_url
    assert check_mattermost_url("https://chat.example.ru/hooks/xq9wz4abc123")[0]
    assert check_mattermost_url("https://chat.example.ru/mm/hooks/xq9wz4abc123/")[0]
    assert not check_mattermost_url("https://chat.example.ru/channels/town-square")[0]
