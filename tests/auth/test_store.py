"""fintrack.auth UserStore: accounts, password checks, the signing key."""

import pytest
from sqlalchemy import MetaData, create_engine

from fintrack.auth import AuthError, UserStore, define_tables


@pytest.fixture
def store():
    metadata = MetaData()
    schema = define_tables(metadata)
    engine = create_engine("sqlite:///:memory:", future=True)
    metadata.create_all(engine)
    return UserStore(engine, schema)


def test_add_and_authenticate(store):
    user = store.add_user("Mike", "correct horse")
    assert user["username"] == "mike"
    assert store.authenticate("MIKE ", "correct horse")["id"] == user["id"]
    assert store.authenticate("mike", "wrong password") is None
    assert store.authenticate("nobody", "correct horse") is None
    assert store.authenticate("", "") is None


def test_password_is_hashed_with_a_salt(store):
    store.add_user("a", "same password")
    store.add_user("b", "same password")
    u = store.schema.users
    with store.engine.connect() as conn:
        hashes = [r.password_hash for r in conn.execute(u.select())]
    assert all(h.startswith("scrypt:") for h in hashes)
    assert "same password" not in "".join(hashes)
    assert hashes[0] != hashes[1]


@pytest.mark.parametrize("name", ["", " ", "has space", "-leading", "x" * 65])
def test_bad_usernames_are_refused(store, name):
    with pytest.raises(AuthError):
        store.add_user(name, "long enough")


def test_short_password_and_duplicate_are_refused(store):
    with pytest.raises(AuthError, match="at least 8"):
        store.add_user("me", "short")
    store.add_user("me", "long enough")
    with pytest.raises(AuthError, match="already exists"):
        store.add_user("ME", "long enough")


def test_set_password_bumps_session_version(store):
    user = store.add_user("me", "first password")
    store.set_password("me", "second password")
    assert store.authenticate("me", "first password") is None
    again = store.authenticate("me", "second password")
    assert again["session_version"] == user["session_version"] + 1
    with pytest.raises(AuthError, match="No such user"):
        store.set_password("ghost", "whatever123")


def test_remove_user(store):
    user = store.add_user("me", "long enough")
    store.remove_user("me")
    assert store.get_user(user["id"]) is None
    assert store.count_users() == 0
    with pytest.raises(AuthError):
        store.remove_user("me")


def test_list_and_record_login(store):
    store.add_user("zed", "long enough")
    user = store.add_user("amy", "long enough")
    assert [u["username"] for u in store.list_users()] == ["amy", "zed"]
    assert user["last_login_at"] is None
    store.record_login(user["id"])
    assert store.get_user(user["id"])["last_login_at"] is not None


def test_secret_key_is_generated_once(store):
    key = store.secret_key()
    assert len(key) == 64
    assert store.secret_key() == key
