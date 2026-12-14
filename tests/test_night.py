from datetime import datetime, timedelta, timezone

from services.dialog.night import in_workday, is_night, last_night, wait_action

MSK = timezone(timedelta(hours=3))


def at(h, m=0, day=29):
    return datetime(2026, 9, day, h, m, tzinfo=MSK)


def test_is_night():
    """Ночь бота 0–7 (06.12, Макс п.16 «до отбоя», Леонид «с 00 до 7»; было 23–6); рассылки и сводки — 8–20."""
    assert is_night(at(0)) and is_night(at(3)) and is_night(at(6, 59))
    assert not is_night(at(7)) and not is_night(at(7, 1)) and not is_night(at(20)) and not is_night(at(23, 59))
    assert not in_workday(at(7))
    assert in_workday(at(8)) and in_workday(at(19, 59)) and not in_workday(at(20)) and not in_workday(at(23))


def test_last_night_window():
    start, end = last_night(at(8, 1))          # сводка — за 0–8 (ночь с 06.12 — 0–7)
    assert start == at(0) and end == at(8)
    start, end = last_night(at(7))             # сводки ещё не было — берём предыдущую
    assert end == at(8, day=28)


def test_night_handoff_defers_at_once():
    since = at(0, 30)
    assert wait_action("handoff", since, at(0, 31)) == "defer"                     # без пингов: Макс спит
    assert wait_action("handoff", since, at(0, 50), deferred=at(0, 31)) is None
    assert wait_action("handoff", at(23, 30), at(23, 31)) is None                  # до полуночи Макс на связи


def test_day_case_at_nightfall():
    since = at(23, 40, day=28)                               # висит с вечера, напоминание уже было
    assert wait_action("handoff", since, at(0, 0), at(23, 55, day=28)) == "defer"


def test_day_wait_one_reminder():
    """Днём — не больше двух алертов на чат: передача + одно напоминание через 15 мин."""
    since = at(12)
    assert wait_action("handoff", since, at(12, 14)) is None
    assert wait_action("handoff", since, at(12, 15)) == "ping"
    assert wait_action("handoff", since, at(12, 40), at(12, 15)) is None
    assert wait_action("handoff", since, at(13), at(12, 15)) == "nudge"           # клиенту «нужно время»
    assert wait_action("handoff", since, at(15), at(12, 15), at(13)) is None      # больше ничего
    assert wait_action("handoff", at(16), at(16, 15), at(12, 15), at(13)) == "ping"   # новое ожидание — заново


def test_owner_awake_at_night_is_day():
    """16.10: в 07:47 Макс уже работал — ночной режим (dark) решает Dialog.dark, а не часы."""
    since = at(5, 30)
    assert wait_action("handoff", since, at(5, 31)) == "defer"                    # по часам — ночь
    assert wait_action("handoff", since, at(5, 31), dark=False) is None           # Макс на связи — ждём его
    assert wait_action("handoff", since, at(5, 45), dark=False) == "ping"
    assert wait_action("handoff", at(12), at(12, 1), dark=True) == "defer"


def test_night_owner_waits_hour():
    since = at(0, 10)                                        # Макс сам ведёт чат ночью
    assert wait_action("owner", since, at(0, 40)) is None
    assert wait_action("owner", since, at(1, 10)) == "defer"
    assert wait_action("owner", since, at(2), deferred=at(1, 10)) is None


def test_night_payment_waits_owner():
    """21.10 (решение 9б): ночью «оплатил» — 10 мин ждём владельца, потом клиенту «проверим утром»."""
    from datetime import datetime, timedelta, timezone

    from services.dialog.night import wait_action
    since = datetime(2026, 10, 21, 0, 30, tzinfo=timezone.utc)   # 03:30 МСК
    assert wait_action("handoff", since, since + timedelta(minutes=5), dark=True, reason="payment") is None
    assert wait_action("handoff", since, since + timedelta(minutes=11), dark=True, reason="payment") == "defer"
    assert wait_action("handoff", since, since + timedelta(minutes=1), dark=True, reason="game") == "defer"


def test_owner_paid_words():
    """06.12, Макс п.16: «да пришли» в чате — оплата подтверждена; «пришли скрин» — просьба, не подтверждение."""
    from services.dialog import brain
    for t in ("да пришли", "Да, пришли!", "оплата пришла", "Деньги поступили", "да пришла 👍", "пришла"):
        assert brain.paid_cmd(t), t
    for t in ("пришли", "пришли скрин", "пришлите чек", "да", "получил", "да пришли скрин пожалуйста", "не пришли"):
        assert not brain.paid_cmd(t), t
