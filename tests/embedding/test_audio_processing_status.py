"""정확한 identity의 상태 조회와 읽기 전용 단일 statement 계약을 검증한다."""
from dataclasses import asdict
from unittest.mock import Mock

import pytest

from app.repository.audio_processing_repository import AudioProcessingRepository


@pytest.mark.parametrize('revision', [0, True, '1', 1.5, 2**63])
def test_invalid_revision_never_queries(revision):
    conn = Mock()
    with pytest.raises(ValueError):
        AudioProcessingRepository().get_status(conn, 'music', revision, 'a' * 64)
    conn.execute.assert_not_called()


@pytest.mark.parametrize('profile', [None, 'a', 'A' * 64, 'x' * 64])
def test_invalid_profile_never_queries(profile):
    conn = Mock()
    with pytest.raises(ValueError, match='invalid_generation_profile'):
        AudioProcessingRepository().get_status(conn, 'music', 1, profile)
    conn.execute.assert_not_called()


def test_one_select_returns_only_allowlisted_fields():
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = ('b' * 64, 'embedding', None, None, None, None, None, None, None)
    value = AudioProcessingRepository().get_status(conn, 'music', 1, 'a' * 64)
    assert value.state == 'ready' and value.attempt_id is None
    conn.execute.assert_called_once()
    statement, params = conn.execute.call_args.args
    assert statement.startswith('SELECT') and 'FOR UPDATE' not in statement
    assert params == ('music', 1, 'a' * 64, 'a' * 64, 'music', 1)
    assert set(asdict(value)) == {'music_id', 'audio_revision', 'source_sha256',
        'generation_profile_sha256', 'state', 'attempt_id', 'started_at', 'finished_at',
        'failure_kind', 'failure_reason'}
