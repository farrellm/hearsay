"""The metadata store's connection and queries.

Single-user and low volume: one connection, used from the event loop thread. Queries are
added here by the milestones that need them.
"""

import contextlib
import json
import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Unpack, cast

from hearsay.db.rows import (
    ChunkFields,
    ChunkHit,
    ChunkSegment,
    CreditRow,
    EntityRow,
    EntitySummary,
    EpisodeDetail,
    EpisodeFields,
    EpisodeRow,
    EpisodeSummary,
    EpisodeUpdate,
    ExpiredAudio,
    FailingFeed,
    FeedRow,
    FeedSummary,
    FeedUpdate,
    HitDetail,
    HitEpisode,
    ImageRow,
    ItemFields,
    ItemRow,
    MentionRow,
    NewTranscript,
    PersonRow,
    PlaybackRow,
    Policy,
    PushSubscriptionRow,
    QueueItem,
    SearchFilters,
    SegmentFields,
    SessionRow,
    SessionUpdate,
    Sort,
    SpeakerRow,
    TaskRow,
    TranscribedRow,
    TranscriptRow,
    Work,
    WorkRow,
)
from hearsay.db.schema import migrate, schema_version
from hearsay.names import person_key

# The priority of an episode in Up Next (hearsay.tasks.Priority.UP_NEXT): its tasks run at
# least this high while it's there, and drop back when it leaves (design.md §5.3).
UP_NEXT_PRIORITY = 20
# Two mentions of the same thing this close together are one mention (design.md §6.2).
SAME_MENTION_S = 60.0
# The kinds whose entities are looked up somewhere (books, on Open Library): they start
# 'pending'. Every other kind's are 'named' from the start.
LOOKED_UP = frozenset({"book"})
# Kinds that describe the episode itself rather than name something in it (design.md §6.1):
# not mentions, so never rolled up into entities or listed with the mentions.
ABOUT_EPISODE = frozenset({"ad_segment", "summary"})


# A show's episodes in its order (`e` and its feed `f`): newest first, or by name, first to
# last (design.md §4.1). A feed's episodes have no sort key, so by name is by title there.
EPISODE_ORDER = """
    CASE WHEN f.episode_order = 'name' THEN e.sort_key IS NULL END,
    CASE WHEN f.episode_order = 'name' THEN coalesce(e.sort_key, lower(e.title)) END,
    e.published_at DESC, e.id DESC
"""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


class Database:
    def __init__(self, path: Path | str) -> None:
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA busy_timeout = 5000")
        migrate(self.conn)

    def close(self) -> None:
        self.conn.close()

    @property
    def schema_version(self) -> int:
        return schema_version(self.conn)

    @contextlib.contextmanager
    def transaction(self) -> Iterator[None]:
        """Several statements as one atomic change (the connection autocommits otherwise)."""
        with self.conn:
            self.conn.execute("BEGIN")
            yield

    def _update(self, table: str, id_: int, fields: Mapping[str, Any]) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(f"UPDATE {table} SET {cols} WHERE id = ?", [*fields.values(), id_])  # noqa: S608

    # -- feeds -----------------------------------------------------------------------------

    def feed(self, id_: int) -> FeedRow | None:
        row = self.conn.execute("SELECT * FROM feeds WHERE id = ?", [id_]).fetchone()
        return _feed(row)

    def feed_by_url(self, url: str) -> FeedRow | None:
        row = self.conn.execute("SELECT * FROM feeds WHERE url = ?", [url]).fetchone()
        return _feed(row)

    def insert_feed(
        self, url: str, title: str | None = None, policy: Policy = "auto", backfill_n: int = 10
    ) -> int:
        cur = self.conn.execute(
            "INSERT INTO feeds (url, title, policy, backfill_n, created_at) VALUES (?, ?, ?, ?, ?)",
            [url, title, policy, backfill_n, now()],
        )
        assert cur.lastrowid is not None
        return cur.lastrowid

    def update_feed(self, id_: int, **fields: Unpack[FeedUpdate]) -> None:
        self._update("feeds", id_, fields)

    def delete_feed(self, id_: int) -> None:
        self.conn.execute("DELETE FROM feeds WHERE id = ?", [id_])

    def feeds_due(self, at: str) -> list[int]:
        rows = self.conn.execute(
            "SELECT id FROM feeds WHERE next_poll_at IS NULL OR next_poll_at <= ?"
            " ORDER BY next_poll_at IS NOT NULL, next_poll_at",
            [at],
        )
        return [r[0] for r in rows]

    def feeds(self) -> list[FeedSummary]:
        """Every show, newest episode first (ui.md §4.2)."""
        rows = self.conn.execute(
            """
            SELECT f.id, f.url, f.title, f.author, i.sha256 AS artwork, f.policy, f.source,
                f.error,
                (SELECT count(*) FROM episodes e WHERE e.feed_id = f.id) AS episode_count,
                (SELECT count(*) FROM episodes e
                    LEFT JOIN playback p ON p.episode_id = e.id
                    WHERE e.feed_id = f.id AND NOT coalesce(p.finished, 0)
                    AND (e.created_at > f.first_polled_at
                         OR EXISTS (SELECT 1 FROM tasks t WHERE t.episode_id = e.id))
                ) AS unplayed,
                n.title AS newest_title, n.published_at AS newest_published_at
            FROM feeds f
            LEFT JOIN images i ON i.url = f.image
            LEFT JOIN episodes n ON n.id = (
                SELECT id FROM episodes WHERE feed_id = f.id
                ORDER BY published_at DESC, id DESC LIMIT 1)
            ORDER BY n.published_at IS NULL, n.published_at DESC, f.title COLLATE NOCASE
            """
        )
        return _rows(rows, FeedSummary)

    def feed_failed(self, id_: int, error: str, at: str) -> None:
        """A poll failed: the first of a run starts the clock on it."""
        self.conn.execute(
            "UPDATE feeds SET error = ?, failing_since = coalesce(failing_since, ?) WHERE id = ?",
            [error, at, id_],
        )

    def feed_polled(self, id_: int) -> None:
        """A poll worked: whatever was failing is over (and may be announced again)."""
        self.conn.execute(
            "UPDATE feeds SET error = NULL, failing_since = NULL, failure_announced = 0"
            " WHERE id = ?",
            [id_],
        )

    def failing_feeds(self, since: str) -> list[FailingFeed]:
        """Shows failing since before `since` that haven't been announced."""
        rows = self.conn.execute(
            "SELECT id, title, url, error, failing_since FROM feeds"
            " WHERE failing_since <= ? AND NOT failure_announced ORDER BY failing_since, id",
            [since],
        )
        return _rows(rows, FailingFeed)

    def failures_announced(self, ids: Iterable[int]) -> None:
        self.conn.executemany(
            "UPDATE feeds SET failure_announced = 1 WHERE id = ?", [[i] for i in ids]
        )

    def newest_published_at(self, feed_id: int) -> str | None:
        row = self.conn.execute(
            "SELECT max(published_at) FROM episodes WHERE feed_id = ?", [feed_id]
        ).fetchone()
        value: str | None = row[0]
        return value

    # -- episodes --------------------------------------------------------------------------

    def upsert_episode(self, feed_id: int, ep: EpisodeFields) -> tuple[int, bool, bool]:
        """Insert or refresh an episode by its guid. Returns its id, whether it is new, and
        whether its enclosure moved after its audio was downloaded.

        A changed enclosure URL keeps the episode's identity, and its downloaded audio
        (design.md §4). The feed's duration is replaced only until the file has been probed.
        """
        values = {**ep, "persons": json.dumps(ep["persons"]) if ep["persons"] else None}
        row = self.conn.execute(
            "SELECT id, enclosure_url, audio_sha256, chapters_url, persons FROM episodes"
            " WHERE feed_id = ? AND guid = ?",
            [feed_id, ep["guid"]],
        ).fetchone()
        if row is None:
            cols = ", ".join(values)
            marks = ", ".join("?" for _ in values)
            cur = self.conn.execute(
                f"INSERT INTO episodes (feed_id, {cols}, created_at) VALUES (?, {marks}, ?)",  # noqa: S608
                [feed_id, *values.values(), now()],
            )
            assert cur.lastrowid is not None
            self.credit(cur.lastrowid, ep["persons"])
            return cur.lastrowid, True, False
        id_: int = row[0]
        if row["persons"] != values["persons"]:
            self.credit(id_, ep["persons"])
        moved = row["audio_sha256"] is not None and row["enclosure_url"] != ep["enclosure_url"]
        del values["guid"]
        if row["chapters_url"] != ep["chapters_url"]:
            values["chapters"] = None  # fetched again from the new link when next opened
        duration = values.pop("duration_s")
        self._update("episodes", id_, values)
        self.conn.execute(
            "UPDATE episodes SET duration_s = ? WHERE id = ? AND audio_sha256 IS NULL",
            [duration, id_],
        )
        return id_, False, moved

    def first_episodes(self, feed_id: int, n: int) -> list[int]:
        """The first `n` episodes in the show's order: the newest, or the first by name."""
        rows = self.conn.execute(
            f"SELECT e.id FROM episodes e JOIN feeds f ON f.id = e.feed_id WHERE e.feed_id = ?"  # noqa: S608
            f" ORDER BY {EPISODE_ORDER} LIMIT ?",
            [feed_id, n],
        )
        return [r[0] for r in rows]

    def folder_files(self, feed_id: int) -> dict[str, tuple[int, str | None]]:
        """A folder show's episodes by guid (the file's path in the folder): each one's id and
        its file's `file_stat` when last scanned."""
        rows = self.conn.execute(
            "SELECT guid, id, file_stat FROM episodes WHERE feed_id = ?", [feed_id]
        )
        return {r["guid"]: (r["id"], r["file_stat"]) for r in rows}

    def episode(self, id_: int) -> EpisodeRow | None:
        row = self.conn.execute(
            "SELECT e.id, e.feed_id, e.title, e.enclosure_url, e.enclosure_type, e.duration_s,"
            " e.audio_sha256, e.audio_path, e.audio_size, e.audio_url, e.audio_type,"
            " e.audio_changes, e.state, e.error, f.source, e.copied_stat"
            " FROM episodes e JOIN feeds f ON f.id = e.feed_id WHERE e.id = ?",
            [id_],
        ).fetchone()
        return None if row is None else cast("EpisodeRow", dict(row))

    def update_episode(self, id_: int, **fields: Unpack[EpisodeUpdate]) -> None:
        self._update("episodes", id_, fields)

    def audio_in_use(self, path: str) -> bool:
        """Whether any episode's stored audio is the file at `path`."""
        row = self.conn.execute("SELECT 1 FROM episodes WHERE audio_path = ?", [path]).fetchone()
        return row is not None

    def expired_audio(self, at: str) -> list[ExpiredAudio]:
        """Stored audio of played episodes whose shows keep it for fewer days than have passed
        since they were last played, by `at` (design.md §7.3). Unplayed episodes, shows that
        keep audio forever, and episodes still on their way to a transcript are left out."""
        rows = self.conn.execute(
            """
            SELECT e.id, e.audio_path, e.audio_sha256
            FROM episodes e
            JOIN feeds f ON f.id = e.feed_id
            JOIN playback p ON p.episode_id = e.id
            WHERE e.audio_path IS NOT NULL AND f.audio_keep_days IS NOT NULL AND p.finished
                AND julianday(p.updated_at) <= julianday(?) - f.audio_keep_days
                AND NOT EXISTS (
                    SELECT 1 FROM tasks t WHERE t.episode_id = e.id AND t.status != 'done'
                        AND t.stage IN ('download', 'prepare', 'transcribe'))
            ORDER BY e.id
            """,
            [at],
        )
        return _rows(rows, ExpiredAudio)

    def episode_exists(self, id_: int) -> bool:
        return (
            self.conn.execute("SELECT 1 FROM episodes WHERE id = ?", [id_]).fetchone() is not None
        )

    def feed_episodes(self, feed_id: int) -> list[EpisodeSummary]:
        rows = self.conn.execute(
            f"""
            SELECT e.id, e.title, e.published_at, e.duration_s, e.state, e.error,
                coalesce(ei.sha256, fi.sha256) AS artwork,
                t.stage, t.status AS task,
                coalesce(p.finished, 0) AS finished
            FROM episodes e
            JOIN feeds f ON f.id = e.feed_id
            LEFT JOIN images ei ON ei.url = e.image
            LEFT JOIN images fi ON fi.url = f.image
            LEFT JOIN playback p ON p.episode_id = e.id
            LEFT JOIN tasks t ON t.id = (
                SELECT max(id) FROM tasks WHERE episode_id = e.id)
            WHERE e.feed_id = ?
            ORDER BY {EPISODE_ORDER}
            """,  # noqa: S608 - a constant
            [feed_id],
        )
        episodes = _rows(rows, EpisodeSummary)
        for e in episodes:
            e["finished"] = bool(e["finished"])
        return episodes

    def episode_images(self, feed_id: int, n: int) -> list[str]:
        """The distinct artwork of the newest `n` episodes."""
        rows = self.conn.execute(
            "SELECT DISTINCT image FROM (SELECT image FROM episodes WHERE feed_id = ?"
            " ORDER BY published_at DESC, id DESC LIMIT ?) WHERE image IS NOT NULL",
            [feed_id, n],
        )
        return [r[0] for r in rows]

    def episode_detail(self, id_: int, now_priority: int) -> EpisodeDetail | None:
        """`now_priority`: the priority of Transcribe now, for the `now` flag."""
        row = self.conn.execute(
            """
            SELECT e.id, e.feed_id, f.title AS feed_title, e.title, e.description, e.link,
                e.published_at, e.duration_s, coalesce(ei.sha256, fi.sha256) AS artwork,
                e.state, e.error, t.stage, t.status AS task,
                coalesce(t.status = 'pending' AND t.priority >= ?, 0) AS now,
                CASE WHEN t.status = 'pending' THEN t.last_error END AS last_error,
                CASE WHEN t.status = 'pending' AND t.not_before > ? THEN t.not_before
                END AS retry_at,
                e.audio_path IS NOT NULL AS downloaded, f.source, e.enclosure_url,
                e.copied_stat, e.chapters_url, e.chapters,
                f.default_speed,
                EXISTS (SELECT 1 FROM queue q WHERE q.episode_id = e.id) AS in_queue
            FROM episodes e
            JOIN feeds f ON f.id = e.feed_id
            LEFT JOIN images ei ON ei.url = e.image
            LEFT JOIN images fi ON fi.url = f.image
            LEFT JOIN tasks t ON t.id = (SELECT max(id) FROM tasks WHERE episode_id = e.id)
            WHERE e.id = ?
            """,
            [now_priority, now(), id_],
        ).fetchone()
        if row is None:
            return None
        detail = cast("EpisodeDetail", {**dict(row), "playback": self.playback(id_)})
        detail["downloaded"] = bool(detail["downloaded"])
        detail["now"] = bool(detail["now"])
        detail["in_queue"] = bool(detail["in_queue"])
        return detail

    def set_chapters(self, id_: int, chapters: list[Any]) -> None:
        self.conn.execute(
            "UPDATE episodes SET chapters = ? WHERE id = ?", [json.dumps(chapters), id_]
        )

    # -- playback and Up Next --------------------------------------------------------------

    def playback(self, episode_id: int) -> PlaybackRow | None:
        row = self.conn.execute(
            "SELECT position_s, speed, finished, updated_at FROM playback WHERE episode_id = ?",
            [episode_id],
        ).fetchone()
        if row is None:
            return None
        playback = cast("PlaybackRow", dict(row))
        playback["finished"] = bool(playback["finished"])
        return playback

    def save_playback(
        self,
        episode_id: int,
        position_s: float,
        speed: float | None = None,
        finished: bool | None = None,
    ) -> None:
        """Record where playback is. A speed or finished flag left out keeps its value."""
        self.conn.execute(
            "INSERT INTO playback (episode_id, position_s, speed, finished, updated_at)"
            " VALUES (?, ?, ?, coalesce(?, 0), ?)"
            " ON CONFLICT (episode_id) DO UPDATE SET position_s = excluded.position_s,"
            " speed = coalesce(?, speed), finished = coalesce(?, finished),"
            " updated_at = excluded.updated_at",
            [episode_id, position_s, speed, finished, now(), speed, finished],
        )

    def queue(self) -> list[QueueItem]:
        rows = self.conn.execute(
            """
            SELECT e.id, e.feed_id, f.title AS feed_title, e.title, e.published_at, e.duration_s,
                coalesce(ei.sha256, fi.sha256) AS artwork,
                coalesce(p.position_s, 0) AS position_s, coalesce(p.finished, 0) AS finished
            FROM queue q
            JOIN episodes e ON e.id = q.episode_id
            JOIN feeds f ON f.id = e.feed_id
            LEFT JOIN images ei ON ei.url = e.image
            LEFT JOIN images fi ON fi.url = f.image
            LEFT JOIN playback p ON p.episode_id = e.id
            ORDER BY q.position
            """
        )
        items = _rows(rows, QueueItem)
        for item in items:
            item["finished"] = bool(item["finished"])
        return items

    def set_queue(self, episode_ids: list[int]) -> None:
        """Up Next becomes these episodes, in this order. Unknown ids are left out."""
        with self.transaction():
            self.conn.execute("DELETE FROM queue")
            self.conn.executemany(
                "INSERT INTO queue (episode_id, position)"
                " SELECT ?, ? WHERE EXISTS (SELECT 1 FROM episodes WHERE id = ?)",
                [(id_, pos, id_) for pos, id_ in enumerate(dict.fromkeys(episode_ids))],
            )

    # -- tasks -----------------------------------------------------------------------------

    def enqueue(self, episode_id: int, stage: str, priority: int, *, again: bool = False) -> bool:
        """Queue a stage for an episode unless it already has that task, in any status (with
        `again`, unless it has one unfinished: a stage to run once more on new input). A pending
        one is raised to `priority` if that is higher. Returns whether one was added."""
        ts = now()
        existing = "status != 'done'" if again else "1"
        cur = self.conn.execute(
            "INSERT INTO tasks (episode_id, stage, priority, created_at, updated_at)"  # noqa: S608
            " SELECT ?, ?, ?, ?, ? WHERE NOT EXISTS"
            f" (SELECT 1 FROM tasks WHERE episode_id = ? AND stage = ? AND {existing})",
            [episode_id, stage, priority, ts, ts, episode_id, stage],
        )
        if cur.rowcount:
            return True
        self.conn.execute(
            "UPDATE tasks SET priority = ?, updated_at = ? WHERE episode_id = ? AND stage = ?"
            " AND status = 'pending' AND priority < ?",
            [priority, ts, episode_id, stage, priority],
        )
        return False

    def raise_priority(self, episode_id: int, priority: int) -> None:
        """Raise the episode's unfinished tasks to `priority`, so the stages they queue next
        inherit it."""
        self.conn.execute(
            "UPDATE tasks SET priority = ?, updated_at = ? WHERE episode_id = ?"
            " AND status IN ('pending', 'running') AND priority < ?",
            [priority, now(), episode_id, priority],
        )

    def latest_task(self, episode_id: int) -> TaskRow | None:
        """The episode's newest task: where it is in the pipeline."""
        row = self.conn.execute(
            f"SELECT {_TASK_COLS} FROM tasks WHERE episode_id = ? ORDER BY id DESC LIMIT 1",  # noqa: S608
            [episode_id],
        ).fetchone()
        return None if row is None else cast("TaskRow", dict(row))

    def release_task(self, id_: int) -> None:
        """Put a running task back, as if it had never been claimed (its runner lost the
        means to run it, through no fault of the episode's)."""
        self.conn.execute(
            "UPDATE tasks SET status = 'pending', updated_at = ?"
            " WHERE id = ? AND status = 'running'",
            [now(), id_],
        )

    def due_now(self, id_: int) -> None:
        """A pending task waiting out a retry's backoff runs at its next turn instead."""
        self.conn.execute(
            "UPDATE tasks SET not_before = NULL, updated_at = ?"
            " WHERE id = ? AND status = 'pending' AND not_before IS NOT NULL",
            [now(), id_],
        )

    def lower_priority(self, stage: str, from_: int, to: int) -> None:
        """Move a stage's pending tasks at `from_` or above down to `to`."""
        self.conn.execute(
            "UPDATE tasks SET priority = ?, updated_at = ?"
            " WHERE stage = ? AND status = 'pending' AND priority >= ?",
            [to, now(), stage, from_],
        )

    def set_task_session(self, id_: int, session_id: int) -> None:
        """The GPU session a task ran in."""
        self.conn.execute("UPDATE tasks SET session_id = ? WHERE id = ?", [session_id, id_])

    def delete_task(self, id_: int) -> None:
        self.conn.execute("DELETE FROM tasks WHERE id = ?", [id_])

    def retry(self, episode_id: int, stage: str, priority: int) -> bool:
        """Queue a failed task again, from scratch. Returns whether there was one."""
        cur = self.conn.execute(
            "UPDATE tasks SET status = 'pending', attempts = 0, not_before = NULL,"
            " last_error = NULL, priority = max(priority, ?), updated_at = ?"
            " WHERE episode_id = ? AND stage = ? AND status = 'error'",
            [priority, now(), episode_id, stage],
        )
        return cur.rowcount > 0

    def task(self, id_: int) -> TaskRow | None:
        row = self.conn.execute(f"SELECT {_TASK_COLS} FROM tasks WHERE id = ?", [id_]).fetchone()  # noqa: S608
        return None if row is None else cast("TaskRow", dict(row))

    def open_task(self, episode_id: int, stage: str) -> TaskRow | None:
        """The episode's unfinished task of `stage` (pending, running or failed), if any."""
        row = self.conn.execute(
            f"SELECT {_TASK_COLS} FROM tasks WHERE episode_id = ? AND stage = ?"  # noqa: S608
            " AND status != 'done'",
            [episode_id, stage],
        ).fetchone()
        return None if row is None else cast("TaskRow", dict(row))

    def claim_task(self, id_: int) -> TaskRow | None:
        """Mark this pending task running, whatever its turn (a job the worker already has).
        None if it isn't pending."""
        row = self.conn.execute(
            f"UPDATE tasks SET status = 'running', updated_at = ?"  # noqa: S608
            f" WHERE id = ? AND status = 'pending' RETURNING {_TASK_COLS}",
            [now(), id_],
        ).fetchone()
        return None if row is None else cast("TaskRow", dict(row))

    def reset_running(self, stage: str) -> int:
        """Put back tasks left running by a server that stopped: no runner owns them now.
        Returns how many there were."""
        cur = self.conn.execute(
            "UPDATE tasks SET status = 'pending', updated_at = ?"
            " WHERE stage = ? AND status = 'running'",
            [now(), stage],
        )
        return cur.rowcount

    def claim(self, stage: str, at: str, min_priority: int | None = None) -> TaskRow | None:
        """Mark the next runnable task of `stage` running and return it, in `_ORDER`, skipping
        retries whose `not_before` is after `at`, and tasks below `min_priority`."""
        row = self.conn.execute(
            f"""
            UPDATE tasks SET status = 'running', updated_at = ?
            WHERE id = ({_RUNNABLE} {_ORDER} LIMIT 1)
            RETURNING {_TASK_COLS}
            """,  # noqa: S608
            [now(), stage, at, min_priority],
        ).fetchone()
        return None if row is None else cast("TaskRow", dict(row))

    def has_runnable(self, stage: str, at: str, min_priority: int | None = None) -> bool:
        """Whether `claim` would find a task now."""
        row = self.conn.execute(
            f"SELECT EXISTS ({_RUNNABLE})",
            [stage, at, min_priority],
        ).fetchone()
        return bool(row[0])

    def open_work(self, stages: Iterable[str]) -> list[WorkRow]:
        """Episodes on their way to a transcript: each one's open task in `stages`, in the
        order they'll be taken. Re-downloads of transcribed episodes aren't counted."""
        stages = list(stages)
        marks = ", ".join("?" for _ in stages)
        rows = self.conn.execute(
            f"""
            SELECT t.id AS task_id, t.episode_id, e.feed_id, t.stage, t.status,
                {_EFFECTIVE} AS priority, t.not_before, t.created_at, e.title,
                f.title AS feed_title, e.duration_s
            FROM tasks t
            JOIN episodes e ON e.id = t.episode_id
            JOIN feeds f ON f.id = e.feed_id
            WHERE t.stage IN ({marks}) AND t.status IN ('pending', 'running')
                AND NOT EXISTS (
                    SELECT 1 FROM transcripts r WHERE r.episode_id = t.episode_id AND r.is_current)
            {_ORDER}
            """,  # noqa: S608
            stages,
        )
        return _rows(rows, WorkRow)

    def next_retry_at(self, stage: str) -> str | None:
        row = self.conn.execute(
            "SELECT min(not_before) FROM tasks WHERE stage = ? AND status = 'pending'", [stage]
        ).fetchone()
        value: str | None = row[0]
        return value

    def finish_task(self, id_: int, input_ref: str | None = None) -> None:
        self.conn.execute(
            "UPDATE tasks SET status = 'done', input_ref = ?, last_error = NULL, not_before = NULL,"
            " updated_at = ? WHERE id = ?",
            [input_ref, now(), id_],
        )

    def fail_task(self, id_: int, error: str, retry_at: str | None) -> None:
        """Record a failed run: pending again from `retry_at`, or failed for good if None."""
        self.conn.execute(
            "UPDATE tasks SET status = ?, attempts = attempts + 1, last_error = ?, not_before = ?,"
            " updated_at = ? WHERE id = ?",
            ["error" if retry_at is None else "pending", error, retry_at, now(), id_],
        )

    # -- GPU sessions ----------------------------------------------------------------------

    def create_session(self, gpu: str) -> int:
        cur = self.conn.execute(
            "INSERT INTO sessions (gpu, state, started_at) VALUES (?, 'starting', ?)", [gpu, now()]
        )
        assert cur.lastrowid is not None
        return cur.lastrowid

    def session(self, id_: int) -> SessionRow | None:
        row = self.conn.execute("SELECT * FROM sessions WHERE id = ?", [id_]).fetchone()
        return None if row is None else cast("SessionRow", dict(row))

    def latest_session(self) -> SessionRow | None:
        row = self.conn.execute("SELECT * FROM sessions ORDER BY id DESC LIMIT 1").fetchone()
        return None if row is None else cast("SessionRow", dict(row))

    def update_session(self, id_: int, **fields: Unpack[SessionUpdate]) -> None:
        self._update("sessions", id_, fields)

    def sessions_since(self, at: str) -> list[SessionRow]:
        """Sessions that were up at any time from `at` on."""
        rows = self.conn.execute(
            "SELECT * FROM sessions WHERE ended_at IS NULL OR ended_at >= ? ORDER BY id", [at]
        )
        return _rows(rows, SessionRow)

    def unit_rate(self, gpu: str) -> float | None:
        """The compute units an hour the last measured session on `gpu` cost."""
        row = self.conn.execute(
            "SELECT unit_rate FROM sessions WHERE gpu = ? AND unit_rate IS NOT NULL"
            " ORDER BY id DESC LIMIT 1",
            [gpu],
        ).fetchone()
        return None if row is None else float(row[0])

    def transcribed_in(self, session_id: int) -> int:
        row = self.conn.execute(
            "SELECT count(*) FROM tasks WHERE session_id = ? AND stage = 'transcribe'"
            " AND status = 'done'",
            [session_id],
        ).fetchone()
        n: int = row[0]
        return n

    def transcribed_to_announce(self, session_id: int) -> list[TranscribedRow]:
        """The episodes the session transcribed from shows that announce them, in the order
        they were done."""
        rows = self.conn.execute(
            "SELECT e.id, e.title, e.feed_id, f.title AS feed_title FROM tasks t"
            " JOIN episodes e ON e.id = t.episode_id JOIN feeds f ON f.id = e.feed_id"
            " WHERE t.session_id = ? AND t.stage = 'transcribe' AND t.status = 'done'"
            " AND f.notify GROUP BY e.id ORDER BY max(t.updated_at), e.id",
            [session_id],
        )
        return _rows(rows, TranscribedRow)

    def real_time_factor(self, gpu: str, recent: int = 50) -> float | None:
        """Audio seconds per GPU second over the last `recent` transcriptions on `gpu`
        (design.md §8.4); None before there are any. Recent ones carry the current engine."""
        row = self.conn.execute(
            "SELECT sum(duration_s), sum(gpu_seconds) FROM (SELECT duration_s, gpu_seconds"
            " FROM transcripts WHERE gpu = ? AND gpu_seconds > 0 AND duration_s > 0"
            " ORDER BY id DESC LIMIT ?)",
            [gpu, recent],
        ).fetchone()
        if row[0] is None or not row[1]:
            return None
        return float(row[0]) / float(row[1])

    def add_session_audio(self, id_: int, minutes: float) -> None:
        self.conn.execute(
            "UPDATE sessions SET audio_minutes_processed = audio_minutes_processed + ?"
            " WHERE id = ?",
            [minutes, id_],
        )

    # -- transcripts -----------------------------------------------------------------------

    def next_transcript_version(self, episode_id: int) -> int:
        row = self.conn.execute(
            "SELECT coalesce(max(version), 0) + 1 FROM transcripts WHERE episode_id = ?",
            [episode_id],
        ).fetchone()
        version: int = row[0]
        return version

    def add_transcript(
        self,
        t: NewTranscript,
        segments: Iterable[SegmentFields],
        speakers: Iterable[str],
        guesses: Mapping[str, str] | None = None,
    ) -> int:
        """Store a new transcript version and make it the current one (design.md §5.1). The
        keyword index swaps to it with `is_current` (triggers, db/schema.py). `guesses` names
        speakers by label (the show's default names), as guesses. Call inside a
        transaction."""
        guesses = guesses or {}
        self.conn.execute(
            "UPDATE transcripts SET is_current = 0 WHERE episode_id = ? AND is_current",
            [t["episode_id"]],
        )
        cur = self.conn.execute(
            "INSERT INTO transcripts (episode_id, version, engine, language, path, word_count,"
            " duration_s, gpu, gpu_seconds, created_at, is_current)"
            " VALUES (:episode_id, :version, :engine, :language, :path, :word_count,"
            " :duration_s, :gpu, :gpu_seconds, :at, 1)",
            {**t, "at": now()},
        )
        assert cur.lastrowid is not None
        id_ = cur.lastrowid
        self.conn.executemany(
            'INSERT INTO segments (transcript_id, i, start, "end", speaker, text)'
            " VALUES (?, ?, ?, ?, ?, ?)",
            [(id_, s["i"], s["start"], s["end"], s["speaker"], s["text"]) for s in segments],
        )
        self.conn.executemany(
            "INSERT INTO speakers (transcript_id, label, name, guessed) VALUES (?, ?, ?, ?)",
            [(id_, label, guesses.get(label), True) for label in speakers],
        )
        return id_

    def current_transcript(self, episode_id: int) -> TranscriptRow | None:
        row = self.conn.execute(
            "SELECT * FROM transcripts WHERE episode_id = ? AND is_current", [episode_id]
        ).fetchone()
        if row is None:
            return None
        transcript = cast("TranscriptRow", dict(row))
        transcript["is_current"] = bool(transcript["is_current"])
        return transcript

    def segments(self, transcript_id: int) -> list[SegmentFields]:
        rows = self.conn.execute(
            'SELECT i, start, "end", speaker, text FROM segments WHERE transcript_id = ?'
            " ORDER BY i",
            [transcript_id],
        )
        return _rows(rows, SegmentFields)

    def speakers(self, transcript_id: int) -> list[SpeakerRow]:
        """The transcript's speakers, in label order (S0, S1, …, S10)."""
        rows = self.conn.execute(
            "SELECT label, name, guessed FROM speakers WHERE transcript_id = ?"
            " ORDER BY length(label), label",
            [transcript_id],
        )
        return [
            SpeakerRow(label=r["label"], name=r["name"], guessed=bool(r["guessed"])) for r in rows
        ]

    def rename_speakers(self, transcript_id: int, names: Mapping[str, str | None]) -> bool:
        """Name the transcript's speakers by label, as you said (not guessed); None takes a
        name away (a speaker with no name counts as a guess: nothing about them is settled).
        Returns whether anything changed."""
        changed = 0
        for label, name in names.items():
            guessed = name is None
            changed += self.conn.execute(
                "UPDATE speakers SET name = ?, guessed = ? WHERE transcript_id = ? AND label = ?"
                " AND (name IS NOT ? OR guessed != ?)",
                [name, guessed, transcript_id, label, name, guessed],
            ).rowcount
        return changed > 0

    def guess_speakers(
        self, feed_id: int, old: Mapping[str, str], new: Mapping[str, str]
    ) -> list[int]:
        """The show's default names changed from `old` to `new`: guess them on its current
        transcripts. A speaker you named is left alone, and so is a guess that didn't come from
        the old defaults; one with no name, or the old default's guess, takes the new default
        (or none). Returns the episodes whose speakers changed."""
        changed: set[int] = set()
        for label in sorted(old.keys() | new.keys()):
            name = new.get(label)
            rows = self.conn.execute(
                "UPDATE speakers SET name = ?, guessed = 1 WHERE label = ? AND transcript_id IN"
                " (SELECT r.id FROM transcripts r JOIN episodes e ON e.id = r.episode_id"
                "  WHERE e.feed_id = ? AND r.is_current)"
                " AND (name IS NULL OR (guessed AND name = ?)) AND name IS NOT ?"
                " RETURNING (SELECT episode_id FROM transcripts WHERE id = transcript_id)",
                [name, label, feed_id, old.get(label), name],
            )
            changed.update(r[0] for r in rows)
        return sorted(changed)

    # -- keyword search (design.md §8.1) ----------------------------------------------------

    def fts_count(self, match: str, cap: int) -> int:
        """How many segments an FTS5 `match` expression matches, counting no further than
        `cap`. Raises sqlite3.OperationalError when `match` isn't valid FTS5."""
        row = self.conn.execute(
            "SELECT count(*) FROM (SELECT 1 FROM segments_fts WHERE segments_fts MATCH ?"
            " ORDER BY rowid DESC LIMIT ?)",
            [match, cap],
        ).fetchone()
        n: int = row[0]
        return n

    def fts_ranked(
        self, match: str, limit: int = -1, filters: SearchFilters | None = None
    ) -> list[int]:
        """The segments `match` matches, best first (bm25), at most `limit` (-1: all), within
        `filters`. bm25 counts every match of each term first, so keep very common terms out
        of `match`."""
        if not filters:
            rows = self.conn.execute(
                "SELECT rowid FROM segments_fts WHERE segments_fts MATCH ? ORDER BY rank LIMIT ?",
                [match, limit],
            )
            return [r[0] for r in rows]
        joins, where, params = _narrow(filters)
        rows = self.conn.execute(
            "SELECT segments_fts.rowid FROM segments_fts"  # noqa: S608 - constants only
            f" JOIN segments s ON s.id = segments_fts.rowid{joins}"
            f" WHERE segments_fts MATCH ?{where} ORDER BY segments_fts.rank LIMIT ?",
            [match, *params, limit],
        )
        return [r[0] for r in rows]

    def fts_matches(self, match: str) -> set[int]:
        """Every segment `match` matches, unranked."""
        rows = self.conn.execute(
            "SELECT rowid FROM segments_fts WHERE segments_fts MATCH ?", [match]
        )
        return {r[0] for r in rows}

    def fts_newest(self, match: str, below: int | None) -> int | None:
        """The last-stored segment `match` matches, before segment `below`."""
        row = self.conn.execute(
            "SELECT rowid FROM segments_fts WHERE segments_fts MATCH ? AND rowid < ?"
            " ORDER BY rowid DESC LIMIT 1",
            [match, below if below is not None else 2**63 - 1],
        ).fetchone()
        return None if row is None else int(row[0])

    def fts_first(
        self, match: str, low: int, high: int, n: int, speaker: str | None = None
    ) -> list[int]:
        """The first `n` segments `match` matches between ids `low` and `high`, said by a
        speaker named `speaker` if given."""
        if speaker is None:
            rows = self.conn.execute(
                "SELECT rowid FROM segments_fts WHERE segments_fts MATCH ?"
                " AND rowid BETWEEN ? AND ? ORDER BY rowid LIMIT ?",
                [match, low, high, n],
            )
        else:
            rows = self.conn.execute(
                "SELECT segments_fts.rowid FROM segments_fts"
                " JOIN segments s ON s.id = segments_fts.rowid"
                " JOIN speakers k ON k.transcript_id = s.transcript_id AND k.label = s.speaker"
                " WHERE segments_fts MATCH ? AND segments_fts.rowid BETWEEN ? AND ?"
                " AND k.name = ? COLLATE NOCASE ORDER BY segments_fts.rowid LIMIT ?",
                [match, low, high, speaker, n],
            )
        return [r[0] for r in rows]

    def newest_transcripts(self, filters: SearchFilters) -> Iterator[tuple[int, int]]:
        """The current transcripts within `filters`, the most recently stored first, each as
        its first and last segment ids. Lazy: a search stops when it has enough."""
        where, params = _episode_conditions(filters)
        if filters.speaker is not None:
            where += (
                " AND EXISTS (SELECT 1 FROM speakers k WHERE k.transcript_id = r.id"
                " AND k.name = ? COLLATE NOCASE)"
            )
            params.append(filters.speaker)
        ids = [
            r[0]
            for r in self.conn.execute(
                "SELECT r.id FROM transcripts r JOIN episodes e ON e.id = r.episode_id"  # noqa: S608
                f" WHERE r.is_current{where} ORDER BY r.id DESC",
                params,
            )
        ]
        for transcript_id in ids:
            row = self.conn.execute(
                "SELECT min(id), max(id) FROM segments WHERE transcript_id = ?", [transcript_id]
            ).fetchone()
            if row[0] is not None:
                yield int(row[0]), int(row[1])

    def speaker_names(self) -> list[str]:
        """The names given to speakers in current transcripts, each once, A to Z."""
        rows = self.conn.execute(
            "SELECT DISTINCT k.name COLLATE NOCASE AS name FROM speakers k"
            " JOIN transcripts r ON r.id = k.transcript_id AND r.is_current"
            " WHERE k.name IS NOT NULL AND trim(k.name) != '' ORDER BY 1"
        )
        return [r[0] for r in rows]

    def segment_places(self, ids: list[int]) -> dict[int, tuple[int, int, int]]:
        """Each segment's transcript, index in it, and episode."""
        marks = ", ".join("?" * len(ids))
        rows = self.conn.execute(
            "SELECT s.id, s.transcript_id, s.i, r.episode_id FROM segments s"  # noqa: S608
            f" JOIN transcripts r ON r.id = s.transcript_id WHERE s.id IN ({marks})",
            ids,
        )
        return {r[0]: (r[1], r[2], r[3]) for r in rows}

    def segment_span(self, segment_id: int) -> tuple[int, int]:
        """The first and last segment ids of the segment's transcript. A transcript's segments
        are stored together (one statement, one writer), so its ids are a run."""
        row = self.conn.execute(
            "SELECT min(id), max(id) FROM segments WHERE transcript_id ="
            " (SELECT transcript_id FROM segments WHERE id = ?)",
            [segment_id],
        ).fetchone()
        return int(row[0]), int(row[1])

    def hit_episodes(self, ids: list[int]) -> dict[int, int]:
        """Each segment's episode."""
        marks = ", ".join("?" * len(ids))
        rows = self.conn.execute(
            "SELECT s.id, r.episode_id FROM segments s"  # noqa: S608
            f" JOIN transcripts r ON r.id = s.transcript_id WHERE s.id IN ({marks})",
            ids,
        )
        return {r[0]: r[1] for r in rows}

    def snippets(self, match: str, ids: list[int], start: str, end: str) -> dict[int, str]:
        """Each of the segments' text around what `match` matched, at most 24 words, with
        each match between `start` and `end`."""
        if not ids:
            return {}
        marks = ", ".join("?" * len(ids))
        rows = self.conn.execute(
            "SELECT rowid, snippet(segments_fts, 0, ?, ?, '…', 24) FROM segments_fts"  # noqa: S608
            f" WHERE segments_fts MATCH ? AND rowid IN ({marks})",
            [start, end, match, *ids],
        )
        return {r[0]: r[1] for r in rows}

    def hit_details(self, ids: list[int]) -> dict[int, HitDetail]:
        """Where each segment is, and who says it."""
        marks = ", ".join("?" * len(ids))
        rows = self.conn.execute(
            'SELECT s.id, s.start, s."end", s.speaker, k.name, k.guessed FROM segments s'  # noqa: S608
            " LEFT JOIN speakers k ON k.transcript_id = s.transcript_id AND k.label = s.speaker"
            f" WHERE s.id IN ({marks})",
            ids,
        )
        details = {r["id"]: cast("HitDetail", dict(r)) for r in rows}
        for d in details.values():
            if d["guessed"] is not None:
                d["guessed"] = bool(d["guessed"])
        return details

    def episode_cards(self, ids: list[int]) -> dict[int, HitEpisode]:
        marks = ", ".join("?" * len(ids))
        rows = self.conn.execute(
            "SELECT e.id, e.feed_id, f.title AS feed_title, e.title, e.published_at,"  # noqa: S608
            " e.duration_s, coalesce(ei.sha256, fi.sha256) AS artwork"
            " FROM episodes e JOIN feeds f ON f.id = e.feed_id"
            " LEFT JOIN images ei ON ei.url = e.image"
            " LEFT JOIN images fi ON fi.url = f.image"
            f" WHERE e.id IN ({marks})",
            ids,
        )
        return {r["id"]: cast("HitEpisode", dict(r)) for r in rows}

    # -- semantic search (design.md §5.2, §8.1) ---------------------------------------------

    def replace_chunks(self, transcript_id: int, model: str, chunks: Iterable[ChunkFields]) -> None:
        """Make `chunks` the transcript's embedded chunks, in place of any it had. Call inside
        a transaction."""
        self.conn.execute("DELETE FROM chunks WHERE transcript_id = ?", [transcript_id])
        self.conn.executemany(
            'INSERT INTO chunks (transcript_id, first, last, start, "end", text, model, embedding)'
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    transcript_id,
                    c["first"],
                    c["last"],
                    c["start"],
                    c["end"],
                    c["text"],
                    model,
                    c["embedding"],
                )
                for c in chunks
            ],
        )

    def unembedded(self, model: str) -> list[int]:
        """Episodes whose current transcript has segments but no chunks embedded by `model`:
        new to the index stage, or embedded by a model since replaced."""
        rows = self.conn.execute(
            """
            SELECT r.episode_id FROM transcripts r
            WHERE r.is_current
                AND EXISTS (SELECT 1 FROM segments s WHERE s.transcript_id = r.id)
                AND NOT EXISTS (
                    SELECT 1 FROM chunks c WHERE c.transcript_id = r.id AND c.model = ?)
            ORDER BY r.id DESC
            """,
            [model],
        )
        return [r[0] for r in rows]

    def chunk_stamp(self, model: str) -> tuple[int, int]:
        """How many chunks `model` embedded, and the newest one's id (0 if none)."""
        row = self.conn.execute(
            "SELECT count(*), coalesce(max(id), 0) FROM chunks WHERE model = ?", [model]
        ).fetchone()
        return int(row[0]), int(row[1])

    def chunk_vectors(self, model: str, after: int = 0) -> list[tuple[int, bytes]]:
        """The embeddings `model` made, of chunks newer than id `after`, in id order."""
        rows = self.conn.execute(
            "SELECT id, embedding FROM chunks WHERE model = ? AND id > ? ORDER BY id",
            [model, after],
        )
        return [(r[0], r[1]) for r in rows]

    def chunk_hits(self, ids: list[int]) -> dict[int, ChunkHit]:
        """Where each chunk is."""
        marks = ", ".join("?" * len(ids))
        rows = self.conn.execute(
            'SELECT c.id, r.episode_id, c.transcript_id, c.first, c.last, c.start, c."end"'  # noqa: S608
            " FROM chunks c JOIN transcripts r ON r.id = c.transcript_id"
            f" WHERE c.id IN ({marks})",
            ids,
        )
        return {r["id"]: cast("ChunkHit", dict(r)) for r in rows}

    def chunk_segments(
        self, transcript_id: int, first: int, last: int, speaker: str | None = None
    ) -> list[ChunkSegment]:
        """A chunk's segments, or only those said by a speaker named `speaker`."""
        if speaker is None:
            rows = self.conn.execute(
                'SELECT id, i, start, "end", text FROM segments'
                " WHERE transcript_id = ? AND i BETWEEN ? AND ? ORDER BY i",
                [transcript_id, first, last],
            )
        else:
            rows = self.conn.execute(
                'SELECT s.id, s.i, s.start, s."end", s.text FROM segments s'
                " JOIN speakers k ON k.transcript_id = s.transcript_id AND k.label = s.speaker"
                " WHERE s.transcript_id = ? AND s.i BETWEEN ? AND ?"
                " AND k.name = ? COLLATE NOCASE ORDER BY s.i",
                [transcript_id, first, last, speaker],
            )
        return _rows(rows, ChunkSegment)

    def chunks_within(self, model: str, filters: SearchFilters) -> list[int]:
        """The ids of `model`'s chunks within `filters`: of episodes that pass, and (with a
        speaker) holding a line that speaker says."""
        where, params = _episode_conditions(filters)
        if filters.speaker is not None:
            where += (
                " AND EXISTS (SELECT 1 FROM segments s JOIN speakers k"
                " ON k.transcript_id = s.transcript_id AND k.label = s.speaker"
                " WHERE s.transcript_id = c.transcript_id AND s.i BETWEEN c.first AND c.last"
                " AND k.name = ? COLLATE NOCASE)"
            )
            params.append(filters.speaker)
        rows = self.conn.execute(
            "SELECT c.id FROM chunks c JOIN transcripts r ON r.id = c.transcript_id"  # noqa: S608
            f" JOIN episodes e ON e.id = r.episode_id WHERE c.model = ?{where}",
            [model, *params],
        )
        return [r[0] for r in rows]

    # -- extraction (design.md §6) -----------------------------------------------------------

    def replace_items(  # noqa: PLR0913 - one scan's whole outcome
        self,
        episode_id: int,
        transcript_id: int,
        kind: str,
        items: Iterable[ItemFields],
        *,
        prompt_version: int,
        model: str,
    ) -> int:
        """Make `items` the transcript's mentions of `kind`, in place of an earlier scan's, and
        record the scan. Each mention is linked to the entity its name is of (a new, pending
        one for a new name). A mention you hid stays hidden, and one you linked to another
        book stays linked, when it matches one in the new scan (same key or entity, within a
        minute). Returns how many were stored. Call inside a transaction."""
        kept = self.conn.execute(
            "SELECT key, entity_id, t, hidden, linked FROM items"
            " WHERE transcript_id = ? AND kind = ? AND (hidden OR linked)",
            [transcript_id, kind],
        ).fetchall()
        self.conn.execute(
            "DELETE FROM items WHERE transcript_id = ? AND kind = ?", [transcript_id, kind]
        )
        ts = now()
        rows = []
        for i in items:
            entity = None if kind in ABOUT_EPISODE else self._name_entity(kind, i["key"], i["data"])
            same = [
                k
                for k in kept
                if (k["key"] == i["key"] or (entity is not None and k["entity_id"] == entity))
                and abs(k["t"] - i["t"]) <= SAME_MENTION_S
            ]
            linked = next((k["entity_id"] for k in same if k["linked"] and k["entity_id"]), None)
            rows.append(
                (
                    episode_id,
                    transcript_id,
                    kind,
                    i["key"],
                    json.dumps(i["data"]),
                    i["t"],
                    i["quote"],
                    prompt_version,
                    model,
                    any(k["hidden"] for k in same),
                    linked or entity,
                    linked is not None,
                    ts,
                )
            )
        self.conn.executemany(
            "INSERT INTO items (episode_id, transcript_id, kind, key, data, t, quote,"
            " prompt_version, model, hidden, entity_id, linked, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        self.conn.execute(
            "INSERT INTO extractions (transcript_id, kind, prompt_version, model, items,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (transcript_id, kind) DO UPDATE"
            " SET prompt_version = excluded.prompt_version, model = excluded.model,"
            " items = excluded.items, created_at = excluded.created_at",
            [transcript_id, kind, prompt_version, model, len(rows), ts],
        )
        return len(rows)

    def unextracted(self, kind: str, prompt_version: int, model: str) -> list[int]:
        """Episodes whose current transcript hasn't been scanned for `kind` with this prompt
        version and model: new to the stage, or scanned with a prompt or model since replaced."""
        rows = self.conn.execute(
            """
            SELECT r.episode_id FROM transcripts r
            WHERE r.is_current
                AND EXISTS (SELECT 1 FROM segments s WHERE s.transcript_id = r.id)
                AND NOT EXISTS (
                    SELECT 1 FROM extractions x WHERE x.transcript_id = r.id AND x.kind = ?
                        AND x.prompt_version = ? AND x.model = ?)
            ORDER BY r.id DESC
            """,
            [kind, prompt_version, model],
        )
        return [r[0] for r in rows]

    def scanned(self, transcript_id: int, kind: str, prompt_version: int, model: str) -> bool:
        """Whether the transcript was scanned for `kind` with this prompt version and model."""
        row = self.conn.execute(
            "SELECT 1 FROM extractions WHERE transcript_id = ? AND kind = ?"
            " AND prompt_version = ? AND model = ?",
            [transcript_id, kind, prompt_version, model],
        ).fetchone()
        return row is not None

    def items(self, episode_id: int, *, about_episode: bool = False) -> list[ItemRow]:
        """The mentions found in the episode's current transcript, but the hidden ones, in
        the order they come. `about_episode`: instead, what was found about the episode
        itself (its ads and summary)."""
        kinds = sorted(ABOUT_EPISODE)
        rows = self.conn.execute(
            f"""
            SELECT i.id, i.kind, i.t, i.quote, i.data FROM items i
            JOIN transcripts r ON r.id = i.transcript_id AND r.is_current
            WHERE i.episode_id = ? AND NOT i.hidden
                AND i.kind {"IN" if about_episode else "NOT IN"} ({", ".join("?" * len(kinds))})
            ORDER BY i.t, i.id
            """,  # noqa: S608 - only placeholders are formatted in
            [episode_id, *kinds],
        )
        return [
            ItemRow(
                id=r["id"], kind=r["kind"], t=r["t"], quote=r["quote"], data=json.loads(r["data"])
            )
            for r in rows
        ]

    # -- people the feed credits (`podcast:person`) -----------------------------------------

    def credit(self, episode_id: int, persons: Iterable[PersonRow]) -> None:
        """Make `persons` the people credited on the episode, each linked to the person their
        name is of, so they roll up with the people mentions name."""
        self.conn.execute("DELETE FROM credits WHERE episode_id = ?", [episode_id])
        for p in persons:
            key = person_key(p["name"])
            if not key:
                continue
            entity = self._name_entity("person", key, {"name": " ".join(p["name"].split())})
            self.conn.execute(
                "INSERT INTO credits (episode_id, entity_id, role, href) VALUES (?, ?, ?, ?)"
                " ON CONFLICT DO NOTHING",
                [episode_id, entity, p["role"], p["href"]],
            )

    def credit_all(self) -> int:
        """Credit the people of every episode whose feed names any but that has no credits
        yet: the episodes stored before credits were kept. Returns how many were credited."""
        with self.transaction():
            rows = self.conn.execute(
                "SELECT id, persons FROM episodes e WHERE persons IS NOT NULL"
                " AND NOT EXISTS (SELECT 1 FROM credits c WHERE c.episode_id = e.id)"
            ).fetchall()
            for r in rows:
                self.credit(r["id"], json.loads(r["persons"]))
        return len(rows)

    def episode_persons(self, episode_id: int) -> list[PersonRow]:
        """The people the feed credits on the episode, as it lists them."""
        row = self.conn.execute(
            "SELECT persons FROM episodes WHERE id = ?", [episode_id]
        ).fetchone()
        return json.loads(row[0]) if row and row[0] else []

    def episode_description(self, episode_id: int) -> str | None:
        """The episode's show notes, as the feed gives them (sanitized HTML)."""
        row = self.conn.execute(
            "SELECT description FROM episodes WHERE id = ?", [episode_id]
        ).fetchone()
        return row[0] if row else None

    # -- books (design.md §6.2, §7.2 `entities`) ---------------------------------------------

    def _name_entity(self, kind: str, key: str, data: Mapping[str, Any]) -> int:
        """The entity a name is of, made (pending its lookup) the first time it's seen."""
        row = self.conn.execute(
            "SELECT entity_id FROM entity_names WHERE kind = ? AND key = ?", [kind, key]
        ).fetchone()
        if row is not None:
            return int(row[0])
        ts = now()
        cur = self.conn.execute(
            "INSERT INTO entities (kind, state, title, author, type, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                kind,
                "pending" if kind in LOOKED_UP else "named",
                str(data.get("title") or data.get("name") or data.get("url") or key),
                data.get("author") or data.get("creator") or None,
                data.get("type") or None,
                ts,
                ts,
            ],
        )
        assert cur.lastrowid is not None
        self.conn.execute(
            "INSERT INTO entity_names (kind, key, entity_id) VALUES (?, ?, ?)",
            [kind, key, cur.lastrowid],
        )
        return cur.lastrowid

    def link_unlinked(self) -> int:
        """Link each mention stored without an entity (before there were any) to its name's.
        Returns how many were linked."""
        with self.transaction():
            rows = self.conn.execute(
                f"""
                SELECT id, kind, key, data FROM items
                WHERE entity_id IS NULL AND kind NOT IN ({", ".join("?" * len(ABOUT_EPISODE))})
                ORDER BY id
                """,  # noqa: S608 - only placeholders are formatted in
                sorted(ABOUT_EPISODE),
            ).fetchall()
            for r in rows:
                entity = self._name_entity(r["kind"], r["key"], json.loads(r["data"]))
                self.conn.execute("UPDATE items SET entity_id = ? WHERE id = ?", [entity, r["id"]])
        return len(rows)

    def entity(self, entity_id: int) -> EntityRow | None:
        row = self.conn.execute(
            "SELECT id, kind, state, title, author, type, ref, year, cover, image, candidates,"
            " attempts FROM entities WHERE id = ?",
            [entity_id],
        ).fetchone()
        if row is None:
            return None
        entity = cast("EntityRow", dict(row))
        entity["candidates"] = json.loads(row["candidates"]) if row["candidates"] else []
        return entity

    def due_entity(self, kind: str, at: str) -> EntityRow | None:
        """The next entity of `kind` waiting for its lookup, if one is due by `at`."""
        row = self.conn.execute(
            "SELECT id FROM entities WHERE kind = ? AND state = 'pending'"
            " AND (retry_at IS NULL OR retry_at <= ?) ORDER BY retry_at IS NOT NULL, id LIMIT 1",
            [kind, at],
        ).fetchone()
        return None if row is None else self.entity(row[0])

    def next_entity_retry(self, kind: str) -> str | None:
        """When the soonest lookup waiting out a failure is due."""
        row = self.conn.execute(
            "SELECT min(retry_at) FROM entities WHERE kind = ? AND state = 'pending'", [kind]
        ).fetchone()
        return row[0] if row else None

    def resolve_entity(self, entity_id: int, work: Work, title: str | None = None) -> int:
        """Make the entity the Open Library work `work` (shown as `title`, or the work's). If
        another entity already is, this one is merged into it: its mentions and names move
        there. Returns the entity that is the work now."""
        with self.transaction():
            other = self.conn.execute(
                "SELECT id FROM entities WHERE ref = ? AND id != ?"
                " AND kind = (SELECT kind FROM entities WHERE id = ?)",
                [work["ref"], entity_id, entity_id],
            ).fetchone()
            if other is not None:
                self._merge(entity_id, other[0])
                return int(other[0])
            self.conn.execute(
                "UPDATE entities SET state = 'resolved', ref = ?, title = ?, author = ?, year = ?,"
                " image = CASE WHEN cover IS ? THEN image END, cover = ?, candidates = NULL,"
                " retry_at = NULL, last_error = NULL, updated_at = ? WHERE id = ?",
                [
                    work["ref"],
                    title or work["title"],
                    work["author"],
                    work["year"],
                    work["cover"],
                    work["cover"],
                    now(),
                    entity_id,
                ],
            )
            return entity_id

    def _merge(self, source: int, into: int) -> None:
        self.conn.execute("UPDATE items SET entity_id = ? WHERE entity_id = ?", [into, source])
        self.conn.execute(
            "UPDATE entity_names SET entity_id = ? WHERE entity_id = ?", [into, source]
        )
        self.conn.execute("DELETE FROM entities WHERE id = ?", [source])

    def unresolve_entity(
        self, entity_id: int, candidates: list[Work], error: str | None = None
    ) -> None:
        """No work matched well enough: keep the book as its mentions name it, with the works
        that came closest, for you to pick from."""
        self.conn.execute(
            "UPDATE entities SET state = 'unresolved', candidates = ?, retry_at = NULL,"
            " last_error = ?, updated_at = ? WHERE id = ?",
            [json.dumps(candidates), error, now(), entity_id],
        )

    def entity_failed(self, entity_id: int, error: str, retry_at: str) -> None:
        """The lookup failed (Open Library didn't answer); it's tried again at `retry_at`."""
        self.conn.execute(
            "UPDATE entities SET attempts = attempts + 1, retry_at = ?, last_error = ?,"
            " updated_at = ? WHERE id = ?",
            [retry_at, error, now(), entity_id],
        )

    def set_entity_image(self, entity_id: int, cover: int, sha256: str) -> None:
        """The cover, cached, if it's still the entity's."""
        self.conn.execute(
            "UPDATE entities SET image = ? WHERE id = ? AND cover = ?", [sha256, entity_id, cover]
        )

    def entity_for_work(self, kind: str, work: Work) -> int:
        """The entity that is the work, made if there's none yet."""
        row = self.conn.execute(
            "SELECT id FROM entities WHERE kind = ? AND ref = ?", [kind, work["ref"]]
        ).fetchone()
        if row is not None:
            return int(row[0])
        ts = now()
        cur = self.conn.execute(
            "INSERT INTO entities (kind, state, title, author, ref, year, cover, created_at,"
            " updated_at) VALUES (?, 'resolved', ?, ?, ?, ?, ?, ?, ?)",
            [kind, work["title"], work["author"], work["ref"], work["year"], work["cover"], ts, ts],
        )
        assert cur.lastrowid is not None
        return cur.lastrowid

    def item(self, item_id: int) -> dict[str, Any] | None:
        """A mention's kind, entity and whether it's hidden."""
        row = self.conn.execute(
            "SELECT id, kind, entity_id, hidden, linked FROM items WHERE id = ?", [item_id]
        ).fetchone()
        return None if row is None else dict(row)

    def hide_item(self, item_id: int, *, hidden: bool) -> None:
        self.conn.execute("UPDATE items SET hidden = ? WHERE id = ?", [hidden, item_id])

    def link_item(self, item_id: int, entity_id: int) -> None:
        """You said which book the mention is of: it stays so when scanned again."""
        self.conn.execute(
            "UPDATE items SET entity_id = ?, linked = 1 WHERE id = ?", [entity_id, item_id]
        )

    # The mentions a book's count and page are made of: shown, and on current transcripts.
    _SHOWN = (
        " JOIN items i ON i.entity_id = n.id AND NOT i.hidden"
        " JOIN transcripts r ON r.id = i.transcript_id AND r.is_current"
        " JOIN episodes e ON e.id = i.episode_id"
    )

    def entities(self, kind: str, sort: Sort = "recent") -> list[EntitySummary]:
        """The books (or films, or people) mentioned anywhere in the library, newest mention
        first, or the most mentioned (in the most episodes) first. A person counts the
        episodes their feed credits them on too."""
        order = (
            "last_at DESC, n.id DESC"
            if sort == "recent"
            else "episodes DESC, count(*) DESC, last_at DESC, n.id DESC"
        )
        rows = self.conn.execute(
            """
            WITH m AS (
                SELECT i.entity_id, i.episode_id,
                    json_extract(i.data, '$.sentiment') = 'recommends' AS recommends,
                    json_extract(i.data, '$.role') AS role
                FROM items i JOIN transcripts r ON r.id = i.transcript_id AND r.is_current
                WHERE i.kind = ? AND NOT i.hidden
                UNION ALL
                SELECT c.entity_id, c.episode_id, 0, c.role FROM credits c
                WHERE ? = 'person'
            )
            SELECT n.id, n.state, n.title, n.author, n.type, n.image,
                count(DISTINCT m.episode_id) AS episodes,
                count(DISTINCT CASE WHEN m.recommends THEN m.episode_id END) AS recommended,
                count(DISTINCT CASE WHEN m.role = 'guest' THEN m.episode_id END) AS guest,
                count(DISTINCT CASE WHEN m.role = 'host' THEN m.episode_id END) AS host,
                max(coalesce(e.published_at, e.created_at)) AS last_at
            FROM entities n JOIN m ON m.entity_id = n.id JOIN episodes e ON e.id = m.episode_id
            WHERE n.kind = ? GROUP BY n.id ORDER BY """  # noqa: S608 - fixed SQL
            + order,
            [kind, kind, kind],
        )
        return [cast("EntitySummary", dict(r)) for r in rows]

    def entity_credits(self, entity_id: int) -> list[CreditRow]:
        """The episodes the person's feeds credit them on, newest first."""
        rows = self.conn.execute(
            "SELECT c.episode_id, e.title AS episode_title, f.title AS feed_title,"
            " e.published_at, coalesce(ei.sha256, fi.sha256) AS artwork, c.role, c.href"
            " FROM credits c JOIN episodes e ON e.id = c.episode_id"
            " JOIN feeds f ON f.id = e.feed_id"
            " LEFT JOIN images ei ON ei.url = e.image"
            " LEFT JOIN images fi ON fi.url = f.image"
            " WHERE c.entity_id = ?"
            " ORDER BY coalesce(e.published_at, e.created_at) DESC, e.id DESC",
            [entity_id],
        )
        return [cast("CreditRow", dict(r)) for r in rows]

    def entity_mentions(self, entity_id: int) -> list[MentionRow]:
        """The book's shown mentions, newest episode first, in the order they come in each."""
        rows = self.conn.execute(
            "SELECT i.id, i.episode_id, e.title AS episode_title, f.title AS feed_title,"  # noqa: S608
            " e.published_at, coalesce(ei.sha256, fi.sha256) AS artwork, i.t, i.quote, i.data,"
            " sp.label, sp.name, sp.guessed"
            f" FROM entities n{self._SHOWN}"
            " JOIN feeds f ON f.id = e.feed_id"
            " LEFT JOIN images ei ON ei.url = e.image"
            " LEFT JOIN images fi ON fi.url = f.image"
            " LEFT JOIN speakers sp ON sp.transcript_id = i.transcript_id"
            " AND sp.label = json_extract(i.data, '$.speaker')"
            " WHERE n.id = ?"
            " ORDER BY coalesce(e.published_at, e.created_at) DESC, e.id DESC, i.t, i.id",
            [entity_id],
        )
        return [
            MentionRow(
                id=r["id"],
                episode_id=r["episode_id"],
                episode_title=r["episode_title"],
                feed_title=r["feed_title"],
                published_at=r["published_at"],
                artwork=r["artwork"],
                t=r["t"],
                quote=r["quote"],
                data=json.loads(r["data"]),
                speaker=None
                if r["label"] is None
                else SpeakerRow(label=r["label"], name=r["name"], guessed=bool(r["guessed"])),
            )
            for r in rows
        ]

    def open_stages(self, episode_id: int, like: str) -> list[str]:
        """The episode's unfinished stages (pending, running or failed) matching the SQL
        pattern `like`, such as 'extract:%'."""
        rows = self.conn.execute(
            "SELECT stage FROM tasks WHERE episode_id = ? AND stage LIKE ? AND status != 'done'"
            " ORDER BY id",
            [episode_id, like],
        )
        return [r[0] for r in rows]

    def failed_stages(self, episode_id: int) -> list[str]:
        """The episode's stages that failed for good."""
        rows = self.conn.execute(
            "SELECT stage FROM tasks WHERE episode_id = ? AND status = 'error' ORDER BY id",
            [episode_id],
        )
        return [r[0] for r in rows]

    # -- settings --------------------------------------------------------------------------

    def setting(self, key: str) -> Any:
        """A stored setting (JSON), or None."""
        row = self.conn.execute("SELECT value FROM settings WHERE key = ?", [key]).fetchone()
        return None if row is None else json.loads(row[0])

    def set_setting(self, key: str, value: Any) -> None:
        self.conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?)"
            " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            [key, json.dumps(value)],
        )

    # -- Web Push subscriptions -------------------------------------------------------------

    def add_push_subscription(self, endpoint: str, keys: Mapping[str, str]) -> None:
        self.conn.execute(
            "INSERT INTO push_subscriptions (endpoint, keys, created_at) VALUES (?, ?, ?)"
            " ON CONFLICT (endpoint) DO UPDATE SET keys = excluded.keys",
            [endpoint, json.dumps(dict(keys)), now()],
        )

    def delete_push_subscription(self, endpoint: str) -> bool:
        cur = self.conn.execute("DELETE FROM push_subscriptions WHERE endpoint = ?", [endpoint])
        return cur.rowcount > 0

    def push_subscriptions(self) -> list[PushSubscriptionRow]:
        rows = self.conn.execute("SELECT * FROM push_subscriptions ORDER BY created_at")
        subs = []
        for row in rows:
            sub = cast("PushSubscriptionRow", dict(row))
            sub["keys"] = json.loads(row["keys"])
            subs.append(sub)
        return subs

    # -- images ----------------------------------------------------------------------------

    def image(self, url: str) -> ImageRow | None:
        row = self.conn.execute("SELECT * FROM images WHERE url = ?", [url]).fetchone()
        return None if row is None else cast("ImageRow", dict(row))

    def save_image(self, url: str, sha256: str | None, fetched_at: str, error: str | None) -> None:
        self.conn.execute(
            "INSERT INTO images (url, sha256, fetched_at, error) VALUES (?, ?, ?, ?)"
            " ON CONFLICT (url) DO UPDATE SET"
            " sha256 = excluded.sha256, fetched_at = excluded.fetched_at, error = excluded.error",
            [url, sha256, fetched_at, error],
        )


_TASK_COLS = "id, episode_id, stage, status, priority, attempts, not_before, last_error, input_ref"
# A task's priority, raised to Up Next's while its episode is in Up Next.
_EFFECTIVE = (
    "max(t.priority, CASE WHEN EXISTS (SELECT 1 FROM queue q WHERE q.episode_id = t.episode_id)"  # noqa: S608 - constants only
    f" THEN {UP_NEXT_PRIORITY} ELSE 0 END)"
)
# Pending tasks of a stage (?1) that may run at a time (?2), from a priority (?3, NULL: any).
_RUNNABLE = (
    "SELECT t.id FROM tasks t JOIN episodes e ON e.id = t.episode_id"  # noqa: S608
    " WHERE t.stage = ? AND t.status = 'pending'"
    " AND (t.not_before IS NULL OR t.not_before <= ?)"
    f" AND {_EFFECTIVE} >= coalesce(?, 0)"
)
# The order work is taken in (design.md §5.3): Transcribe now, Up Next, new episodes, backfill;
# newest first within each.
_ORDER = (
    f"ORDER BY {_EFFECTIVE} DESC, e.published_at IS NULL, e.published_at DESC, t.created_at, t.id"
)


def _episode_conditions(filters: SearchFilters) -> tuple[str, list[Any]]:
    """`filters`' conditions on episode `e`, each starting " AND "."""
    where, params = "", list[Any]()
    if filters.feed_id is not None:
        where += " AND e.feed_id = ?"
        params.append(filters.feed_id)
    if filters.published_from is not None:
        where += " AND e.published_at >= ?"
        params.append(date.fromisoformat(filters.published_from).isoformat())
    if filters.published_to is not None:  # the whole of that day
        where += " AND e.published_at < ?"
        params.append((date.fromisoformat(filters.published_to) + timedelta(days=1)).isoformat())
    return where, params


def _narrow(filters: SearchFilters) -> tuple[str, str, list[Any]]:
    """The joins from segment `s`, and the conditions, that keep to `filters`."""
    joins = " JOIN transcripts r ON r.id = s.transcript_id JOIN episodes e ON e.id = r.episode_id"
    where, params = _episode_conditions(filters)
    if filters.speaker is not None:
        joins += " JOIN speakers k ON k.transcript_id = s.transcript_id AND k.label = s.speaker"
        where += " AND k.name = ? COLLATE NOCASE"
        params.append(filters.speaker)
    return joins, where, params


def _rows[T](rows: Iterable[sqlite3.Row], kind: type[T]) -> list[T]:
    """Fetched rows as their TypedDict (`kind` is only for the type checker)."""
    return [cast("T", dict(row)) for row in rows]


def _feed(row: sqlite3.Row | None) -> FeedRow | None:
    if row is None:
        return None
    feed = cast("FeedRow", dict(row))
    feed["diarize"] = bool(feed["diarize"])
    feed["notify"] = bool(feed["notify"])
    feed["failure_announced"] = bool(feed["failure_announced"])
    feed["speaker_map"] = json.loads(row["speaker_map"])
    return feed
