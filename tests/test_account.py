"""The sign-in details (user request 2026-11-30): a new install signs in with admin / admin, and
the username and password are changed in Settings.

A fresh database gets one account, `admin` with the password `admin`, so nothing has to be set up
before the app can be opened. That default is marked as such until it is changed: the app says so
(Settings shows a warning) and changing it clears the mark. Changing the sign-in always needs the
current password, even from a signed-in session, and it signs the other devices out.
"""

from __future__ import annotations

import sqlite3

from fastapi.testclient import TestClient

ADMIN = {"username": "admin", "password": "admin"}


def fresh_client() -> TestClient:
    """A second app on the same config folder, as if the container restarted."""
    from mediamaster.app import create_app

    return TestClient(create_app())


# --- the default account ----------------------------------------------------------------------


def test_a_new_install_signs_in_with_admin_and_admin(client):
    assert client.post("/api/v1/auth/login", json=ADMIN).status_code == 204
    assert client.get("/api/v1/auth/me").json()["username"] == "admin"


def test_a_new_install_says_the_sign_in_is_still_the_default(client):
    assert client.get("/api/v1/setup").json() == {"needs_setup": False, "default_credentials": True}


def test_the_default_password_is_hashed_not_stored(client, config_dir):
    con = sqlite3.connect(config_dir / "mediamaster.db")
    try:
        row = con.execute("SELECT username, password_hash FROM user").fetchone()
    finally:
        con.close()
    assert row[0] == "admin"
    assert row[1].startswith("$argon2id$") and "admin" not in row[1]


def test_the_default_account_can_make_an_api_key_for_scripts(client):
    client.post("/api/v1/auth/login", json=ADMIN)
    key = client.post("/api/v1/auth/api-key").json()["api_key"]
    client.cookies.clear()
    assert client.get("/api/v1/summary", headers={"X-Api-Key": key}).status_code == 200


# --- changing the sign-in in Settings ---------------------------------------------------------


def test_changing_the_sign_in_needs_the_current_password(client):
    client.post("/api/v1/auth/login", json=ADMIN)
    r = client.patch("/api/v1/auth/account",
                     json={"current_password": "not it", "new_password": "a longer secret"})
    assert r.status_code == 401 and "password" in r.json()["detail"].lower()
    client.cookies.clear()
    assert client.post("/api/v1/auth/login", json=ADMIN).status_code == 204, "unchanged"


def test_changing_the_username_and_the_password_takes_effect(client):
    client.post("/api/v1/auth/login", json=ADMIN)
    r = client.patch("/api/v1/auth/account", json={"current_password": "admin",
                                                   "username": "jalon",
                                                   "new_password": "a longer secret"})
    assert r.status_code == 200, r.text
    assert r.json() == {"username": "jalon", "default_credentials": False}
    assert client.get("/api/v1/auth/me").json()["username"] == "jalon", "this session stays signed in"
    client.cookies.clear()
    assert client.post("/api/v1/auth/login", json=ADMIN).status_code == 401, "the old sign-in is gone"
    assert client.post("/api/v1/auth/login",
                       json={"username": "jalon", "password": "a longer secret"}).status_code == 204
    assert client.get("/api/v1/setup").json()["default_credentials"] is False


def test_the_password_alone_can_be_changed(client):
    client.post("/api/v1/auth/login", json=ADMIN)
    r = client.patch("/api/v1/auth/account",
                     json={"current_password": "admin", "new_password": "a longer secret"})
    assert r.status_code == 200 and r.json()["username"] == "admin"
    client.cookies.clear()
    assert client.post("/api/v1/auth/login",
                       json={"username": "admin", "password": "a longer secret"}).status_code == 204


def test_the_username_alone_can_be_changed(client):
    client.post("/api/v1/auth/login", json=ADMIN)
    r = client.patch("/api/v1/auth/account", json={"current_password": "admin", "username": "jalon"})
    assert r.status_code == 200 and r.json()["username"] == "jalon"
    client.cookies.clear()
    assert client.post("/api/v1/auth/login",
                       json={"username": "jalon", "password": "admin"}).status_code == 204


def test_a_short_new_password_is_refused_and_nothing_changes(client):
    client.post("/api/v1/auth/login", json=ADMIN)
    r = client.patch("/api/v1/auth/account",
                     json={"current_password": "admin", "new_password": "short"})
    assert r.status_code == 422
    client.cookies.clear()
    assert client.post("/api/v1/auth/login", json=ADMIN).status_code == 204


def test_a_name_that_is_not_a_username_is_refused(client):
    client.post("/api/v1/auth/login", json=ADMIN)
    r = client.patch("/api/v1/auth/account", json={"current_password": "admin", "username": "a b/c"})
    assert r.status_code == 422


def test_asking_for_no_change_is_refused(client):
    client.post("/api/v1/auth/login", json=ADMIN)
    r = client.patch("/api/v1/auth/account", json={"current_password": "admin"})
    assert r.status_code == 400
    assert "username" in r.json()["detail"].lower() or "password" in r.json()["detail"].lower()


def test_changing_the_sign_in_signs_the_other_devices_out(client):
    client.post("/api/v1/auth/login", json=ADMIN)
    with fresh_client() as other:
        other.post("/api/v1/auth/login", json=ADMIN)
        assert other.get("/api/v1/auth/me").status_code == 200
        assert client.patch("/api/v1/auth/account",
                            json={"current_password": "admin",
                                  "new_password": "a longer secret"}).status_code == 200
        assert client.get("/api/v1/auth/me").status_code == 200, "the device that changed it stays in"
        assert other.get("/api/v1/auth/me").status_code == 401, "the other device is signed out"


def test_signing_in_is_needed_to_change_the_sign_in(client):
    r = client.patch("/api/v1/auth/account",
                     json={"current_password": "admin", "new_password": "a longer secret"})
    assert r.status_code == 401


# --- the default is seeded once, and the wizard still works -----------------------------------


def test_a_restart_does_not_put_the_default_back(client):
    client.post("/api/v1/auth/login", json=ADMIN)
    assert client.patch("/api/v1/auth/account",
                        json={"current_password": "admin", "username": "jalon",
                              "new_password": "a longer secret"}).status_code == 200
    with fresh_client() as again:
        assert again.post("/api/v1/auth/login", json=ADMIN).status_code == 401
        assert again.post("/api/v1/auth/login",
                          json={"username": "jalon", "password": "a longer secret"}).status_code == 204
        assert again.get("/api/v1/setup").json()["default_credentials"] is False


def test_the_first_run_wizard_still_sets_the_account(client):
    r = client.post("/api/v1/setup", json={"username": "jalon", "password": "correct horse"})
    assert r.status_code == 201, r.text
    assert r.json()["username"] == "jalon" and r.json()["api_key"]
    assert "httponly" in r.headers["set-cookie"].lower()
    client.cookies.clear()
    assert client.post("/api/v1/auth/login", json=ADMIN).status_code == 401, "the default is replaced"
    assert client.post("/api/v1/auth/login",
                       json={"username": "jalon", "password": "correct horse"}).status_code == 204
    again = client.post("/api/v1/setup", json={"username": "evil", "password": "correct horse"})
    assert again.status_code == 409, "the wizard cannot take the account over later"


def test_there_is_only_ever_one_account(client, config_dir):
    client.post("/api/v1/setup", json={"username": "jalon", "password": "correct horse"})
    con = sqlite3.connect(config_dir / "mediamaster.db")
    try:
        assert con.execute("SELECT count(*) FROM user").fetchone()[0] == 1
    finally:
        con.close()
