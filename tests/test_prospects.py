"""The prospect browser holds contact names and emails: it must be owner-only."""
import gzip
import json

import pytest
from fastapi.testclient import TestClient

import main

OWNER = "owner@example.com"


@pytest.fixture
def client(tmp_path, monkeypatch):
    snap = tmp_path / "snap.json.gz"
    snap.write_bytes(gzip.compress(json.dumps({"companies": [], "contacts": []}).encode()))
    monkeypatch.setattr(main, "PROSPECTS_SNAPSHOT", snap)
    monkeypatch.setattr(main, "ALLOWED_EMAILS", [OWNER])
    monkeypatch.setattr(main, "PROSPECTS_DOMAINS", ["bitmovin.com"])
    return TestClient(main.app, base_url="https://slederer.com")


def login(c, email):
    c.cookies.set("session", main.signer.dumps({"email": email}))


def test_anonymous_page_redirects_to_login(client):
    r = client.get("/admin/prospects", follow_redirects=False)
    assert r.status_code == 302 and "/auth/login" in r.headers["location"]


def test_anonymous_api_is_401(client):
    assert client.get("/api/admin/prospects").status_code == 401


def test_other_user_is_403(client):
    login(client, "someone@else.com")
    assert client.get("/api/admin/prospects").status_code == 403


def test_owner_gets_uncached_gzip(client):
    login(client, OWNER)
    r = client.get("/api/admin/prospects")
    assert r.status_code == 200
    assert r.headers["content-encoding"] == "gzip"
    assert "no-store" in r.headers["cache-control"]
    assert r.json() == {"companies": [], "contacts": []}


def test_not_served_on_dashboard_host(client):
    login(client, OWNER)
    c = TestClient(main.app, base_url="https://oni.slederer.com")
    c.cookies.set("session", main.signer.dumps({"email": OWNER}))
    assert c.get("/admin/prospects", follow_redirects=False).status_code == 404


def test_bitmovin_user_can_browse_prospects(client):
    login(client, "colleague@bitmovin.com")
    assert client.get("/api/admin/prospects").status_code == 200
    assert client.get("/admin/prospects").status_code == 200


def test_bitmovin_user_cannot_see_portfolio_or_dashboard_controls(client):
    login(client, "colleague@bitmovin.com")
    assert client.get("/api/admin/portfolio").status_code in (401, 403)
    assert client.get("/admin", follow_redirects=False).status_code in (302, 401, 403)
    assert client.get("/auth/me").json() is None


def test_lookalike_domain_is_rejected(client):
    login(client, "x@notbitmovin.com")
    assert client.get("/api/admin/prospects").status_code == 403
    login(client, "x@bitmovin.com.evil.io")
    assert client.get("/api/admin/prospects").status_code == 403
