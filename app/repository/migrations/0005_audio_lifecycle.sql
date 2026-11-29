CREATE TABLE ai_embeddings.audio_lifecycle (
    music_id text PRIMARY KEY CHECK (length(btrim(music_id)) BETWEEN 1 AND 200),
    deleted_through_revision bigint CHECK (deleted_through_revision >= 1),
    deleted_at timestamptz,
    CHECK ((deleted_through_revision IS NULL) = (deleted_at IS NULL))
);
