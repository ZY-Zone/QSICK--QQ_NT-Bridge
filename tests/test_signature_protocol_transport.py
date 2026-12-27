"""Signature transport SSO frame/matching tests."""

from __future__ import annotations

from types import SimpleNamespace

from qsick.signature.protocol.transport import QqTransport


def test_unmatched_push_sequences_are_deduplicated() -> None:
    transport = QqTransport()
    response = SimpleNamespace(sequence=41, command="trpc.push", response=b"")
    transport._enqueue_push(response)
    transport._enqueue_push(response)
    assert transport.events.qsize() == 1
    assert transport.events.get_nowait().sequence == 41


def test_push_sequence_cache_is_bounded() -> None:
    transport = QqTransport()
    for sequence in range(2048):
        assert transport._is_duplicate_push(sequence) is False
    assert transport._is_duplicate_push(0) is True
    assert transport._is_duplicate_push(2048) is False
    assert transport._is_duplicate_push(0) is False
    assert transport._is_duplicate_push(2048) is True
