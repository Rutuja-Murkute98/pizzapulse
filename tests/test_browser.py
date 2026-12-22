"""Real Chromium against a loopback Flask server and the isolated integration fixture."""

import csv
import os
import secrets
import threading

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from werkzeug.security import generate_password_hash
from werkzeug.serving import make_server

from pizzapulse.config import load_settings
from pizzapulse.web import create_app


@pytest.fixture(scope="module")
def site():
    if not all(
        os.getenv("TEST_" + prefix + "DATABASE_URL") for prefix in ("", "APP_", "READONLY_")
    ):
        pytest.skip("needs synthetic integration fixture")
    owner, app, reader = [
        conninfo_to_dict(os.environ["TEST_" + prefix + "DATABASE_URL"])
        for prefix in ("", "APP_", "READONLY_")
    ]
    assert owner["host"] in ("localhost", "127.0.0.1")
    assert all(
        (d["host"], d.get("port"), d["dbname"])
        == (owner["host"], owner.get("port"), owner["dbname"])
        for d in (reader, app)
    )
    settings = load_settings(
        dict(
            POSTGRES_HOST=owner["host"],
            POSTGRES_DB=owner["dbname"],
            POSTGRES_PORT=owner.get("port", "5432"),
            DB_APP_USER=app["user"],
            DB_APP_PASSWORD=app["password"],
            DB_READONLY_USER=reader["user"],
            DB_READONLY_PASSWORD=reader["password"],
            LLM_MODE="demo",
            FLASK_SECRET_KEY=secrets.token_urlsafe(48),
        )
    )
    server = make_server("127.0.0.1", 0, create_app(settings), threaded=True)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        worker.join(5)


@pytest.fixture
def account(site):
    user = "browser" + secrets.token_hex(6)
    password = secrets.token_urlsafe(24)
    with psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True) as db:
        mid = db.execute(
            "INSERT INTO app.managers(username,display_name,password_hash,manager_role) "
            "VALUES (%s,'Browser test',%s,'area_manager') RETURNING manager_id",
            (user, generate_password_hash(password)),
        ).fetchone()[0]
        try:
            db.execute(
                "INSERT INTO app.manager_stores(manager_id,store_id) VALUES (%s,1),(%s,2)",
                (mid, mid),
            )
            yield user, password
        finally:
            db.execute("DELETE FROM app.managers WHERE manager_id=%s AND username=%s", (mid, user))


@pytest.mark.integration
@pytest.mark.parametrize("mobile", [False, True])
def test_manager_journey(site, account, mobile, tmp_path):
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv("PP_CHROMIUM"))
        try:
            page = browser.new_page(
                viewport={"width": 390 if mobile else 1366, "height": 844},
                is_mobile=mobile,
                has_touch=mobile,
            )
            page.set_default_timeout(10000)
            page.goto(site + "/login")
            page.fill("#username", account[0])
            page.fill("#password", account[1])
            page.click("#auth-form button[type=submit]")
            expect(page.locator("#question")).to_be_visible()
            page.wait_for_load_state("load")
            question = "Show me daily revenue for October 2026."
            page.fill("#question", question)
            page.click("#ask-button")
            expect(page.locator(".chart svg").first).to_be_visible(timeout=12000)
            if mobile:
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            page.locator("details:not([open]):has(table.result) summary").click()
            with page.expect_download() as download:
                page.get_by_text("Download CSV", exact=True).click()
            dest = tmp_path / "results.csv"
            download.value.save_as(dest)
            with dest.open(encoding="utf-8-sig", newline="") as file:
                rows = list(csv.reader(file))
            assert len(rows) > 2 and len(rows[0]) >= 2
            page.reload()
            page.click("#history-btn")
            expect(page.locator("#conversation-list")).to_contain_text("daily revenue")
            page.goto(site + "/account/schedules")
            page.check("input[value=alert]")
            page.fill("[name=title]", "Morning test")
            page.fill("[name=threshold]", "12")
            page.click("#schedule-form button[type=submit]")
            # The redirect returns to the same URL. Only the new page lists the saved alert.
            schedules = page.locator(".schedules-table")
            expect(schedules).to_contain_text("Morning test")
            page.wait_for_load_state("load")
            page.reload()
            expect(schedules).to_contain_text("Morning test")
        finally:
            browser.close()
