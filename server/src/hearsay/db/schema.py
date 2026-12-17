"""The metadata store's tables (design.md §7.2), as numbered migrations.

`PRAGMA user_version` records how many migrations a database has had. Each migration runs in
its own transaction with the version bump, so a failed one leaves the database as it was.
Never edit a migration that has shipped: append a new one. Tables that later phases need
(items and entities) arrive as their own migrations then.
"""

import sqlite3

# Times are ISO 8601 UTC text (`hearsay.db.now()`); JSON columns hold JSON text.
MIGRATIONS: tuple[str, ...] = (
    # 1: Phases 1 and 2 core: feeds, episodes, the task queue, transcripts, playback, sessions.
    """
    CREATE TABLE feeds (
        id INTEGER PRIMARY KEY,
        url TEXT NOT NULL UNIQUE,
        title TEXT,
        author TEXT,
        description TEXT,
        link TEXT,
        image TEXT,
        language TEXT,
        etag TEXT,
        last_modified TEXT,
        last_polled_at TEXT,
        poll_interval_min INTEGER,
        policy TEXT NOT NULL DEFAULT 'auto' CHECK (policy IN ('auto', 'manual')),
        backfill_n INTEGER NOT NULL DEFAULT 10,
        diarize INTEGER NOT NULL DEFAULT 1,
        language_override TEXT,
        speaker_map TEXT NOT NULL DEFAULT '{}',
        trust_feed_transcript INTEGER NOT NULL DEFAULT 0,
        default_speed REAL,
        audio_keep_days INTEGER DEFAULT 30,
        error TEXT,
        created_at TEXT NOT NULL
    );

    CREATE TABLE episodes (
        id INTEGER PRIMARY KEY,
        feed_id INTEGER NOT NULL REFERENCES feeds (id) ON DELETE CASCADE,
        guid TEXT NOT NULL,
        title TEXT,
        description TEXT,
        link TEXT,
        published_at TEXT,
        enclosure_url TEXT NOT NULL,
        enclosure_type TEXT,
        enclosure_length INTEGER,
        duration_s REAL,
        audio_sha256 TEXT,
        audio_path TEXT,
        audio_size INTEGER,
        chapters TEXT,
        feed_transcript_url TEXT,
        image TEXT,
        state TEXT NOT NULL DEFAULT 'discovered',
        error TEXT,
        created_at TEXT NOT NULL,
        UNIQUE (feed_id, guid)
    );
    CREATE INDEX episodes_feed_published ON episodes (feed_id, published_at DESC);

    CREATE TABLE sessions (
        id INTEGER PRIMARY KEY,
        gpu TEXT NOT NULL,
        started_at TEXT NOT NULL,
        ready_at TEXT,
        ended_at TEXT,
        end_reason TEXT,
        unit_rate REAL,
        audio_minutes_processed REAL NOT NULL DEFAULT 0
    );

    CREATE TABLE tasks (
        id INTEGER PRIMARY KEY,
        episode_id INTEGER NOT NULL REFERENCES episodes (id) ON DELETE CASCADE,
        stage TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending'
            CHECK (status IN ('pending', 'running', 'done', 'error')),
        priority INTEGER NOT NULL DEFAULT 0,
        attempts INTEGER NOT NULL DEFAULT 0,
        not_before TEXT,
        last_error TEXT,
        input_ref TEXT,
        session_id INTEGER REFERENCES sessions (id),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    -- At most one unfinished task per episode and stage.
    CREATE UNIQUE INDEX tasks_open ON tasks (episode_id, stage) WHERE status != 'done';
    CREATE INDEX tasks_runnable ON tasks (stage, status, priority DESC, created_at);

    CREATE TABLE transcripts (
        id INTEGER PRIMARY KEY,
        episode_id INTEGER NOT NULL REFERENCES episodes (id) ON DELETE CASCADE,
        version INTEGER NOT NULL,
        engine TEXT NOT NULL,
        language TEXT,
        path TEXT NOT NULL,
        word_count INTEGER,
        created_at TEXT NOT NULL,
        is_current INTEGER NOT NULL DEFAULT 0,
        UNIQUE (episode_id, version)
    );
    CREATE UNIQUE INDEX transcripts_current ON transcripts (episode_id) WHERE is_current;

    -- An integer rowid, so the FTS5 index (M3.1) can use this as its external content.
    CREATE TABLE segments (
        id INTEGER PRIMARY KEY,
        transcript_id INTEGER NOT NULL REFERENCES transcripts (id) ON DELETE CASCADE,
        i INTEGER NOT NULL,
        start REAL NOT NULL,
        "end" REAL NOT NULL,
        speaker TEXT,
        text TEXT NOT NULL,
        UNIQUE (transcript_id, i)
    );

    CREATE TABLE speakers (
        transcript_id INTEGER NOT NULL REFERENCES transcripts (id) ON DELETE CASCADE,
        label TEXT NOT NULL,
        name TEXT,
        guessed INTEGER NOT NULL DEFAULT 1,
        PRIMARY KEY (transcript_id, label)
    );

    CREATE TABLE playback (
        episode_id INTEGER PRIMARY KEY REFERENCES episodes (id) ON DELETE CASCADE,
        position_s REAL NOT NULL DEFAULT 0,
        speed REAL,
        finished INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL
    );

    CREATE TABLE queue (
        episode_id INTEGER PRIMARY KEY REFERENCES episodes (id) ON DELETE CASCADE,
        position INTEGER NOT NULL
    );

    CREATE TABLE settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """,
    # 2: M1.2 feeds: poll scheduling, Podcasting 2.0 fields, and the image cache.
    """
    -- When the poller next fetches the feed (NULL: now), and the first time a poll succeeded
    -- (NULL: never, so the next success applies the backfill instead of treating every
    -- episode as new).
    ALTER TABLE feeds ADD COLUMN next_poll_at TEXT;
    ALTER TABLE feeds ADD COLUMN first_polled_at TEXT;
    ALTER TABLE feeds ADD COLUMN podcast_guid TEXT;
    CREATE INDEX feeds_next_poll ON feeds (next_poll_at);

    ALTER TABLE episodes ADD COLUMN chapters_url TEXT;
    ALTER TABLE episodes ADD COLUMN feed_transcript_type TEXT;
    ALTER TABLE episodes ADD COLUMN persons TEXT;  -- JSON [{name, role, href}]

    -- Remote artwork by its URL. `sha256` names the cached files
    -- (images/<sha256>-{512,128}.webp); NULL with `error` set when the fetch failed.
    CREATE TABLE images (
        url TEXT PRIMARY KEY,
        sha256 TEXT,
        fetched_at TEXT NOT NULL,
        error TEXT
    );
    """,
    # 3: M1.3 downloads: where the stored audio came from, and how often its bytes changed.
    """
    -- The URL the audio finally came from (after redirects) and its Content-Type.
    ALTER TABLE episodes ADD COLUMN audio_url TEXT;
    ALTER TABLE episodes ADD COLUMN audio_type TEXT;
    -- Times a download of this episode gave different bytes than the one before (a sign of
    -- dynamic ad insertion, design.md §4).
    ALTER TABLE episodes ADD COLUMN audio_changes INTEGER NOT NULL DEFAULT 0;
    """,
    # 4: M2.2 transcription: session states, and the episodes downloaded before the prepare
    # stage existed queued for it (at most at new-episode priority, so none is pulled into
    # a Transcribe-now session).
    """
    -- starting, ready, stopping, ended. `end_reason` says why it ended; `error` is set when a
    -- failure ended it.
    ALTER TABLE sessions ADD COLUMN state TEXT NOT NULL DEFAULT 'ended';
    ALTER TABLE sessions ADD COLUMN error TEXT;

    INSERT INTO tasks (episode_id, stage, priority, created_at, updated_at)
    SELECT e.id, 'prepare', min(t.priority, 10),
        strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now'), strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')
    FROM episodes e
    JOIN tasks t ON t.episode_id = e.id AND t.stage = 'download' AND t.status = 'done'
    WHERE e.audio_path IS NOT NULL
        AND NOT EXISTS (SELECT 1 FROM tasks p WHERE p.episode_id = e.id AND p.stage != 'download')
        AND NOT EXISTS (SELECT 1 FROM transcripts r WHERE r.episode_id = e.id);
    """,
    # 5: M2.4 scheduling: what each transcription took on which GPU (the measured real-time
    # factor, design.md §8.4), and what started each session.
    """
    ALTER TABLE transcripts ADD COLUMN duration_s REAL;
    ALTER TABLE transcripts ADD COLUMN gpu TEXT;
    -- From the worker starting the job to its result: GPU time, without upload or queueing.
    ALTER TABLE transcripts ADD COLUMN gpu_seconds REAL;

    -- now (Transcribe now on an episode), manual (on the Session sheet), backlog, waited.
    ALTER TABLE sessions ADD COLUMN started_by TEXT;
    """,
    # 6: M3.1 keyword search: an FTS5 index over the current transcripts' segments (design.md
    # §7.2, §8.1), filled from the transcripts already stored. Episodes with one are searchable.
    """
    -- Its content is the current versions' segments: only those are searched (§7.2).
    CREATE VIEW current_segments AS
    SELECT s.id, s.text FROM segments s JOIN transcripts r ON r.id = s.transcript_id
    WHERE r.is_current;
    CREATE VIRTUAL TABLE segments_fts USING fts5 (
        text,
        content = 'current_segments',
        content_rowid = 'id',
        tokenize = 'porter unicode61 remove_diacritics 2',
        prefix = '2 3'  -- short prefixes (`ca*`) would otherwise merge thousands of terms
    );
    INSERT INTO segments_fts (segments_fts) VALUES ('rebuild');

    -- The index follows `is_current` wherever it changes. An external-content index is told
    -- each row's old text to forget it, and must never be told about a row it doesn't hold.
    CREATE TRIGGER segments_fts_insert AFTER INSERT ON segments
    WHEN (SELECT is_current FROM transcripts WHERE id = new.transcript_id)
    BEGIN
        INSERT INTO segments_fts (rowid, text) VALUES (new.id, new.text);
    END;
    -- A cascade from an episode removes the transcript before its segments, so this one only
    -- covers deleting a current transcript's segments directly; the next covers the cascade.
    CREATE TRIGGER segments_fts_delete BEFORE DELETE ON segments
    WHEN (SELECT is_current FROM transcripts WHERE id = old.transcript_id)
    BEGIN
        INSERT INTO segments_fts (segments_fts, rowid, text) VALUES ('delete', old.id, old.text);
    END;
    CREATE TRIGGER transcripts_fts_delete BEFORE DELETE ON transcripts
    WHEN old.is_current
    BEGIN
        INSERT INTO segments_fts (segments_fts, rowid, text)
        SELECT 'delete', id, text FROM segments WHERE transcript_id = old.id;
    END;
    CREATE TRIGGER transcripts_fts_switch AFTER UPDATE OF is_current ON transcripts
    WHEN old.is_current != new.is_current
    BEGIN
        INSERT INTO segments_fts (segments_fts, rowid, text)
        SELECT 'delete', id, text FROM segments WHERE transcript_id = new.id AND old.is_current;
        INSERT INTO segments_fts (rowid, text)
        SELECT id, text FROM segments WHERE transcript_id = new.id AND new.is_current;
    END;

    UPDATE episodes SET state = 'indexed'
    WHERE state = 'transcribed'
        AND EXISTS (SELECT 1 FROM transcripts r WHERE r.episode_id = episodes.id AND r.is_current);
    """,
    # 7: M3.2 semantic search: chunks of the current transcripts and their embeddings (design.md
    # §5.2, §7.2), searched in memory (hearsay.search.vectors). The index stage makes them, in
    # the background for the transcripts already stored; until then those episodes are
    # transcribed, not yet searchable.
    """
    -- 45-60 s of a current transcript (segments `first`..`last`), as the embedder read it,
    -- and its embedding: float32, unit length, from `model` (id@revision). A transcript that
    -- stops being current loses its chunks; the index stage makes the new one's.
    CREATE TABLE chunks (
        id INTEGER PRIMARY KEY,
        transcript_id INTEGER NOT NULL REFERENCES transcripts (id) ON DELETE CASCADE,
        first INTEGER NOT NULL,
        last INTEGER NOT NULL,
        start REAL NOT NULL,
        "end" REAL NOT NULL,
        text TEXT NOT NULL,
        model TEXT NOT NULL,
        embedding BLOB NOT NULL
    );
    CREATE INDEX chunks_transcript ON chunks (transcript_id, model);
    -- What semantic search loads, model by model (hearsay.search.vectors).
    CREATE INDEX chunks_model ON chunks (model, id);

    CREATE TRIGGER transcripts_chunks_switch AFTER UPDATE OF is_current ON transcripts
    WHEN old.is_current AND NOT new.is_current
    BEGIN
        DELETE FROM chunks WHERE transcript_id = new.id;
    END;

    UPDATE episodes SET state = 'transcribed' WHERE state = 'indexed';
    """,
    # 8: M4.1 extraction: what the LLM found in each transcript (design.md §6, §7.2), and which
    # prompt and model each transcript was last scanned with, kind by kind. The `extract:<kind>`
    # stage queues itself in the background for the transcripts already stored. Entities (and
    # items' links to them) come with M4.2.
    """
    -- One mention. `data` is the kind's own fields (JSON); `key` is its normalized name (a
    -- book's title), for matching mentions across re-runs; `t` is the start of the segment
    -- holding `quote`, valid on its own transcript only.
    CREATE TABLE items (
        id INTEGER PRIMARY KEY,
        episode_id INTEGER NOT NULL REFERENCES episodes (id) ON DELETE CASCADE,
        transcript_id INTEGER NOT NULL REFERENCES transcripts (id) ON DELETE CASCADE,
        kind TEXT NOT NULL,
        key TEXT NOT NULL,
        data TEXT NOT NULL,
        t REAL NOT NULL,
        quote TEXT NOT NULL,
        prompt_version INTEGER NOT NULL,
        model TEXT NOT NULL,
        hidden INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    );
    CREATE INDEX items_transcript ON items (transcript_id, kind, t);
    CREATE INDEX items_episode ON items (episode_id);

    -- A transcript scanned for a kind (with or without finding any), by which prompt version
    -- and model: a newer prompt or another model queues the scan again.
    CREATE TABLE extractions (
        transcript_id INTEGER NOT NULL REFERENCES transcripts (id) ON DELETE CASCADE,
        kind TEXT NOT NULL,
        prompt_version INTEGER NOT NULL,
        model TEXT NOT NULL,
        items INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (transcript_id, kind)
    );
    """,
    # 9: M4.2 books: the things mentions are of (design.md §6.2, §7.2), rolled up across
    # episodes. Each normalized name points at an entity; a book looked up on Open Library
    # becomes its work, and names that turn out to be the same work share one entity. Items
    # stored before this are linked at start (hearsay.extract.resolve).
    """
    -- A book (or, later, a film or a person). `state`: 'pending' until looked up, then
    -- 'resolved' (an Open Library work: `ref` is its key, "/works/OL123W") or 'unresolved'
    -- (`candidates`, JSON, are what Open Library offered instead). `image` is the cached cover.
    CREATE TABLE entities (
        id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'pending',
        title TEXT NOT NULL,
        author TEXT,
        ref TEXT,
        year INTEGER,
        cover INTEGER,
        image TEXT,
        candidates TEXT,
        attempts INTEGER NOT NULL DEFAULT 0,
        retry_at TEXT,
        last_error TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE UNIQUE INDEX entities_ref ON entities (kind, ref) WHERE ref IS NOT NULL;
    CREATE INDEX entities_state ON entities (kind, state, retry_at);

    -- What a normalized name (an item's `key`) is a mention of; the lookup is done once per
    -- name, and a name you linked by hand stays linked.
    CREATE TABLE entity_names (
        kind TEXT NOT NULL,
        key TEXT NOT NULL,
        entity_id INTEGER NOT NULL REFERENCES entities (id) ON DELETE CASCADE,
        PRIMARY KEY (kind, key)
    );
    CREATE INDEX entity_names_entity ON entity_names (entity_id);

    -- `linked`: you chose this mention's entity, apart from its name's.
    ALTER TABLE items ADD COLUMN entity_id INTEGER REFERENCES entities (id) ON DELETE SET NULL;
    ALTER TABLE items ADD COLUMN linked INTEGER NOT NULL DEFAULT 0;
    CREATE INDEX items_entity ON items (entity_id);
    """,
    # 10: M5.1 more kinds: films and the like, people, links. They have nothing to be looked up
    # in, so their entities are 'named' (known by name only) from the start. The people a feed
    # credits on an episode (`podcast:person`) are rolled up with the people mentions name, by
    # the same key; they are filled in from `episodes.persons` at start.
    """
    -- A film's type ('film', 'show', 'podcast', 'article', 'paper'), as first mentioned.
    ALTER TABLE entities ADD COLUMN type TEXT;

    -- A person the feed credits on an episode: its role as the feed says it ('host',
    -- 'guest', ...), and their page.
    CREATE TABLE credits (
        episode_id INTEGER NOT NULL REFERENCES episodes (id) ON DELETE CASCADE,
        entity_id INTEGER NOT NULL REFERENCES entities (id) ON DELETE CASCADE,
        role TEXT,
        href TEXT,
        PRIMARY KEY (episode_id, entity_id)
    );
    CREATE INDEX credits_entity ON credits (entity_id);
    """,
    # 11: M6.2 Web Push: the devices subscribed, the shows whose new transcripts are announced,
    # and how long a show has failed to update (it's announced once, after a day).
    """
    CREATE TABLE push_subscriptions (
        endpoint TEXT PRIMARY KEY,
        keys TEXT NOT NULL,  -- JSON {p256dh, auth}
        created_at TEXT NOT NULL
    );

    ALTER TABLE feeds ADD COLUMN notify INTEGER NOT NULL DEFAULT 0;
    -- When the polls that are failing began (NULL: the last one worked), and whether that
    -- was announced.
    ALTER TABLE feeds ADD COLUMN failing_since TEXT;
    ALTER TABLE feeds ADD COLUMN failure_announced INTEGER NOT NULL DEFAULT 0;
    """,
    # 12: M6.5 folder shows: a show can be a folder of audio files on this machine, scanned in
    # place of a feed, and a show's episodes can be listed by name (a series, in order).
    """
    ALTER TABLE feeds ADD COLUMN source TEXT NOT NULL DEFAULT 'rss'
        CHECK (source IN ('rss', 'folder'));
    ALTER TABLE feeds ADD COLUMN episode_order TEXT NOT NULL DEFAULT 'date'
        CHECK (episode_order IN ('date', 'name'));

    -- Name order: disc and track tags, then the file's path, digits padded (folder shows).
    ALTER TABLE episodes ADD COLUMN sort_key TEXT;
    -- A folder show's file as "<size>:<mtime_ns>": when last scanned (an unchanged file isn't
    -- probed again), and when copied into the store (the file can stand in for the copy).
    ALTER TABLE episodes ADD COLUMN file_stat TEXT;
    ALTER TABLE episodes ADD COLUMN copied_stat TEXT;
    """,
)

SCHEMA_VERSION = len(MIGRATIONS)


def schema_version(conn: sqlite3.Connection) -> int:
    version: int = conn.execute("PRAGMA user_version").fetchone()[0]
    return version


def migrate(conn: sqlite3.Connection) -> int:
    """Apply the migrations `conn`'s database hasn't had. Returns the resulting version.

    `conn` must be in autocommit mode (`isolation_level=None`), so each migration's own
    BEGIN/COMMIT is the only transaction.
    """
    current = schema_version(conn)
    if current > SCHEMA_VERSION:
        msg = (
            f"Database schema version {current} is newer than this code knows "
            f"({SCHEMA_VERSION}). Update Hearsay before opening it."
        )
        raise RuntimeError(msg)
    for version, sql in enumerate(MIGRATIONS[current:], start=current + 1):
        # executescript would commit between statements; run it inside one explicit transaction.
        try:
            conn.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version = {version};\nCOMMIT;")
        except sqlite3.Error:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    return schema_version(conn)
