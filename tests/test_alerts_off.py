"""Алерты не выключаются молча (06.12): отказ VK — отметка и одно сообщение админам; раз в день — напоминание
владельцу с выключенными алертами. 02–06.12 алерты PREMIUM у Макса были выключены 4 дня после одного отказа VK."""
import asyncio
from datetime import datetime, timezone

from services.owner_bot import main as owner_main
from shared import alerts
from shared.vk import VKError


class FakeDB:
    def __init__(self, subs, daily=None):
        self.subs = subs   # vk_id -> {"role", "alerts", "refused_at"}
        self.daily = daily or {}

    async def fetch(self, sql, *a):
        if "WHERE alerts" in sql:
            return [{"vk_id": k} for k, v in self.subs.items() if v["alerts"]]
        assert "role='owner'" in sql
        return [{"vk_id": k, **v} for k, v in sorted(self.subs.items())
                if v["role"] == "owner" and (not v["alerts"] or v["refused_at"])]

    async def fetchval(self, sql, *a):
        if "SET refused_at=now()" in sql:
            s = self.subs[a[0]]
            if s["refused_at"]:
                return None
            s["refused_at"] = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
            return a[0]
        if "owner.daily" in sql:
            return self.daily.get("alerts_off")
        raise AssertionError(sql)

    async def execute(self, sql, *a):
        if "SET refused_at=NULL" in sql:
            self.subs[a[0]]["refused_at"] = None
        elif "owner.daily" in sql:
            self.daily["alerts_off"] = a[0]
        elif "alerts=false" in sql:
            raise AssertionError("алерты выключать нельзя")


class FakeVK:
    refuse: set = set()
    sent: list = []

    def __init__(self, *a):
        self.on_sent = None

    async def send(self, uid, text, kb=None, attach=None):
        if uid in self.refuse:
            raise VKError("messages.send: нет разрешения (код 901)", 901)
        self.sent.append((uid, text))
        return 1

    async def close(self):
        pass


def _setup(monkeypatch, refuse=()):
    FakeVK.refuse, FakeVK.sent = set(refuse), []
    admins = []

    async def notify(text):
        admins.append(text)
    monkeypatch.setattr(alerts, "VK", FakeVK)
    monkeypatch.setattr(alerts, "env", lambda k: "1")
    monkeypatch.setattr(alerts, "notify_admins", notify)
    return admins


def test_refusal_keeps_alerts_on_and_tells_admins_once(monkeypatch):
    admins = _setup(monkeypatch, refuse={7})
    db = FakeDB({7: {"role": "owner", "alerts": True, "refused_at": None},
                 8: {"role": "admin", "alerts": True, "refused_at": None}})
    asyncio.run(alerts.send_alert(db, "вопрос"))
    asyncio.run(alerts.send_alert(db, "ещё вопрос"))
    assert db.subs[7]["alerts"] is True and db.subs[7]["refused_at"]
    assert len(admins) == 1 and "VK 7" in admins[0]
    assert [u for u, _ in FakeVK.sent] == [8, 8]   # остальным уходит как обычно


def test_delivered_again_clears_refusal(monkeypatch):
    admins = _setup(monkeypatch)
    db = FakeDB({7: {"role": "owner", "alerts": True, "refused_at": datetime(2026, 12, 2, tzinfo=timezone.utc)}})
    asyncio.run(alerts.send_alert(db, "вопрос"))
    assert db.subs[7]["refused_at"] is None and not admins


MORNING = datetime(2026, 12, 6, 7, 30, tzinfo=timezone.utc)   # 10:30 МСК


def test_daily_reminder_owner_off(monkeypatch):
    admins = _setup(monkeypatch)
    db = FakeDB({7: {"role": "owner", "alerts": False, "refused_at": None},
                 8: {"role": "admin", "alerts": False, "refused_at": None}})
    vk = FakeVK()
    asyncio.run(owner_main.alerts_watch(db, vk, MORNING))
    asyncio.run(owner_main.alerts_watch(db, vk, MORNING.replace(hour=11)))   # второй раз за день — тишина
    assert FakeVK.sent == [(7, owner_main.ALERTS_OFF)]   # админа с выключенными алертами не трогаем
    assert len(admins) == 1 and "VK 7" in admins[0]


def test_daily_reminder_not_at_night_and_quiet_when_all_on(monkeypatch):
    admins = _setup(monkeypatch)
    db = FakeDB({7: {"role": "owner", "alerts": False, "refused_at": None}})
    asyncio.run(owner_main.alerts_watch(db, FakeVK(), MORNING.replace(hour=2)))   # 05:00 МСК
    assert not FakeVK.sent and not admins and not db.daily
    db = FakeDB({7: {"role": "owner", "alerts": True, "refused_at": None}})
    asyncio.run(owner_main.alerts_watch(db, FakeVK(), MORNING))
    assert not FakeVK.sent and not admins
