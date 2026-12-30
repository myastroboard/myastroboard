"""Tests for utils.striped_locks: one lock per key, out of a fixed set."""

from utils.striped_locks import StripedLocks


def test_the_same_key_always_gives_the_same_lock():
    locks = StripedLocks(8)
    assert locks(('a', 1)) is locks(('a', 1))


def test_any_number_of_keys_share_a_fixed_set_of_locks():
    """Nothing is kept per key, so asking for many keys costs no memory."""
    locks = StripedLocks(8)
    assert len({id(locks(index)) for index in range(1000)}) == 8


def test_different_keys_can_be_held_at_the_same_time():
    locks = StripedLocks(8)
    with locks(1):
        assert locks(2).acquire(blocking=False)
        locks(2).release()
        assert not locks(1).acquire(blocking=False)
