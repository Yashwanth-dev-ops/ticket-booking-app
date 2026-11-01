from app.models import Role
from tests.conftest import PASSWORD, csrf_from, login, make_user


def test_register_login_logout(client):
    token = csrf_from(client, "/register")
    r = client.post("/register", data={"email": "New@Example.com", "full_name": "New Person",
                                       "password": "long-enough-pw", "csrf_token": token}, follow_redirects=False)
    assert r.status_code == 303
    assert "New Person" in client.get("/").text

    token = csrf_from(client, "/")
    client.post("/logout", data={"csrf_token": token})
    assert "Log in" in client.get("/").text

    r = login(client, "new@example.com", "long-enough-pw")  # email is case-insensitive
    assert r.status_code == 303


def test_register_rejects_short_password_and_duplicates(client, db):
    make_user(db, "taken@example.com")
    token = csrf_from(client, "/register")
    r = client.post("/register", data={"email": "a@b.com", "full_name": "A", "password": "short", "csrf_token": token})
    assert r.status_code == 400 and "at least 10" in r.text
    r = client.post("/register", data={"email": "taken@example.com", "full_name": "A",
                                       "password": "long-enough-pw", "csrf_token": token})
    assert r.status_code == 400 and "already exists" in r.text


def test_wrong_password_and_rate_limit(client, db):
    make_user(db, "user@example.com")
    for _ in range(10):
        r = login(client, "user@example.com", "wrong-password")
        assert r.status_code == 400
    r = login(client, "user@example.com", PASSWORD)
    assert r.status_code == 429  # locked out for this window, even with the right password


def test_form_without_csrf_is_rejected(client, db):
    make_user(db, "user@example.com")
    r = client.post("/login", data={"email": "user@example.com", "password": PASSWORD})
    assert r.status_code == 400


def test_protected_pages_redirect_to_login(client):
    r = client.get("/my/bookings", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login?next=")


def test_login_ignores_external_next_url(client, db):
    make_user(db, "user@example.com")
    token = csrf_from(client, "/login")
    r = client.post("/login", data={"email": "user@example.com", "password": PASSWORD, "csrf_token": token,
                                    "next": "https://evil.example"}, follow_redirects=False)
    assert r.headers["location"] == "/"


def test_deactivated_user_cannot_log_in(client, db):
    user = make_user(db, "user@example.com")
    user.is_active = False
    db.commit()
    assert login(client, "user@example.com").status_code == 400


def test_roles_are_enforced(client, db):
    make_user(db, "customer@example.com")
    login(client, "customer@example.com")
    assert client.get("/organizer").status_code == 403
    assert client.get("/admin").status_code == 403


def test_admin_can_change_role_and_it_is_audited(client, db):
    make_user(db, "admin@example.com", Role.ADMIN)
    target = make_user(db, "someone@example.com")
    login(client, "admin@example.com")
    token = csrf_from(client, "/admin/users")
    r = client.post(f"/admin/users/{target.id}/role", data={"role": "organizer", "csrf_token": token})
    assert r.status_code == 200
    db.refresh(target)
    assert target.role == "organizer"
    assert "user.role" in client.get("/admin/audit").text
