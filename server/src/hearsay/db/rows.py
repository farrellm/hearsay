"""The rows the metadata store returns: plain dicts, typed.

They are what the API sends, so a route may add to one, but nothing here is renamed on the
way out.
"""

from dataclasses import dataclass
from typing import Any, Literal, TypedDict

Policy = Literal["auto", "manual"]
Source = Literal["rss", "folder"]  # a feed, or a folder of audio files (design.md §4.1)
EpisodeOrder = Literal["date", "name"]
TaskStatus = Literal["pending", "running", "done", "error"]
SessionState = Literal["starting", "ready", "stopping", "ended"]


class PersonRow(TypedDict):
    name: str
    role: str | None
    href: str | None


class FeedRow(TypedDict):
    id: int
    url: str
    title: str | None
    author: str | None
    description: str | None
    link: str | None
    image: str | None  # the remote URL; the cached copy is `artwork` in summaries
    language: str | None
    etag: str | None
    last_modified: str | None
    last_polled_at: str | None
    next_poll_at: str | None
    first_polled_at: str | None
    poll_interval_min: int | None
    policy: Policy
    backfill_n: int
    diarize: bool
    # Default names for diarization labels ({"S0": "Dana"}), guessed on its episodes.
    speaker_map: dict[str, str]
    language_override: str | None
    podcast_guid: str | None
    default_speed: float | None
    audio_keep_days: int | None
    error: str | None
    created_at: str
    notify: bool  # announce its new transcripts (Web Push)
    failing_since: str | None  # when the polls now failing began
    failure_announced: bool
    source: Source
    episode_order: EpisodeOrder


class FeedUpdate(TypedDict, total=False):
    url: str
    title: str | None
    author: str | None
    description: str | None
    link: str | None
    image: str | None
    language: str | None
    etag: str | None
    last_modified: str | None
    last_polled_at: str | None
    next_poll_at: str | None
    first_polled_at: str | None
    policy: Policy
    diarize: bool
    speaker_map: str  # JSON
    default_speed: float | None
    audio_keep_days: int | None
    podcast_guid: str | None
    error: str | None
    notify: bool
    failing_since: str | None
    failure_announced: bool
    source: Source
    episode_order: EpisodeOrder


class FeedSummary(TypedDict):
    """A show in the Library list."""

    id: int
    url: str
    title: str | None
    author: str | None
    artwork: str | None  # cached image hash
    policy: Policy
    source: Source
    error: str | None
    episode_count: int
    unplayed: int
    newest_title: str | None
    newest_published_at: str | None


class EpisodeFields(TypedDict):
    """What a feed says about an episode."""

    guid: str
    title: str | None
    description: str | None
    link: str | None
    published_at: str | None
    enclosure_url: str
    enclosure_type: str | None
    enclosure_length: int | None
    duration_s: float | None
    image: str | None
    chapters_url: str | None
    feed_transcript_url: str | None
    feed_transcript_type: str | None
    persons: list[PersonRow]


class EpisodeRow(TypedDict):
    """The parts of an episode the pipeline works from."""

    id: int
    feed_id: int
    title: str | None
    enclosure_url: str
    enclosure_type: str | None
    duration_s: float | None
    audio_sha256: str | None
    audio_path: str | None  # relative to the data directory
    audio_size: int | None
    audio_url: str | None
    audio_type: str | None
    audio_changes: int
    state: str
    error: str | None
    source: Source  # its show's
    copied_stat: str | None  # a folder show's file as copied: "<size>:<mtime_ns>"


class EpisodeUpdate(TypedDict, total=False):
    duration_s: float | None
    audio_sha256: str | None
    audio_path: str | None
    audio_size: int | None
    audio_url: str | None
    audio_type: str | None
    audio_changes: int
    state: str
    error: str | None
    sort_key: str | None
    file_stat: str | None
    copied_stat: str | None


class EpisodeSummary(TypedDict):
    """An episode in a show's list."""

    id: int
    title: str | None
    published_at: str | None
    duration_s: float | None
    state: str
    error: str | None  # why its latest stage failed
    artwork: str | None
    stage: str | None  # the stage of its latest task (where it is in the pipeline)
    task: TaskStatus | None  # that task's status; None if nothing was ever queued
    finished: bool


class TaskRow(TypedDict):
    id: int
    episode_id: int
    stage: str
    status: TaskStatus
    priority: int
    attempts: int  # failed runs so far
    not_before: str | None  # a retry waits until then
    last_error: str | None
    input_ref: str | None  # what a finished run worked on (design.md §7.2)


class SessionRow(TypedDict):
    id: int
    gpu: str
    state: SessionState
    started_at: str
    ready_at: str | None
    ended_at: str | None
    end_reason: str | None
    error: str | None
    unit_rate: float | None  # compute units an hour, as `colab usage` showed it added
    audio_minutes_processed: float
    started_by: str | None  # now, manual, backlog, waited


class SessionUpdate(TypedDict, total=False):
    gpu: str
    state: SessionState
    unit_rate: float
    started_by: str
    ready_at: str | None
    ended_at: str | None
    end_reason: str | None
    error: str | None


class TranscriptRow(TypedDict):
    """A stored transcript version (the words are in its file)."""

    id: int
    episode_id: int
    version: int
    engine: str  # JSON spec.Engine
    language: str | None
    path: str  # relative to the data directory
    word_count: int | None
    duration_s: float | None
    created_at: str
    is_current: bool


class NewTranscript(TypedDict):
    episode_id: int
    version: int
    engine: str  # JSON spec.Engine
    language: str | None
    path: str
    word_count: int
    duration_s: float
    gpu: str | None  # the GPU it ran on, and for how long (the real-time factor, §8.4)
    gpu_seconds: float | None


class SpeakerRow(TypedDict):
    """A transcript's speaker: its diarization label, and the name given to it, if any."""

    label: str  # "S0", "S1", …
    name: str | None
    guessed: bool  # a default from the show, not confirmed by you


class SegmentFields(TypedDict):
    i: int
    start: float
    end: float
    speaker: str | None
    text: str


class ImageRow(TypedDict):
    url: str
    sha256: str | None
    fetched_at: str
    error: str | None


class PlaybackRow(TypedDict):
    position_s: float
    speed: float | None  # None: the show's default speed
    finished: bool
    updated_at: str


class EpisodeDetail(TypedDict):
    """An episode as the episode screen and the player show it."""

    id: int
    feed_id: int
    feed_title: str | None
    title: str | None
    description: str | None  # HTML, sanitized by feedparser
    link: str | None
    published_at: str | None
    duration_s: float | None
    artwork: str | None
    state: str
    error: str | None
    stage: str | None  # the stage of its latest task (where it is in the pipeline)
    task: TaskStatus | None  # that task's status; None if nothing was ever queued
    now: bool  # that task is queued for Transcribe now
    # While that task waits to be tried again: why its last run failed, and when it's due
    # (None once that's past).
    last_error: str | None
    retry_at: str | None
    downloaded: bool  # the audio is stored here, not streamed from the show's host
    source: Source  # its show's: a folder show's episode plays from the folder instead
    enclosure_url: str
    copied_stat: str | None
    chapters_url: str | None
    chapters: str | None  # JSON [{start, title}]; None: not fetched yet
    default_speed: float | None  # the show's
    playback: PlaybackRow | None
    in_queue: bool


class QueueItem(TypedDict):
    """An episode in Up Next."""

    id: int
    feed_id: int
    feed_title: str | None
    title: str | None
    published_at: str | None
    duration_s: float | None
    artwork: str | None
    position_s: float  # where playback is
    finished: bool


class ExpiredAudio(TypedDict):
    """A played episode's stored audio that its show keeps no longer (design.md §7.3)."""

    id: int
    audio_path: str
    audio_sha256: str | None


class WorkRow(TypedDict):
    """An episode on its way to a transcript: its open download, prepare or transcribe task,
    in the order the pipeline takes them (design.md §5.3)."""

    task_id: int
    episode_id: int
    feed_id: int
    stage: str
    status: TaskStatus  # pending or running
    priority: int  # raised to Up Next's while the episode is in Up Next
    not_before: str | None
    created_at: str
    title: str | None
    feed_title: str | None
    duration_s: float | None


@dataclass(frozen=True)
class SearchFilters:
    """What a search is narrowed to (design.md §8.1): one show, episodes published in a date
    range (ISO dates, both ends included), and lines said by a speaker of a given name."""

    feed_id: int | None = None
    published_from: str | None = None
    published_to: str | None = None
    speaker: str | None = None

    def __bool__(self) -> bool:
        return any(
            v is not None
            for v in (self.feed_id, self.published_from, self.published_to, self.speaker)
        )


class HitDetail(TypedDict):
    id: int
    start: float
    end: float
    speaker: str | None  # the label (S0); name and guessed come from `speakers`
    name: str | None
    guessed: bool | None


class HitEpisode(TypedDict):
    id: int
    feed_id: int
    feed_title: str | None
    title: str | None
    published_at: str | None
    duration_s: float | None
    artwork: str | None


class ChunkFields(TypedDict):
    """A chunk of a transcript to store, with its embedding (design.md §5.2)."""

    first: int  # its segments' `i`, first to last
    last: int
    start: float
    end: float
    text: str  # what the embedder read
    embedding: bytes  # float32, unit length


class ChunkHit(TypedDict):
    id: int
    episode_id: int
    transcript_id: int
    first: int
    last: int
    start: float
    end: float


class ChunkSegment(TypedDict):
    id: int
    i: int
    start: float
    end: float
    text: str


class ItemFields(TypedDict):
    """A mention to store (design.md §6.1): the kind's own fields in `data`."""

    key: str  # its normalized name (a book's title), for matching across re-runs
    data: dict[str, Any]
    t: float
    quote: str


class ItemRow(TypedDict):
    """A mention as the episode screen shows it."""

    id: int
    kind: str
    t: float  # on the current transcript
    quote: str
    data: dict[str, Any]


# A book is 'pending' until looked up on Open Library, then 'resolved' or 'unresolved'.
# Every other kind has nothing to look up in, so it's 'named' (known by its name) from the
# start.
EntityState = Literal["pending", "resolved", "unresolved", "named"]
Sort = Literal["recent", "mentions"]


class Work(TypedDict):
    """A book on Open Library: one of its works, as a lookup finds it."""

    ref: str  # the work's key, "/works/OL123W"
    title: str
    author: str | None
    year: int | None  # first published
    cover: int | None  # Open Library's cover id


class EntityRow(TypedDict):
    """A book, film or person (design.md §7.2 `entities`), as looked up so far."""

    id: int
    kind: str
    state: EntityState
    title: str  # a person's name
    author: str | None  # a film's creator
    type: str | None  # a film's type ("film", "show", ...)
    ref: str | None
    year: int | None
    cover: int | None
    image: str | None  # the cached cover's hash
    candidates: list[Work]  # an unresolved book's likeliest works; else empty
    attempts: int


class EntitySummary(TypedDict):
    """A row of the Books tab (or Media, or People): a book and how often it comes up."""

    id: int
    state: EntityState
    title: str
    author: str | None
    type: str | None
    image: str | None
    episodes: int  # episodes mentioning it (or, for a person, crediting them)
    recommended: int  # of those, the ones where someone recommends it (books)
    guest: int  # of those, the ones they're a guest on (people)
    host: int  # of those, the ones they host (people)
    last_at: str | None  # the newest of those episodes' publication


class MentionRow(TypedDict):
    """A mention as a book's page lists it: its episode, moment and who brought it up."""

    id: int
    episode_id: int
    episode_title: str | None
    feed_title: str | None
    published_at: str | None
    artwork: str | None
    t: float
    quote: str
    data: dict[str, Any]
    speaker: SpeakerRow | None  # the transcript's speaker it's by, named as the episode names it


class CreditRow(TypedDict):
    """An episode a feed credits a person on (`podcast:person`), as their page lists it."""

    episode_id: int
    episode_title: str | None
    feed_title: str | None
    published_at: str | None
    artwork: str | None
    role: str | None
    href: str | None


class PushSubscriptionRow(TypedDict):
    """A device subscribed to Web Push."""

    endpoint: str
    keys: dict[str, str]  # p256dh, auth
    created_at: str


class TranscribedRow(TypedDict):
    """An episode a session transcribed, for the "N new episodes transcribed" notification."""

    id: int
    title: str | None
    feed_id: int
    feed_title: str | None


class FailingFeed(TypedDict):
    """A show whose polls have failed for a while, not yet announced."""

    id: int
    title: str | None
    url: str
    error: str | None
    failing_since: str
