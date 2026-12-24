"""Tests for FastAPI endpoints using the test client."""

import json

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from event_store import EventStore


@pytest_asyncio.fixture
async def store(tmp_path):
    s = EventStore(tmp_path / "test.db")
    await s.open()
    yield s
    await s.close()


@pytest_asyncio.fixture
async def client(store, monkeypatch):
    # Patch the global store before importing the app
    import main
    monkeypatch.setattr(main, "store", store)
    # Disable the sync loop by patching do_sync to no-op
    monkeypatch.setattr(main, "do_sync", lambda: None)
    # Create a signed session cookie for test auth
    session_cookie = main.signer.dumps({"email": "test@example.com", "name": "Test", "picture": ""})
    # Use test client
    transport = ASGITransport(app=main.app)
    async with AsyncClient(transport=transport, base_url="http://test", cookies={"session": session_cookie}) as c:
        yield c


def _make_event(event_id, device_id="DEV-1", ts="2026-03-20T10:00:00Z",
                trigger=3, classification=1, rfid_codes=None):
    return {
        "eventId": event_id,
        "deviceId": device_id,
        "timestamp": ts,
        "eventTriggerSource": trigger,
        "eventClassification": classification,
        "rfidCodes": rfid_codes or [],
        "frameCount": 5,
    }


async def _seed_data(store):
    """Seed the store with basic test data."""
    await store.upsert_device("DEV-1", "Cat Door", {"connected": True})
    await store.upsert_pet("RFID-001", "Oni", "2026-03-20T10:00:00Z", "DEV-1")
    await store.upsert_pet("RFID-002", "Misha", "2026-03-19T15:00:00Z", "DEV-1")
    events = [
        _make_event(1, ts="2026-03-20T08:00:00Z", trigger=2, classification=1, rfid_codes=["RFID-001"]),
        _make_event(2, ts="2026-03-20T09:00:00Z", trigger=3, classification=1, rfid_codes=["RFID-001"]),
        _make_event(3, ts="2026-03-20T10:00:00Z", trigger=3, classification=3, rfid_codes=["RFID-001"]),
        _make_event(4, ts="2026-03-19T15:00:00Z", trigger=3, classification=1, rfid_codes=["RFID-002"]),
    ]
    await store.upsert_many(events)


# --- API Status ---

class TestStatusEndpoint:
    @pytest.mark.asyncio
    async def test_status(self, client, store):
        await store.set_meta("last_sync", "2026-03-20T10:00:00Z")
        await store.upsert(_make_event(1))
        resp = await client.get("/api/status")
        assert resp.status_code == 200
        data = resp.json()
        assert data["last_sync"] == "2026-03-20T10:00:00Z"
        assert data["event_count"] == 1

    @pytest.mark.asyncio
    async def test_status_empty(self, client):
        resp = await client.get("/api/status")
        assert resp.status_code == 200
        data = resp.json()
        assert data["last_sync"] is None
        assert data["event_count"] == 0


# --- CSV Export ---

class TestExportEndpoint:
    @pytest.mark.asyncio
    async def test_export_csv(self, client, store):
        await _seed_data(store)
        resp = await client.get("/api/export")
        assert resp.status_code == 200
        assert "text/csv" in resp.headers["content-type"]
        assert "attachment" in resp.headers["content-disposition"]
        lines = resp.text.strip().split("\n")
        assert len(lines) == 5  # header + 4 events
        assert "Event ID" in lines[0]

    @pytest.mark.asyncio
    async def test_export_csv_empty(self, client):
        resp = await client.get("/api/export")
        assert resp.status_code == 200
        lines = resp.text.strip().split("\n")
        assert len(lines) == 1  # header only


# --- Annotations API ---

class TestAnnotationsAPI:
    @pytest.mark.asyncio
    async def test_add_annotation(self, client, store):
        resp = await client.post("/api/annotations", json={"event_id": 100, "note": "test note"})
        assert resp.status_code == 200
        annotations = await store.get_annotations(100)
        assert len(annotations) == 1
        assert annotations[0]["note"] == "test note"

    @pytest.mark.asyncio
    async def test_list_annotations(self, client, store):
        await store.add_annotation(1, "note 1")
        await store.add_annotation(2, "note 2")
        resp = await client.get("/api/annotations")
        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == 2

    @pytest.mark.asyncio
    async def test_delete_annotation(self, client, store):
        await store.add_annotation(100, "to delete")
        annotations = await store.get_all_annotations()
        resp = await client.delete(f"/api/annotations/{annotations[0]['id']}")
        assert resp.status_code == 200
        assert await store.get_all_annotations() == []


# --- Alerts API ---

class TestAlertsAPI:
    @pytest.mark.asyncio
    async def test_add_alert(self, client, store):
        resp = await client.post("/api/alerts", json={
            "name": "Test Alert", "alert_type": "contraband", "threshold": None
        })
        assert resp.status_code == 200
        alerts = await store.get_alerts()
        assert len(alerts) == 1

    @pytest.mark.asyncio
    async def test_list_alerts(self, client, store):
        await store.add_alert("A1", "contraband", None)
        await store.add_alert("A2", "outside_too_long", 120)
        resp = await client.get("/api/alerts")
        assert resp.status_code == 200
        assert len(resp.json()) == 2

    @pytest.mark.asyncio
    async def test_update_alert(self, client, store):
        await store.add_alert("Test", "contraband", None)
        alerts = await store.get_alerts()
        resp = await client.put(f"/api/alerts/{alerts[0]['id']}", json={"enabled": False})
        assert resp.status_code == 200
        alerts = await store.get_alerts()
        assert alerts[0]["enabled"] is False

    @pytest.mark.asyncio
    async def test_delete_alert(self, client, store):
        await store.add_alert("Test", "contraband", None)
        alerts = await store.get_alerts()
        resp = await client.delete(f"/api/alerts/{alerts[0]['id']}")
        assert resp.status_code == 200
        assert await store.get_alerts() == []


# --- Schedules API ---

class TestSchedulesAPI:
    @pytest.mark.asyncio
    async def test_add_schedule(self, client, store):
        resp = await client.post("/api/schedules", json={
            "device_id": "DEV-1", "action": "lock", "hour": 22, "minute": 0
        })
        assert resp.status_code == 200
        schedules = await store.get_schedules()
        assert len(schedules) == 1

    @pytest.mark.asyncio
    async def test_list_schedules(self, client, store):
        await store.add_schedule("DEV-1", "lock", 22, 0)
        await store.add_schedule("DEV-1", "unlock", 7, 0)
        resp = await client.get("/api/schedules")
        assert resp.status_code == 200
        assert len(resp.json()) == 2

    @pytest.mark.asyncio
    async def test_delete_schedule(self, client, store):
        await store.add_schedule("DEV-1", "lock", 22, 0)
        schedules = await store.get_schedules()
        resp = await client.delete(f"/api/schedules/{schedules[0]['id']}")
        assert resp.status_code == 200
        assert await store.get_schedules() == []


# --- Diary ---

class TestDiaryEndpoint:
    @pytest.mark.asyncio
    async def test_diary_no_api_key(self, client, monkeypatch):
        import main
        monkeypatch.setattr(main, "ANTHROPIC_API_KEY", None)
        resp = await client.get("/api/diary")
        assert resp.status_code == 200
        data = resp.json()
        assert data["diary"] is None
        assert "ANTHROPIC_API_KEY" in data.get("error", "")


# --- Personal site (slederer.com) ---

@pytest_asyncio.fixture
async def site_client(store, monkeypatch):
    """Client whose Host header lands on the personal-site branch.

    httpx derives Host from base_url, so this hits slederer.com rather than the
    dashboard. Deliberately carries no session cookie: the public site is what
    a logged-out visitor sees.
    """
    import main
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "do_sync", lambda: None)
    transport = ASGITransport(app=main.app)
    async with AsyncClient(transport=transport, base_url="https://slederer.com") as c:
        yield c


@pytest_asyncio.fixture
async def oni_client(store, monkeypatch):
    """Client on the dashboard host, used to prove site routes 404 there."""
    import main
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "do_sync", lambda: None)
    transport = ASGITransport(app=main.app)
    async with AsyncClient(transport=transport, base_url="https://oni.slederer.com") as c:
        yield c


class TestPublicSite:
    @pytest.mark.asyncio
    async def test_homepage_renders_on_apex(self, site_client):
        resp = await site_client.get("/")
        assert resp.status_code == 200
        assert "text/html" in resp.headers["content-type"]
        assert "Stefan Lederer" in resp.text
        assert "Bitmovin" in resp.text

    @pytest.mark.asyncio
    async def test_homepage_renders_on_www(self, store, monkeypatch):
        import main
        monkeypatch.setattr(main, "store", store)
        transport = ASGITransport(app=main.app)
        async with AsyncClient(transport=transport, base_url="https://www.slederer.com") as c:
            resp = await c.get("/")
        assert resp.status_code == 200
        assert "Stefan Lederer" in resp.text

    @pytest.mark.asyncio
    async def test_root_on_dashboard_host_still_serves_dashboard(self, oni_client):
        """Guards the Host branch — the cat dashboard must be unaffected."""
        resp = await oni_client.get("/")
        assert resp.status_code == 200
        assert "OnlyCat" in resp.text

    @pytest.mark.asyncio
    async def test_homepage_lists_spv_companies(self, site_client):
        import content
        resp = await site_client.get("/")
        for company in content.spv_companies():
            assert company.name in resp.text
        assert "HockeyStack" in resp.text
        assert "GuardAero" in resp.text
        assert "Salvy" in resp.text

    @pytest.mark.asyncio
    async def test_spv_block_is_distinct_from_angel_block(self, site_client):
        resp = await site_client.get("/")
        assert "Rounds I lead" in resp.text
        assert "spv-card" in resp.text
        assert "angel-tile" in resp.text

    @pytest.mark.asyncio
    async def test_homepage_lists_angel_companies(self, site_client):
        import content
        resp = await site_client.get("/")
        for company in content.angel_companies():
            assert company.name in resp.text

    @pytest.mark.asyncio
    async def test_homepage_shows_both_incubator_cohorts(self, site_client):
        import content
        resp = await site_client.get("/")
        assert content.INCUBATOR.name in resp.text
        assert len(content.INCUBATOR.cohorts) == 2
        for cohort in content.INCUBATOR.cohorts:
            assert cohort.name in resp.text
            # each cohort states its own scale rather than a generic
            # "Iteration N" label
            if cohort.people:
                assert f"{cohort.people} people" in resp.text

    @pytest.mark.asyncio
    async def test_homepage_links_to_projects(self, site_client):
        resp = await site_client.get("/")
        assert 'href="/projects"' in resp.text

    @pytest.mark.asyncio
    async def test_homepage_no_longer_lists_side_projects(self, site_client):
        """Side projects moved to /projects — they must not be back on the homepage."""
        resp = await site_client.get("/")
        assert "OnlyCat Dashboard" not in resp.text
        assert "oni.slederer.com" not in resp.text

    @pytest.mark.asyncio
    async def test_homepage_hides_login_when_logged_out(self, site_client):
        resp = await site_client.get("/")
        assert "/auth/login" not in resp.text

    @pytest.mark.asyncio
    async def test_homepage_shows_logout_when_logged_in(self, store, monkeypatch):
        import main
        monkeypatch.setattr(main, "store", store)
        cookie = main.signer.dumps({"email": "a@b.c", "name": "Test", "picture": ""})
        transport = ASGITransport(app=main.app)
        async with AsyncClient(transport=transport, base_url="https://slederer.com",
                               cookies={"session": cookie}) as c:
            resp = await c.get("/")
        assert "/auth/logout" in resp.text

    @pytest.mark.asyncio
    async def test_homepage_meta_tags(self, site_client):
        resp = await site_client.get("/")
        assert 'rel="canonical"' in resp.text
        assert 'property="og:image"' in resp.text
        assert "https://slederer.com/static/site/og.png" in resp.text
        assert 'name="twitter:card"' in resp.text
        assert "application/ld+json" in resp.text

    @pytest.mark.asyncio
    async def test_projects_page_renders(self, site_client):
        import content
        resp = await site_client.get("/projects")
        assert resp.status_code == 200
        for project in content.PROJECTS:
            assert project.name.replace("\u00d7", "&#215;") in resp.text or project.name in resp.text
            assert project.href in resp.text
        for heading, _ in content.PROJECT_GROUPS.values():
            assert heading in resp.text

    @pytest.mark.asyncio
    async def test_projects_404_on_dashboard_host(self, oni_client):
        """The key gate: /projects does not exist on oni.slederer.com."""
        resp = await oni_client.get("/projects")
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_projects_404_on_unknown_host(self, client):
        resp = await client.get("/projects")
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_homepage_lists_incubator_products(self, site_client):
        import html

        import content
        resp = await site_client.get("/")
        for cohort in content.INCUBATOR.cohorts:
            for project in cohort.projects:
                # Jinja autoescapes, so "A & B" renders as "A &amp; B".
                assert html.escape(project.name) in resp.text, (
                    f"{project.name} missing from page"
                )

    @pytest.mark.asyncio
    async def test_homepage_shows_investment_focus(self, site_client):
        import html

        import content
        resp = await site_client.get("/")
        for label, _accent in content.THESIS.sectors:
            assert html.escape(label) in resp.text, f"{label} missing from page"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["/", "/projects"])
    async def test_no_em_dashes_in_rendered_pages(self, site_client, path):
        """Catches em dashes written straight into templates.

        tests/test_content.py only sees content.py, so a hardcoded one in
        homepage.html slipped through until this existed.
        """
        resp = await site_client.get(path)
        assert "—" not in resp.text, f"em dash rendered on {path}"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["/", "/projects"])
    async def test_no_placeholder_text_in_rendered_pages(self, site_client, path):
        resp = await site_client.get(path)
        lowered = resp.text.lower()
        for word in ("placeholder", "lorem ipsum", "tbd"):
            assert word not in lowered, f"{word!r} rendered on {path}"

    @pytest.mark.asyncio
    async def test_homepage_shows_hobbies(self, site_client):
        import content
        resp = await site_client.get("/")
        for hobby in content.PROFILE.hobbies:
            assert hobby.name in resp.text

    @pytest.mark.asyncio
    async def test_robots_allows_the_personal_site(self, site_client):
        resp = await site_client.get("/robots.txt")
        assert resp.status_code == 200
        assert "text/plain" in resp.headers["content-type"]
        assert "Allow: /" in resp.text
        assert "Disallow" not in resp.text
        assert "Sitemap: https://slederer.com/sitemap.xml" in resp.text

    @pytest.mark.asyncio
    async def test_robots_blocks_the_dashboard_host(self, oni_client):
        """oni.slederer.com is public and serves /share, so keep it unindexed."""
        resp = await oni_client.get("/robots.txt")
        assert resp.status_code == 200
        assert "Disallow: /" in resp.text
        assert "Allow: /" not in resp.text

    @pytest.mark.asyncio
    async def test_robots_blocks_unknown_hosts(self, client):
        resp = await client.get("/robots.txt")
        assert resp.status_code == 200
        assert "Disallow: /" in resp.text

    @pytest.mark.asyncio
    async def test_sitemap_lists_every_public_page(self, site_client):
        import main
        resp = await site_client.get("/sitemap.xml")
        assert resp.status_code == 200
        assert "xml" in resp.headers["content-type"]
        for path in main.SITEMAP_PATHS:
            assert f"<loc>https://slederer.com{path}</loc>" in resp.text

    @pytest.mark.asyncio
    async def test_sitemap_paths_are_all_reachable(self, site_client):
        """Guards against a sitemap advertising a URL that 404s."""
        import main
        for path in main.SITEMAP_PATHS:
            page = await site_client.get(path)
            assert page.status_code == 200, f"sitemap lists {path} but it is {page.status_code}"

    @pytest.mark.asyncio
    async def test_sitemap_404s_on_the_dashboard_host(self, oni_client):
        resp = await oni_client.get("/sitemap.xml")
        assert resp.status_code == 404


class TestProjectStatus:
    @pytest.mark.parametrize("code,location,expected", [
        (200, "", "public"),
        (None, "", "offline"),
        (502, "", "offline"),
        (401, "", "private"),
        (403, "", "private"),
        (307, "https://tracker.slederer.com/login?next=%2F", "private"),
        (302, "https://x.cloudflareaccess.com/cdn-cgi/access/login/y", "private"),
        (302, "https://accounts.google.com/o/oauth2/v2/auth?x=1", "private"),
        (301, "https://www.example.com/", "public"),
    ])
    def test_classify_probe(self, code, location, expected):
        import main
        assert main.classify_probe(code, location) == expected

    @pytest.mark.asyncio
    async def test_badges_render_but_projects_stay_listed(self, site_client, monkeypatch):
        """A down or gated host is labelled, never dropped from the list."""
        import content, main
        hosts = [p.host for p in content.PROJECTS]
        monkeypatch.setattr(main, "_project_status",
                            {hosts[0]: "offline", hosts[1]: "private"})
        resp = await site_client.get("/projects")
        assert "proj-badge-offline" in resp.text
        assert "proj-badge-private" in resp.text
        for p in content.PROJECTS:
            assert p.href in resp.text


class TestIncubatorNextRound:
    @pytest.mark.asyncio
    async def test_open_applications_callout(self, site_client):
        import content
        inc = content.INCUBATOR
        resp = await site_client.get("/")
        assert inc.next_round in resp.text
        for link in inc.next_round_links:
            assert link.url in resp.text


# --- Security hardening ---------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
async def test_api_explorer_not_public(client, path):
    resp = await client.get(path)
    assert resp.status_code == 404


class _FakeResp:
    def __init__(self, status, data):
        self.status_code = status
        self._data = data

    def json(self):
        return self._data


class _FakeGoogle:
    def __init__(self, userinfo):
        self.userinfo = userinfo

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, *a, **kw):
        return _FakeResp(200, {"access_token": "t"})

    async def get(self, *a, **kw):
        return _FakeResp(200, self.userinfo)


@pytest.mark.asyncio
async def test_session_cookie_is_secure_httponly(client, monkeypatch):
    import main
    monkeypatch.setattr(main, "ALLOWED_EMAILS", ["owner@example.com"])
    monkeypatch.setattr(main.httpx, "AsyncClient",
                        lambda *a, **kw: _FakeGoogle({"email": "owner@example.com", "verified_email": True}))
    resp = await client.get("/auth/callback?code=x")
    cookie = resp.headers["set-cookie"].lower()
    assert "session=" in cookie
    assert "secure" in cookie
    assert "httponly" in cookie
    assert "samesite=lax" in cookie


@pytest.mark.asyncio
async def test_denied_email_is_html_escaped(client, monkeypatch):
    import main
    monkeypatch.setattr(main, "ALLOWED_EMAILS", ["owner@example.com"])
    monkeypatch.setattr(main.httpx, "AsyncClient",
                        lambda *a, **kw: _FakeGoogle({"email": "<script>x</script>@evil.com", "verified_email": False}))
    resp = await client.get("/auth/callback?code=x")
    assert resp.status_code == 403
    assert "<script>" not in resp.text
    assert "&lt;script&gt;" in resp.text


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/", "/projects"])
async def test_site_pages_carry_cloudflare_web_analytics(site_client, path):
    resp = await site_client.get(path)
    assert resp.status_code == 200
    assert "static.cloudflareinsights.com/beacon.min.js" in resp.text
    assert "09feeef749654e9188858177c1b51809" in resp.text


async def test_spacex_shows_ipo_badge(site_client):
    from content import PORTFOLIO
    assert next(c for c in PORTFOLIO if c.name == "SpaceX").status == "public"
    resp = await site_client.get("/")
    assert 'co-badge-public">IPO</span>' in resp.text


async def test_public_status_is_tracked_not_resolved(store):
    import portfolio_store
    assert "public" in portfolio_store.STATUSES
