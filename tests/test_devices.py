from datetime import datetime, timedelta

from pantry_mcp import clock
from pantry_mcp.services import devices

FROZEN = datetime(2026, 12, 7, 12, 0, tzinfo=clock.TZ)  # frozen_now i conftest


def dump(conn) -> str:
    return "\n".join(str(tuple(r)) for t in ("access_devices", "access_invites")
                     for r in conn.execute(f"SELECT * FROM {t}"))


def test_an_invite_gives_one_device_once(conn):
    invite = devices.invite(conn, "Annes iPhone")
    assert devices.invited_name(conn, invite.code) == "Annes iPhone"
    cookie = devices.redeem(conn, invite.code)
    assert cookie is not None
    assert devices.find(conn, cookie).name == "Annes iPhone"
    assert devices.redeem(conn, invite.code) is None
    assert devices.invited_name(conn, invite.code) is None
    assert [d.name for d in devices.list_devices(conn)] == ["Annes iPhone"]


def test_an_invite_expires(conn, frozen_now):
    invite = devices.invite(conn, "Køkkenets tablet")
    frozen_now(FROZEN + devices.INVITE_TTL)
    assert devices.invited_name(conn, invite.code) is None
    assert devices.redeem(conn, invite.code) is None
    assert devices.list_devices(conn) == []


def test_unknown_codes_and_cookies_find_nothing(conn):
    devices.invite(conn, "Telefon")
    assert devices.redeem(conn, "gæt") is None
    assert devices.find(conn, "gæt") is None


def test_the_device_may_choose_its_own_name(conn):
    for chosen, expected in [("  Bos   telefon ", "Bos telefon"), ("", "Foreslået"), ("x" * 99, "x" * 40)]:
        cookie = devices.redeem(conn, devices.invite(conn, "Foreslået").code, chosen)
        assert devices.find(conn, cookie).name == expected


def test_revoking_one_device_leaves_the_others(conn):
    lost = devices.start_session(conn, "Tabt telefon")
    kept = devices.start_session(conn, "Annes iPhone")
    assert devices.revoke(conn, devices.find(conn, lost).id)
    assert devices.find(conn, lost) is None
    assert devices.find(conn, kept).name == "Annes iPhone"
    assert not devices.revoke(conn, 999)


def test_only_hashes_of_cookies_and_codes_are_stored(conn):
    invite = devices.invite(conn, "Telefon")
    stored = dump(conn)
    assert invite.code not in stored
    cookie = devices.redeem(conn, invite.code)
    assert cookie not in dump(conn)


def test_last_seen_is_written_at_most_every_ten_minutes(conn, frozen_now):
    cookie = devices.start_session(conn, "Telefon")
    frozen_now(FROZEN + timedelta(minutes=9))
    assert devices.find(conn, cookie).last_seen_at == FROZEN.isoformat(timespec="seconds")
    frozen_now(FROZEN + timedelta(minutes=11))
    seen = (FROZEN + timedelta(minutes=11)).isoformat(timespec="seconds")
    assert devices.find(conn, cookie).last_seen_at == seen
    assert devices.list_devices(conn)[0].last_seen_at == seen
