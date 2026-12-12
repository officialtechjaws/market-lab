"""Telegram approve / reject against a fake Telegram API (httpx.MockTransport). No network."""
from __future__ import annotations

import json

import httpx
import pytest
from sqlalchemy import select
from test_firm import make_firm, sf  # noqa: F401 - fixture

from firm import audit
from firm.db.models import ApprovalRow, AuditLog, OrderRow
from firm.notify.telegram import TelegramBot

CHAT = 4242


class FakeTelegram:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.updates: list[dict] = []
        self.next_id = 100
        self.fail: str | None = None

    def handler(self, req: httpx.Request) -> httpx.Response:
        method = req.url.path.rsplit("/", 1)[-1]
        body = json.loads(req.content or b"{}")
        self.calls.append((method, body))
        if self.fail == method:
            return httpx.Response(200, json={"ok": False, "description": "Bad Request: boom"})
        if method == "getUpdates":
            out, self.updates = self.updates, []
            return httpx.Response(200, json={"ok": True, "result": out})
        if method == "sendMessage":
            self.next_id += 1
            return httpx.Response(200, json={"ok": True, "result": {"message_id": self.next_id}})
        return httpx.Response(200, json={"ok": True, "result": True})

    def of(self, method: str) -> list[dict]:
        return [b for m, b in self.calls if m == method]


@pytest.fixture
def tg(sf):  # noqa: F811
    f, aid = make_firm(sf, approve_all=True)
    fake = FakeTelegram()
    bot = TelegramBot(f, "123:ABC", CHAT, http=httpx.Client(transport=httpx.MockTransport(fake.handler)))
    f.bus.listeners.append(bot._on_event)
    return f, bot, fake


def press(fake: FakeTelegram, data: str, user: int = CHAT, chat: int = CHAT, mid: int = 101) -> None:
    fake.updates.append({"update_id": len(fake.calls) + 1, "callback_query": {
        "id": "cb1", "from": {"id": user}, "data": data, "message": {"message_id": mid, "chat": {"id": chat}}}})


def command(fake: FakeTelegram, text: str, user: int = CHAT) -> None:
    fake.updates.append({"update_id": len(fake.calls) + 1, "message": {"text": text, "chat": {"id": CHAT}, "from": {"id": user}}})


def pending(sf):  # noqa: F811
    with sf() as s:
        return list(s.scalars(select(ApprovalRow).where(ApprovalRow.status == "PENDING")))


def test_approval_card_and_approve_button(tg, sf):  # noqa: F811
    f, bot, fake = tg
    f.step()                                                  # approve_all -> NEEDS_HUMAN -> card on Telegram
    bot.flush()
    cards = fake.of("sendMessage")
    assert len(cards) == 1
    card = cards[0]
    assert card["chat_id"] == CHAT and "BUY" in card["text"] and "SBIN" in card["text"]
    ap = pending(sf)[0]
    assert card["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == f"ap:{ap.id}:y"
    assert bot.messages[ap.id] == 101

    press(fake, f"ap:{ap.id}:y")
    assert bot.poll_once() == 1
    bot.flush()
    with sf() as s:
        row = s.get(ApprovalRow, ap.id)
        assert row.status == "APPROVED" and row.decided_by == f"telegram:{CHAT}"
        assert s.scalar(select(OrderRow).where(OrderRow.purpose == "entry")).status == "FILLED"
        assert s.scalar(select(AuditLog).where(AuditLog.actor == f"telegram:{CHAT}")) is not None
        assert audit.verify(s)["ok"]
    assert "Approved" in fake.of("answerCallbackQuery")[0]["text"]
    edit = fake.of("editMessageText")[-1]
    assert "APPROVED" in edit["text"] and edit["reply_markup"] == {"inline_keyboard": []}
    assert ap.id not in bot.messages

    press(fake, f"ap:{ap.id}:n")                              # a second press on an old card
    bot.poll_once()
    assert "already APPROVED" in fake.of("answerCallbackQuery")[-1]["text"]


def test_reject_and_stranger_is_ignored(tg, sf):  # noqa: F811
    f, bot, fake = tg
    f.step()
    bot.flush()
    ap = pending(sf)[0]
    press(fake, f"ap:{ap.id}:y", user=666)                    # someone else
    press(fake, f"ap:{ap.id}:y", chat=777)                    # right user, wrong chat
    bot.poll_once()
    assert pending(sf)[0].id == ap.id                         # nothing happened
    assert all(a["text"] == "Not allowed" for a in fake.of("answerCallbackQuery"))
    with sf() as s:
        assert s.scalar(select(AuditLog).where(AuditLog.action == "security")) is not None
    press(fake, "garbage")
    press(fake, f"ap:{ap.id}:n")
    bot.poll_once()
    bot.flush()
    with sf() as s:
        assert s.get(ApprovalRow, ap.id).status == "REJECTED"
    assert "REJECTED" in fake.of("editMessageText")[-1]["text"]


def test_dashboard_decision_and_expiry_update_the_card(tg, sf):  # noqa: F811
    f, bot, fake = tg
    f.step()
    bot.flush()
    ap = pending(sf)[0]
    f.decide(ap.id, False, by="dashboard")                    # decided elsewhere -> card edited, buttons removed
    bot.flush()
    assert "REJECTED" in fake.of("editMessageText")[-1]["text"]
    assert not bot.messages


def test_commands(tg, sf):  # noqa: F811
    f, bot, fake = tg
    f.step()
    bot.flush()
    for c in ("/help", "/status", "/pending", "/nope", "hello", "/kill"):
        command(fake, c)
    command(fake, "/status", user=999)                        # ignored
    bot.poll_once()
    texts = [m["text"] for m in fake.of("sendMessage")]
    assert any("/kill KILL" in t for t in texts)
    assert any("Equity" in t for t in texts)
    assert any("Unknown command" in t for t in texts)
    assert sum("Approval #" in t for t in texts) == 2           # original card + re-sent by /pending
    assert f.running
    command(fake, "/kill KILL drill")
    bot.poll_once()
    bot.flush()
    assert f.halted and not f.running and pending(sf) == []
    assert any("Kill switch done" in m["text"] for m in fake.of("sendMessage"))
    assert any("KILL SWITCH" in m["text"] for m in fake.of("sendMessage"))
    f.reset_kill()
    command(fake, "/pause")
    bot.poll_once()
    assert "paused" in fake.of("sendMessage")[-1]["text"]


def test_errors_are_alerted_once_and_failures_never_raise(tg):
    f, bot, fake = tg
    f.note("ST001", "error", "strategy crashed", level="error")
    f.note("ST001", "error", "strategy crashed", level="error")
    bot.flush()
    assert sum("strategy crashed" in m["text"] for m in fake.of("sendMessage")) == 1
    fake.fail = "sendMessage"
    assert bot.send_text("x") is None and "boom" in bot.last_error
    assert bot.info()["enabled"] and bot.info()["chat_id"].endswith("4242")


def test_config_required():
    with pytest.raises(ValueError):
        TelegramBot(object(), "", "")                          # type: ignore[arg-type]


def test_inr_and_ist():
    from firm.notify.telegram import _inr, _ist
    assert _inr(1234567.891) == "₹12,34,567.89" and _inr(-999.5) == "-₹999.50" and _inr(None) == "—"
    assert _inr(100000) == "₹1,00,000.00" and _inr(12) == "₹12.00"
    assert _ist("2026-12-14T04:00:00") == "09:30:00"
