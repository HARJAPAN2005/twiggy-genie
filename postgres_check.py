"""Run only on a disposable loopback Postgres cluster with an empty twiggy schema."""

import os
import secrets
from concurrent.futures import ThreadPoolExecutor

from psycopg.conninfo import conninfo_to_dict

import commerce
import storage
from catalog import Profile


def check():
    if conninfo_to_dict(os.environ["DATABASE_URL"]).get("host") != "127.0.0.1":
        raise RuntimeError("Requires isolated loopback PostgreSQL")
    os.environ["DB_SCHEMA"] = "twiggy"
    storage.start()
    try:
        address = "Test 'suite' ?"
        profile = Profile(address=address).model_dump()
        email = secrets.token_hex(10) + "@example.test"
        password = secrets.token_urlsafe()
        t = storage.register(profile, email, password)
        user = storage.authenticate(t)

        def edit(qty):
            try:
                commerce.edit(user, "D0001", qty, "set", None, 0, None)
                return True
            except ValueError as err:
                assert "Cart changed" in str(err)
                return False

        with ThreadPoolExecutor(2) as pool:
            assert sum(pool.map(edit, [1, 2])) == 1
        commerce.edit(user, "D0001", 1, "set", None, None, None)
        key = commerce.preview(user).confirmation_id

        def pay(_):
            try:
                return commerce.place(user, key).placed
            except ValueError as err:
                assert "Invalid or expired" in str(err)
                return False

        with ThreadPoolExecutor(6) as pool:
            assert sum(pool.map(pay, range(6))) == 1
        commerce.edit(user, "D0001", 1, "add", None, None, None)
        with storage.pool.connection() as connection:
            connection.close()
        assert storage.authenticate(t) == user
        storage.stop()
        storage.start()
        assert storage.authenticate(storage.login(email, password)) == user
        with storage.shopper(user) as (s, sql):
            assert sql("SELECT current_schema()").fetchone()[0] == "twiggy"
            assert (
                sql("SELECT count(*) FROM orders WHERE uid=?", (user,)).fetchone()[0]
                == 1
            )
            assert s["profile"] == profile and commerce.cart(s).total == 343
        print(
            "PASS Postgres schema, parameter binding, racing edits, checkout, reconnect and restart"
        )
    finally:
        storage.stop()


if __name__ == "__main__":
    check()
