"""Serialize Audio writers per music and retain monotonic deletion boundaries."""

from contextlib import contextmanager


@contextmanager
def audio_lifecycle_transaction(connection):
    """Keep all writer changes inside a savepoint without committing the caller."""
    connection.execute("SAVEPOINT audio_lifecycle_operation")
    try:
        yield
    except Exception:
        connection.execute("ROLLBACK TO SAVEPOINT audio_lifecycle_operation")
        connection.execute("RELEASE SAVEPOINT audio_lifecycle_operation")
        raise
    else:
        connection.execute("RELEASE SAVEPOINT audio_lifecycle_operation")


class AudioDeleted(ValueError):
    """The revision is logically deleted and cannot change processing state."""


def lock_audio_lifecycle(connection, music_id, audio_revision=None):
    connection.execute(
        "INSERT INTO ai_embeddings.audio_lifecycle (music_id) VALUES (%s) ON CONFLICT DO NOTHING",
        (music_id,),
    )
    boundary, = connection.execute(
        "SELECT deleted_through_revision FROM ai_embeddings.audio_lifecycle WHERE music_id=%s FOR UPDATE",
        (music_id,),
    ).fetchone()
    if audio_revision is not None and boundary is not None and audio_revision <= boundary:
        raise AudioDeleted('audio_revision_deleted')
    return boundary


class AudioLifecycleRepository:
    def delete_through(self, connection, music_id, audio_revision):
        from app.repository.embedding_repository import validate_music_id, validate_audio_revision
        validate_music_id(music_id)
        validate_audio_revision(audio_revision)
        with audio_lifecycle_transaction(connection):
            boundary = lock_audio_lifecycle(connection, music_id)
            if boundary is None or audio_revision > boundary:
                connection.execute(
                    "UPDATE ai_embeddings.audio_lifecycle "
                    "SET deleted_through_revision=%s, deleted_at=clock_timestamp() WHERE music_id=%s",
                    (audio_revision, music_id),
                )
            return connection.execute(
                "SELECT deleted_through_revision, deleted_at FROM ai_embeddings.audio_lifecycle WHERE music_id=%s",
                (music_id,),
            ).fetchone()
