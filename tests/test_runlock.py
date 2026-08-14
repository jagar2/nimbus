"""Instrument ownership: one client at a time, and no permanent deadlock.

``zmq.REP`` fair-queues requests from every connected peer, so two clients
pointed at one server interleave message by message into an acquisition each
believes it owns. On a shared instrument running unattended that is a
colleague's stage move landing mid-tilt-series.
"""

from __future__ import annotations

import pytest

from nimbus.servers.runlock import DEFAULT_TTL_S, LockError, RunLock


class _Clock:
    """Controllable time, so lease expiry is tested rather than waited for."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def _lock(ttl=60.0):
    clock = _Clock()
    return RunLock(ttl_s=ttl, clock=clock), clock


# --- exclusivity ---------------------------------------------------------


def test_a_free_instrument_can_be_claimed():
    lock, _ = _lock()
    lock.acquire("alice", {"owner": "alice"})
    assert lock.holder == "alice"


def test_a_second_client_is_refused_while_the_first_holds_it():
    lock, _ = _lock()
    lock.acquire("alice", {"owner": "alice"})
    with pytest.raises(LockError, match="in use"):
        lock.acquire("bob")


def test_the_refusal_names_the_holder_so_you_know_who_to_ask():
    """An error saying only 'busy' sends someone to reboot the server."""
    lock, _ = _lock()
    lock.acquire("alice-pid-1", {"owner": "alice"})
    with pytest.raises(LockError) as exc:
        lock.acquire("bob")
    text = str(exc.value)
    assert "alice-pid-1" in text and "alice" in text
    assert "restart the server" in text, "must warn that restarting does not help"


def test_writes_by_a_non_holder_are_refused():
    lock, _ = _lock()
    lock.acquire("alice")
    with pytest.raises(LockError, match="refused"):
        lock.require("bob")


def test_the_holder_may_continue():
    lock, _ = _lock()
    lock.acquire("alice")
    lock.require("alice")  # must not raise


# --- implicit claim ------------------------------------------------------


def test_a_free_instrument_is_claimed_by_whoever_drives_it_first():
    """No separate handshake, because requiring one leaves the first request
    unprotected — the window a collision would slip through."""
    lock, _ = _lock()
    lock.require("alice")
    assert lock.holder == "alice"


def test_a_request_without_identity_is_refused():
    """An anonymous write cannot be attributed, so ownership cannot hold."""
    lock, _ = _lock()
    with pytest.raises(LockError, match="client_id"):
        lock.require("")
    with pytest.raises(LockError, match="client_id"):
        lock.require(None)


# --- leases, not mutexes -------------------------------------------------


def test_a_lease_expires_so_a_crashed_client_cannot_lock_the_instrument_forever():
    """The failure that matters more than the collision.

    A client killed mid-run must not leave the microscope unusable until
    someone restarts the server — that is a worse outage than what the lock
    prevents.
    """
    lock, clock = _lock(ttl=60.0)
    lock.acquire("alice")
    clock.advance(61.0)
    assert lock.holder is None
    lock.acquire("bob")  # must not raise
    assert lock.holder == "bob"


def test_activity_renews_the_lease_so_a_live_run_is_never_evicted():
    lock, clock = _lock(ttl=60.0)
    lock.acquire("alice")
    for _ in range(10):
        clock.advance(50.0)
        lock.require("alice")
    assert lock.holder == "alice"
    with pytest.raises(LockError):
        lock.acquire("bob")


def test_a_takeover_records_who_held_it_before():
    lock, clock = _lock(ttl=10.0)
    lock.acquire("alice")
    clock.advance(11.0)
    lock.acquire("bob")
    assert lock.status()["previous_holder"] == "alice"


def test_the_default_lease_is_long_enough_for_a_slow_acquisition():
    """A long-dwell EDS acquisition can leave the socket quiet for minutes;
    expiring under a legitimate holder would be worse than holding too long."""
    assert DEFAULT_TTL_S >= 300.0


# --- release -------------------------------------------------------------


def test_releasing_frees_the_instrument():
    lock, _ = _lock()
    lock.acquire("alice")
    lock.release("alice")
    assert lock.holder is None
    lock.acquire("bob")


def test_releasing_what_you_do_not_hold_is_an_error():
    """Otherwise any client could free someone else's run."""
    lock, _ = _lock()
    lock.acquire("alice")
    with pytest.raises(LockError, match="held by"):
        lock.release("bob")
    assert lock.holder == "alice"


def test_reacquiring_as_the_holder_renews_rather_than_failing():
    """A client that reconnects after a transport blip must not be locked out
    of its own run."""
    lock, clock = _lock(ttl=60.0)
    lock.acquire("alice")
    clock.advance(30.0)
    lock.acquire("alice")
    assert lock.status()["seconds_remaining"] == pytest.approx(60.0)


# --- dispatch integration ------------------------------------------------


def test_reads_are_allowed_without_ownership_but_writes_are_not():
    """A second client may look; it may not touch.

    Reads are harmless and useful — checking whether the instrument is free
    should not require seizing it.
    """
    from nimbus.servers.jeol.server import _READ_ONLY, _dispatch

    lock = RunLock()
    lock.acquire("alice")

    class _Stub:
        def get_stage_pos(self):
            return [0.0] * 5

        def move_stage_delta(self, *a, **k):
            raise AssertionError("bob must never reach the instrument")

    reply = _dispatch(_Stub(), {"type": "get_stage_pos", "client_id": "bob"}, lock)
    assert reply["reply_data"] == [0.0] * 5

    with pytest.raises(LockError):
        _dispatch(
            _Stub(), {"type": "move_stage_delta", "client_id": "bob", "dX": 1.0}, lock
        )

    assert "get_stage_pos" in _READ_ONLY
    assert "move_stage_delta" not in _READ_ONLY


def test_acquisitions_require_ownership_because_they_drive_the_beam():
    """An acquisition is not a read: it moves the beam and holds a detector."""
    from nimbus.servers.jeol.server import _READ_ONLY
    from nimbus.servers.tfs.themis_server import _READ_ONLY as TFS_READ_ONLY

    for op in ("acquire_haadf", "start_live_scan", "acquire_eds"):
        assert op not in _READ_ONLY
    for op in ("HAADF", "point_edx", "set_defocus", "screen_up"):
        assert op not in TFS_READ_ONLY


def test_both_servers_share_one_lock_implementation():
    """A lock duplicated per server is a lock that drifts, and this one has a
    safety edge."""
    from nimbus.servers.jeol.server import RunLock as JeolLock
    from nimbus.servers.tfs.themis_server import RunLock as TfsLock

    assert JeolLock is TfsLock is RunLock
