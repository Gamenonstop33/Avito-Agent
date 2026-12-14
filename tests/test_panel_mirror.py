"""03.12: копия кабинета в бакете Яндекса — только просмотр, данные зашифрованы, учёток и почты в ней нет."""
import asyncio
import base64
import gzip
import json
import os
import re
from datetime import date, datetime, timezone

import pytest

from services.panel import mirror

K = base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip("=")


def test_only_listed_answers_and_no_secrets():
    names = list(mirror.requests(None, date(2026, 12, 3)))
    assert {n.split("?")[0] for n in names} == {"/api/ai/summary", "/api/dash", "/api/ads", "/api/demand", "/api/bidstat", "/api/today",
                                                "/api/weekly", "/api/bidder"}
    assert not [n for n in names if re.search(r"account|mail|expens|login|password|/me|config", n)]
    assert "/api/dash?end=2026-12-03&start=2026-11-04" in names and "/api/dash?end=2026-11-30&shop=PREMIUM MARKET&start=2026-11-01" in names
    assert "/api/bidstat?range=7&shop=GameNonStop" in names and "/api/bidder" in names
    assert "/api/dash?end=2026-12-03&start=2026-12-03" in names      # срез «Сегодня»
    assert mirror.ranges(date(2027, 1, 5))[-1] == ("2026-12-01", "2026-12-31")


def test_sealed_and_opened_only_with_key():
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    k, data = os.urandom(32), {"answers": {"/api/dash": {"revenue": 123456789}}}
    a, b = mirror.seal(data, k), mirror.seal(data, k)
    assert a != b and b"123456789" not in a and b"revenue" not in a
    assert json.loads(gzip.decompress(AESGCM(k).decrypt(a[:12], a[12:], None))) == data
    with pytest.raises(InvalidTag):
        AESGCM(os.urandom(32)).decrypt(a[:12], a[12:], None)


def test_page_for_bucket():
    p = mirror.page().decode()
    assert "/static/" not in p and 'name="password"' not in p and "Content-Security-Policy" in p
    scripts = re.findall(r'<script src="([^"]+)"', p)
    assert scripts[0] == "mirror.js" and set(scripts) | {"app.css"} == set(mirror.FILES)
    assert K not in p and 'id="app"' in p and 'id="login"' in p


def test_off_without_settings_and_link_needs_them(monkeypatch):
    vals = {"MIRROR_BUCKET": "b1", "MIRROR_KEY_ID": "id", "MIRROR_SECRET": "s", "MIRROR_KEY": K}
    monkeypatch.setattr(mirror, "env", lambda n: vals.get(n, ""))
    assert mirror.settings()["BUCKET"] == "b1"
    assert asyncio.run(mirror.link(u=None))["url"] == f"https://b1.website.yandexcloud.net/#k={K}"
    vals["MIRROR_KEY"] = "short"
    assert mirror.settings() is None
    vals.clear()
    assert mirror.settings() is None and asyncio.run(mirror.mirror_loop(None)) is None      # не настроена — выходит сразу


def test_signature_has_no_secret():
    s = {"BUCKET": "b1", "KEY_ID": "id", "SECRET": "very-secret", "KEY": K}
    h = mirror.signed(s, "data.bin", b"x", {"Content-Type": "text/plain"}, datetime(2026, 12, 3, tzinfo=timezone.utc))
    assert "very-secret" not in str(h) and h["authorization"].startswith("AWS4-HMAC-SHA256 Credential=id/20261203/ru-central1/s3/aws4_request")
    assert "content-type;host;x-amz-content-sha256;x-amz-date" in h["authorization"]
