"""Telegram: approve / reject trades from your phone, plus alerts.

    firm event bus ──> TelegramBot._on_event (never blocks trading: only queues)
                            └─> sender thread: sendMessage / editMessageText (Approve / Reject buttons)
    Telegram ──getUpdates (long polling, no public URL needed)──> poller thread
                            └─> button press -> Firm.decide(..., by="telegram:<user id>")  (same path as the dashboard:
                                hard risk rules are re-checked, everything is audited, expired = REJECT)

Security: only the configured chat, and only the allowed user ids (default: the chat id, i.e. your private chat with
the bot), are obeyed. Anything else is ignored and written to the activity feed + audit log.

Commands: /status  /pending  /pause  /kill KILL <reason>  /help"""
from __future__ import annotations

import html
import logging
import queue
import threading
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from firm.agents.firm import Firm

from zoneinfo import ZoneInfo

log = logging.getLogger("firm.telegram")
IST = ZoneInfo("Asia/Kolkata")
API = "https://api.telegram.org"
FINAL = {"APPROVED": "✅ APPROVED", "REJECTED": "❌ REJECTED", "EXPIRED": "⌛ EXPIRED (= rejected)"}


def _e(x: Any) -> str:
    return html.escape(str(x), quote=False)


def _inr(x: float | None) -> str:
    """Indian digit grouping: ₹12,34,567.89"""
    if x is None:
        return "—"
    sign, x = ("-" if x < 0 else ""), abs(float(x))
    whole, frac = f"{x:.2f}".split(".")
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return f"{sign}₹{','.join([g for g in [head, *groups] if g] + [tail])}.{frac}"


def _ist(ts: Any) -> str:
    dt = ts if isinstance(ts, datetime) else datetime.fromisoformat(str(ts))
    return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).astimezone(IST).strftime("%H:%M:%S")


class TelegramBot:
    def __init__(self, firm: Firm, token: str, chat_id: str | int, allowed_user_ids: list[int] | None = None,
                 http: httpx.Client | None = None, api_base: str = API, poll_timeout: int = 25,
                 notify_fills: bool = False):
        if not token or not chat_id:
            raise ValueError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are required")
        self.firm, self.chat_id = firm, int(chat_id)
        self.allowed = set(allowed_user_ids or [self.chat_id])
        self.base = f"{api_base}/bot{token}"
        self.http = http or httpx.Client(timeout=poll_timeout + 10)
        self.poll_timeout, self.notify_fills = poll_timeout, notify_fills
        self.jobs: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=1000)
        self.messages: dict[int, int] = {}                   # approval id -> telegram message id
        self.offset = 0
        self.stop_ev = threading.Event()
        self.threads: list[threading.Thread] = []
        self.last_error: str | None = None
        self.sent = 0
        self.recent: dict[str, float] = {}                   # de-duplicate repeated error alerts

    # ================================================================================== lifecycle
    def start(self) -> None:
        self.firm.bus.listeners.append(self._on_event)
        for name, fn in (("telegram-send", self._send_loop), ("telegram-poll", self._poll_loop)):
            t = threading.Thread(target=fn, name=name, daemon=True)
            t.start()
            self.threads.append(t)
        self.jobs.put(("text", "🤖 <b>AI Firm is online</b> (paper mode). You will get approval requests here.\n/help for commands."))

    def stop(self) -> None:
        self.stop_ev.set()
        if self._on_event in self.firm.bus.listeners:
            self.firm.bus.listeners.remove(self._on_event)

    def info(self) -> dict[str, Any]:
        return {"enabled": True, "chat_id": f"…{str(self.chat_id)[-4:]}", "running": any(t.is_alive() for t in self.threads),
                "sent": self.sent, "tracked_approvals": len(self.messages), "last_error": self.last_error}

    # ================================================================================== Telegram HTTP
    def call(self, method: str, **params: Any) -> Any:
        r = self.http.post(f"{self.base}/{method}", json=params)
        j = r.json()
        if not j.get("ok"):
            raise RuntimeError(f"telegram {method}: {j.get('description', r.status_code)}")
        return j["result"]

    def _safe(self, method: str, **params: Any) -> Any:
        try:
            out = self.call(method, **params)
            self.last_error = None
            return out
        except Exception as e:                                     # noqa: BLE001 - Telegram down must not hurt trading
            self.last_error = f"{method}: {e}"
            if "message is not modified" not in str(e):
                log.warning("telegram %s failed: %s", method, e)
            return None

    # ================================================================================== outgoing
    def _on_event(self, ev: dict[str, Any]) -> None:
        """Bus listener: runs on the trading thread, so it only queues work."""
        kind, d = ev.get("kind"), ev.get("data") or {}
        try:
            if kind == "approval" and d.get("approval_id"):
                self.jobs.put_nowait(("approval", int(d["approval_id"])))
            elif kind == "killswitch":
                self.jobs.put_nowait(("text", f"🛑 <b>{_e(d.get('message', 'kill switch'))}</b>"))
                self.jobs.put_nowait(("refresh_all", None))
            elif kind == "fill" and self.notify_fills:
                self.jobs.put_nowait(("text", f"💹 {_e(d.get('message', ''))}"))
            elif d.get("level") == "error":
                msg = str(d.get("message", ""))
                now = time.monotonic()
                if now - self.recent.get(msg, -1e9) > 300:
                    self.recent[msg] = now
                    self.jobs.put_nowait(("text", f"⚠️ <b>{_e(ev.get('agent_id', ''))}</b>: {_e(msg[:500])}"))
        except queue.Full:
            log.warning("telegram queue full; dropping %s", kind)

    def _send_loop(self) -> None:
        while not self.stop_ev.is_set():
            try:
                job = self.jobs.get(timeout=0.5)
            except queue.Empty:
                continue
            self.handle_job(*job)

    def flush(self) -> None:
        """Process queued jobs now (tests and shutdown)."""
        while True:
            try:
                job = self.jobs.get_nowait()
            except queue.Empty:
                return
            self.handle_job(*job)

    def handle_job(self, kind: str, arg: Any) -> None:
        try:
            if kind == "text":
                self.send_text(arg)
            elif kind == "approval":
                self.sync_approval(arg)
            elif kind == "refresh_all":
                for aid in list(self.messages):
                    self.sync_approval(aid)
        except Exception:                                          # noqa: BLE001
            log.exception("telegram job %s failed", kind)

    def send_text(self, text: str, **kw: Any) -> Any:
        out = self._safe("sendMessage", chat_id=self.chat_id, text=text, parse_mode="HTML",
                         disable_web_page_preview=True, **kw)
        self.sent += out is not None
        return out

    def render(self, ap: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        p = ap.get("proposal") or {}
        side = p.get("side", "?")
        icon = "🟢" if side == "BUY" else "🔴"
        px = p.get("entry") or ap.get("ltp")
        lines = [f"{icon} <b>{_e(side)} {_e(p.get('qty'))} {_e(p.get('symbol'))}</b>  ({_e(p.get('segment', ''))})",
                 f"Agent <b>{_e(p.get('agent_id'))}</b> · confidence {float(p.get('confidence') or 0):.2f}",
                 f"Price {_inr(px)} · stop {_inr(p.get('stop_loss'))} · target {_inr(p.get('target'))}"]
        if px and p.get("qty"):
            lines.append(f"Value {_inr(float(px) * int(p['qty']))}")
        if p.get("rationale"):
            lines.append(f"<i>{_e(str(p['rationale'])[:300])}</i>")
        lines.append("Why you are asked: " + _e("; ".join(ap.get("reasons") or [])[:400]))
        lines.append(f"Approval #{ap['id']} · proposal #{ap['proposal_id']}")
        if ap["status"] == "PENDING":
            lines.append(f"⏳ Expires at {_ist(ap['expires_at'])} IST. No answer = REJECT.")
            kb = {"inline_keyboard": [[{"text": "✅ Approve", "callback_data": f"ap:{ap['id']}:y"},
                                       {"text": "❌ Reject", "callback_data": f"ap:{ap['id']}:n"}]]}
            return "\n".join(lines), kb
        by = f" by {_e(ap.get('decided_by'))}" if ap.get("decided_by") else ""
        lines.append(f"<b>{FINAL.get(ap['status'], ap['status'])}</b>{by}" + (f" — {_e(ap['note'])}" if ap.get("note") else ""))
        return "\n".join(lines), None

    def sync_approval(self, aid: int) -> None:
        """Send the approval card once, then edit it in place when it is decided / expires."""
        ap = self.firm.approval(aid)
        text, kb = self.render(ap)
        mid = self.messages.get(aid)
        if mid is None:
            if ap["status"] != "PENDING":                           # decided before we ever sent it: nothing to do
                return
            out = self.send_text(text, reply_markup=kb)
            if out:
                self.messages[aid] = out["message_id"]
            return
        self._safe("editMessageText", chat_id=self.chat_id, message_id=mid, text=text, parse_mode="HTML",
                   reply_markup=kb or {"inline_keyboard": []})
        if ap["status"] != "PENDING":
            self.messages.pop(aid, None)

    # ================================================================================== incoming
    def _poll_loop(self) -> None:
        backoff = 1.0
        while not self.stop_ev.is_set():
            try:
                self.poll_once()
                backoff = 1.0
            except Exception as e:                                 # noqa: BLE001
                self.last_error = f"getUpdates: {e}"
                log.warning("telegram poll failed: %s", e)
                self.stop_ev.wait(backoff)
                backoff = min(backoff * 2, 60)

    def poll_once(self, timeout: int | None = None) -> int:
        updates = self.call("getUpdates", offset=self.offset, timeout=self.poll_timeout if timeout is None else timeout,
                            allowed_updates=["message", "callback_query"])
        for u in updates:
            self.offset = max(self.offset, int(u["update_id"]) + 1)
            try:
                self.handle_update(u)
            except Exception:                                      # noqa: BLE001
                log.exception("telegram update failed")
        return len(updates)

    def _authorised(self, chat_id: Any, user_id: Any, what: str) -> bool:
        if chat_id is not None and int(chat_id) == self.chat_id and int(user_id) in self.allowed:
            return True
        self.firm.note("TELEGRAM", "security", f"ignored {what} from unknown Telegram user {user_id} (chat {chat_id})",
                       level="warn")
        return False

    def handle_update(self, u: dict[str, Any]) -> None:
        if cq := u.get("callback_query"):
            self.handle_callback(cq)
        elif msg := u.get("message"):
            self.handle_message(msg)

    def handle_callback(self, cq: dict[str, Any]) -> None:
        uid = cq["from"]["id"]
        chat = (cq.get("message") or {}).get("chat", {}).get("id")
        if not self._authorised(chat, uid, "button press"):
            self._safe("answerCallbackQuery", callback_query_id=cq["id"], text="Not allowed")
            return
        parts = str(cq.get("data", "")).split(":")
        if len(parts) != 3 or parts[0] != "ap" or not parts[1].isdigit() or parts[2] not in ("y", "n"):
            self._safe("answerCallbackQuery", callback_query_id=cq["id"], text="Unknown button")
            return
        aid, approve = int(parts[1]), parts[2] == "y"
        if mid := (cq.get("message") or {}).get("message_id"):
            self.messages.setdefault(aid, mid)
        try:
            ap = self.firm.decide(aid, approve, by=f"telegram:{uid}", note="via Telegram")
            answer = {"APPROVED": "Approved ✅ order sent", "REJECTED": "Rejected ❌"}.get(ap["status"], ap["status"])
            if approve and ap["status"] == "REJECTED":
                answer = "Blocked by the risk re-check ❌"
        except (ValueError, KeyError) as e:
            answer = str(e).strip("'\"")[:180]
        self._safe("answerCallbackQuery", callback_query_id=cq["id"], text=answer)
        self.sync_approval(aid)

    def handle_message(self, msg: dict[str, Any]) -> None:
        text = (msg.get("text") or "").strip()
        if not text.startswith("/"):
            return
        if not self._authorised(msg.get("chat", {}).get("id"), (msg.get("from") or {}).get("id"), f"command {text[:30]!r}"):
            return
        cmd, *args = text.split()
        cmd = cmd.split("@")[0].lower()
        if cmd in ("/start", "/help"):
            self.send_text("<b>AI Firm bot</b>\n/status – P&amp;L, positions, agents\n/pending – approvals waiting\n"
                           "/pause – stop the agents (positions stay open)\n/kill KILL &lt;reason&gt; – KILL SWITCH: cancel all "
                           "orders, square off everything, stop all agents")
        elif cmd == "/status":
            self.send_text(self.status_text())
        elif cmd == "/pending":
            from sqlalchemy import select

            from firm.db.models import ApprovalRow
            with self.firm.sf() as s:
                ids = list(s.scalars(select(ApprovalRow.id).where(ApprovalRow.status == "PENDING").order_by(ApprovalRow.id)))
            if not ids:
                self.send_text("No approvals waiting.")
            for aid in ids:
                self.messages.pop(aid, None)                        # re-send the card at the bottom of the chat
                self.sync_approval(aid)
        elif cmd == "/pause":
            self.firm.stop(by=f"telegram:{msg['from']['id']}", reason="paused from Telegram")
            self.send_text("⏸ Agents paused. Open positions keep their stop-loss / target orders.")
        elif cmd == "/kill":
            if not args or args[0] != "KILL":
                self.send_text("To confirm, send: <code>/kill KILL your reason</code>")
                return
            r = self.firm.kill(by=f"telegram:{msg['from']['id']}", reason=" ".join(args[1:]) or "kill switch from Telegram")
            self.send_text(f"🛑 <b>Kill switch done</b>: {r['cancelled_orders']} orders cancelled, {r['squared_off']} "
                           f"positions squared off, agents stopped." + (f"\nNOT FLAT: {_e(r['positions_left'])}" if r["positions_left"] else ""))
        else:
            self.send_text("Unknown command. /help")

    def status_text(self) -> str:
        st = self.firm.status()
        f = st["funds"]
        pos = [p for p in self.firm.broker.positions() if p.qty]
        lines = [f"<b>{'🛑 HALTED' if st['halted'] else '▶️ RUNNING' if st['running'] else '⏸ STOPPED'}</b> · {st['mode'].upper()}",
                 f"Equity {_inr(f.get('equity'))} · day P&amp;L {_inr(st['day_pnl'])} · total {_inr(st['total_pnl'])}",
                 f"Open positions: {len(pos)}"]
        lines += [f"  {_e(p.symbol)} {p.qty:+d} @ {_inr(p.avg_price)} (unreal. {_inr(p.unrealized)})" for p in pos[:15]]
        rec = st.get("reconcile") or {}
        if rec:
            lines.append(f"Reconcile: {'ok' if rec.get('ok') else 'MISMATCH'} at {_ist(rec['ts'])} IST" if rec.get("ts") else "")
        return "\n".join(lines)
