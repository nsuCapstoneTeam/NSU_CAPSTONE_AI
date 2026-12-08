"""짧은 DB 트랜잭션으로 Audio 처리 소유권과 결과를 함께 관리한다."""

import re

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from app.repository.audio_lifecycle_repository import lock_audio_lifecycle, audio_lifecycle_transaction

from app.repository.embedding_repository import (
    AudioEmbeddingRepository, EmbeddingConflict, EmbeddingSaveResult,
    generation_profile_sha256, validate_audio_revision, validate_music_id,
)


class ProcessingInProgress(EmbeddingConflict):
    """동일 입력의 현재 소유자가 추론 중이다."""


class AttemptNoLongerProcessing(EmbeddingConflict):
    """인수되었거나 이미 종료된 시도는 결과를 반영할 수 없다."""


@dataclass(frozen=True)
class ProcessingAttempt:
    id: UUID
    music_id: str
    audio_revision: int
    source_sha256: str
    profile_sha256: str


class AudioProcessingRepository:
    def __init__(self, embeddings=None):
        self.embeddings = embeddings if embeddings is not None else AudioEmbeddingRepository()

    def get_status(self, connection, music_id, audio_revision, profile_sha256):
        """단일 SELECT snapshot에서 정확한 identity의 현재 상태만 읽는다.

        기존 embedding은 attempt 이력 없이도 ready다. 이전 실패 이력을 현재
        결과에 섞지 않으며, 없는 identity에는 None을 반환한다.
        """
        validate_music_id(music_id)
        validate_audio_revision(audio_revision)
        if not isinstance(profile_sha256, str) or not re.fullmatch('[0-9a-f]{64}', profile_sha256):
            raise ValueError('invalid_generation_profile_sha256')
        row = connection.execute('''SELECT s.source_sha256, e.id,
                a.attempt_id, a.state, a.started_at, a.finished_at,
                a.failure_kind, a.failure_reason,
                g.deleted_through_revision
            FROM (SELECT %s::text AS music_id, %s::bigint AS audio_revision) requested
            LEFT JOIN ai_embeddings.audio_lifecycle g ON g.music_id=requested.music_id
            LEFT JOIN ai_embeddings.audio_sources s ON s.music_id=requested.music_id AND s.audio_revision=requested.audio_revision
            LEFT JOIN ai_embeddings.audio_embeddings e
              ON e.music_id = s.music_id AND e.audio_revision = s.audio_revision
             AND e.generation_profile_sha256 = %s
            LEFT JOIN LATERAL (
                SELECT attempt_id, state, started_at, finished_at, failure_kind, failure_reason
                FROM ai_embeddings.audio_processing_attempts
                WHERE music_id = s.music_id AND audio_revision = s.audio_revision
                  AND generation_profile_sha256 = %s
                ORDER BY (state = 'processing') DESC, started_at DESC, attempt_id DESC LIMIT 1
            ) a ON true
            WHERE requested.music_id = %s AND requested.audio_revision = %s''',
            (music_id, audio_revision, profile_sha256, profile_sha256, music_id, audio_revision)).fetchone()
        if row is not None and row[8] is not None and audio_revision <= row[8]:
            return AudioProcessingStatus(music_id, audio_revision, None, profile_sha256,
                                         'deleted', None, None, None, None, None)
        if row is None or (row[1] is None and row[2] is None):
            return None
        source, embedding_id, attempt_id, state, started, finished, kind, reason, _ = row
        if embedding_id is not None:
            # 하위 repository로 저장한 과거 결과에는 attempt가 없을 수 있다.
            if state != 'ready':
                attempt_id = started = finished = None
            return AudioProcessingStatus(music_id, audio_revision, source, profile_sha256,
                                         'ready', attempt_id, started, finished, None, None)
        if state == 'ready':
            raise EmbeddingConflict('ready_embedding_missing')
        # fail()에 잘못 기록된 원문 예외나 경로를 조회 결과로 전달하지 않는다.
        if reason is not None and reason not in (
            'audio_duration_below_minimum', 'audio_duration_above_maximum', 'audio_file_empty',
            'audio_source_changed', 'audio_embedding_failed', 'audio_decode_or_preprocessing_failed',
            'audio_generation_failed', 'audio_storage_failed', 'stale_takeover',
            # 등록 서비스가 기록하는 decode·서버 원인 세부 사유
            'vbr_mp3_without_header_decoded_short', 'decoded_length_below_frame_length',
            'audio_format_not_recognised', 'audio_file_malformed', 'audio_encoding_unsupported',
            'decoder_system_error', 'server_memory_exhausted', 'server_os_error',
        ):
            reason = 'unclassified_failure'
        return AudioProcessingStatus(music_id, audio_revision, source, profile_sha256,
                                     state, attempt_id, started, finished, kind, reason)

    def acquire(self, connection, music_id, audio_revision, source_sha256, profile, *, stale_before=None):
        validate_music_id(music_id)
        validate_audio_revision(audio_revision)
        with audio_lifecycle_transaction(connection):
            lock_audio_lifecycle(connection, music_id, audio_revision)
            return self._acquire_locked(connection, music_id, audio_revision, source_sha256, profile, stale_before=stale_before)

    def _acquire_locked(self, connection, music_id, audio_revision, source_sha256, profile, *, stale_before=None):
        """호출자가 이 트랜잭션을 commit한 뒤에만 반환된 소유권으로 추론한다."""
        validate_music_id(music_id)
        validate_audio_revision(audio_revision)
        if stale_before is not None and (
            not isinstance(stale_before, datetime) or stale_before.utcoffset() is None
        ):
            raise ValueError('stale_before_must_be_timezone_aware')
        if stale_before is not None and stale_before > connection.execute(
            'SELECT clock_timestamp()'
        ).fetchone()[0]:
            raise ValueError('stale_before_must_not_be_in_the_future')
        profile_sha = generation_profile_sha256(profile)
        identity = (music_id, audio_revision, profile_sha)
        connection.execute('''INSERT INTO ai_embeddings.audio_sources
            (music_id, audio_revision, source_sha256) VALUES (%s, %s, %s)
            ON CONFLICT DO NOTHING''', (music_id, audio_revision, source_sha256))
        # 같은 revision의 획득·완료는 source -> attempt 순서로 잠근다.
        source, = connection.execute('''SELECT source_sha256 FROM ai_embeddings.audio_sources
            WHERE music_id = %s AND audio_revision = %s FOR UPDATE''', identity[:2]).fetchone()
        if source != source_sha256:
            raise EmbeddingConflict('audio_revision_has_different_source')
        saved = self.embeddings.get(connection, *identity)
        if saved is not None:
            if saved['source_sha256'] != source or saved['generation_profile'] != profile:
                raise EmbeddingConflict('stored_embedding_identity_mismatch')
            return EmbeddingSaveResult(saved['id'], music_id, audio_revision, profile_sha,
                                       False, source, saved['dimension'])

        current = connection.execute('''SELECT attempt_id, started_at
            FROM ai_embeddings.audio_processing_attempts
            WHERE music_id = %s AND audio_revision = %s AND generation_profile_sha256 = %s
              AND state = 'processing' FOR UPDATE''', identity).fetchone()
        if current:
            if stale_before is None or current[1] > stale_before:
                raise ProcessingInProgress('audio_processing_in_progress')
            connection.execute('''UPDATE ai_embeddings.audio_processing_attempts
                SET state = 'failed', finished_at = clock_timestamp(), failure_reason = 'stale_takeover',
                    failure_kind = 'transient', stale_cutoff = %s WHERE attempt_id = %s''',
                               (stale_before, current[0]))
        attempt_id, = connection.execute('''INSERT INTO ai_embeddings.audio_processing_attempts
            (music_id, audio_revision, source_sha256, generation_profile_sha256, state)
            VALUES (%s, %s, %s, %s, 'processing') RETURNING attempt_id''',
            (music_id, audio_revision, source, profile_sha)).fetchone()
        return ProcessingAttempt(attempt_id, music_id, audio_revision, source, profile_sha)

    def complete(self, connection, attempt, result):
        """벡터 저장 실패 시 소유권 상태 전이도 함께 rollback된다."""
        with audio_lifecycle_transaction(connection):
            lock_audio_lifecycle(connection, attempt.music_id, attempt.audio_revision)
            connection.execute("SELECT 1 FROM ai_embeddings.audio_sources WHERE music_id=%s AND audio_revision=%s FOR UPDATE", (attempt.music_id, attempt.audio_revision))
            return self._complete_locked(connection, attempt, result)

    def _complete_locked(self, connection, attempt, result):
        updated = connection.execute('''UPDATE ai_embeddings.audio_processing_attempts
            SET state = 'ready', finished_at = clock_timestamp()
            WHERE attempt_id = %s AND music_id = %s AND audio_revision = %s
              AND source_sha256 = %s AND generation_profile_sha256 = %s AND state = 'processing'
            ''',
            (attempt.id, attempt.music_id, attempt.audio_revision, attempt.source_sha256, attempt.profile_sha256))
        if not updated.rowcount:
            raise AttemptNoLongerProcessing('attempt_no_longer_processing')
        if result.metadata.get('source_sha256') != attempt.source_sha256:
            raise EmbeddingConflict('audio_source_changed')
        saved = self.embeddings.save(connection, attempt.music_id, attempt.audio_revision, result)
        if saved.generation_profile_sha256 != attempt.profile_sha256:
            raise EmbeddingConflict('audio_generation_profile_changed')
        return saved

    def fail(self, connection, attempt, kind, reason):
        with audio_lifecycle_transaction(connection):
            lock_audio_lifecycle(connection, attempt.music_id, attempt.audio_revision)
            connection.execute("SELECT 1 FROM ai_embeddings.audio_sources WHERE music_id=%s AND audio_revision=%s FOR UPDATE", (attempt.music_id, attempt.audio_revision))
            return self._fail_locked(connection, attempt, kind, reason)

    def _fail_locked(self, connection, attempt, kind, reason):
        updated = connection.execute('''UPDATE ai_embeddings.audio_processing_attempts
            SET state = 'failed', finished_at = clock_timestamp(), failure_kind = %s, failure_reason = %s
            WHERE attempt_id = %s AND music_id = %s AND audio_revision = %s
              AND source_sha256 = %s AND generation_profile_sha256 = %s AND state = 'processing'
            ''', (kind, reason, attempt.id, attempt.music_id, attempt.audio_revision,
                  attempt.source_sha256, attempt.profile_sha256))
        if not updated.rowcount:
            raise AttemptNoLongerProcessing('attempt_no_longer_processing')

@dataclass(frozen=True)
class AudioProcessingStatus:
    music_id: str
    audio_revision: int
    source_sha256: str | None
    generation_profile_sha256: str
    state: str
    attempt_id: UUID | None
    started_at: datetime | None
    finished_at: datetime | None
    failure_kind: str | None
    failure_reason: str | None
