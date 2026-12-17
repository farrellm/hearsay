"""Wiring of the server's long-lived components."""

import asyncio
import contextlib
from collections.abc import Callable
from dataclasses import dataclass, field

import httpx2
from colabkit import SshTunnel, Tunnel

from hearsay.config import Config, apply_settings
from hearsay.db import Database
from hearsay.events import EventBus
from hearsay.extract.hosted import AnthropicProvider
from hearsay.extract.kinds import KINDS
from hearsay.extract.provider import Provider
from hearsay.extract.resolve import Resolver
from hearsay.extract.stage import Extracts
from hearsay.feeds.fetch import http_client
from hearsay.feeds.folder import Folders
from hearsay.feeds.service import Feeds
from hearsay.gpu.budget import Budget
from hearsay.gpu.cli import Colab, ColabCli
from hearsay.gpu.scheduler import Transcriber
from hearsay.gpu.session import SessionManager
from hearsay.gpu.worker_client import WorkerClient
from hearsay.media.download import AudioStore
from hearsay.media.images import ImageCache
from hearsay.media.retention import Retention
from hearsay.push import Push, Sender
from hearsay.search.embedder import Embedder, OnnxEmbedder
from hearsay.search.index import Indexes
from hearsay.search.vectors import VectorIndex
from hearsay.tasks import Downloads, Prepares
from hearsay.transcripts import TranscriptStore


@dataclass
class Services:
    config: Config
    db: Database
    bus: EventBus
    http: httpx2.AsyncClient
    images: ImageCache
    feeds: Feeds
    audio: AudioStore
    downloads: Downloads
    prepares: Prepares
    transcripts: TranscriptStore
    budget: Budget
    sessions: SessionManager
    transcriber: Transcriber
    embedder: Embedder
    indexes: Indexes
    vectors: VectorIndex
    resolver: Resolver
    push: Push
    retention: Retention
    # One runner per kind of mention; none when no extraction provider is configured.
    extracts: list[Extracts] = field(default_factory=list)
    # Run the poller, the stage runners and the GPU scheduler (tests drive them themselves).
    background: bool = True
    _tasks: list[asyncio.Task[None]] = field(default_factory=list)

    async def start(self) -> None:
        if self.background:
            await self.start_runners()

    async def start_runners(self) -> None:
        for runner in (
            self.feeds.run,
            self.downloads.run,
            self.prepares.run,
            self.transcriber.run,
            self.indexes.run,
            *(e.run for e in self.extracts),
            self.resolver.run,
            self.retention.run,
        ):
            self._tasks.append(asyncio.create_task(runner()))

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._tasks.clear()
        await self.push.drain()  # what the session's end announced
        await self.sessions.aclose()
        await self.feeds.aclose()
        await self.http.aclose()
        self.db.close()


def build_services(  # noqa: PLR0913 - tests replace the outside world, piece by piece
    config: Config,
    http: httpx2.AsyncClient | None = None,
    *,
    background: bool = True,
    colab: Colab | None = None,
    tunnel_factory: Callable[[], Tunnel] | None = None,
    worker_factory: Callable[[Tunnel], WorkerClient] | None = None,
    embedder: Embedder | None = None,
    provider: Provider | None = None,
    push_sender: Sender | None = None,
) -> Services:
    config.data_dir.mkdir(parents=True, exist_ok=True)
    db = Database(config.db_path)
    apply_settings(config, db)  # what the Session sheet changed, over hearsay.toml
    bus = EventBus()
    http = http or http_client()
    images = ImageCache(db, config.data_dir / "images", http)
    audio = AudioStore(config.data_dir)
    transcripts = TranscriptStore(db, config.data_dir)
    cli = colab or ColabCli(config.colab.binary, config.colab.session_name, config.colab.auth)

    def ssh_tunnel() -> Tunnel:
        return SshTunnel(
            cli.proxy_command(str(config.ssh_key)),
            config.ssh_key,
            remote_port=config.colab.worker_port,
            log_file=config.data_dir / "ssh.log",
            name=config.colab.session_name,
        )

    def worker_client(tunnel: Tunnel) -> WorkerClient:
        return WorkerClient(f"http://127.0.0.1:{tunnel.local_port}")

    budget = Budget(config, db, cli)
    push = Push(db, budget, config.vapid_key_file, config.push.subject, send=push_sender)
    budget.on_read = push.check_budget
    sessions = SessionManager(
        config, db, cli, tunnel_factory or ssh_tunnel, worker_factory or worker_client, budget
    )
    # Work queued anywhere in the pipeline wakes every runner, and changes what the Session
    # sheet shows; the runners are built after this.
    wake: list[Callable[[], None]] = []

    def queued() -> None:
        for w in wake:
            w()

    def changed(episode_id: int) -> None:
        """An episode moved along the pipeline: the app fetches it (and its show) again."""
        episode = db.episode(episode_id)
        if episode is not None:
            bus.publish({"type": "episode", "id": episode_id, "feed": episode["feed_id"]})
        transcriber.announce()

    def polled() -> None:
        """A poll (or your pick) added episodes or queued work: the show lists change."""
        bus.publish({"type": "feeds"})
        queued()

    folders = Folders(config.folders.roots, config.folders.scan_settle_s)
    downloads = Downloads(db, http, audio, queued, changed, folders=folders)
    prepares = Prepares(db, audio, queued, changed)
    transcriber = Transcriber(
        config,
        db,
        sessions,
        audio,
        transcripts,
        budget,
        bus,
        queued,
        changed,
        ended=push.session_ended,
    )
    embedder = embedder or OnnxEmbedder()
    if provider is None and config.anthropic.api_key_file is not None:
        provider = AnthropicProvider.from_key_file(
            config.anthropic.api_key_file, config.anthropic.model
        )
    resolver = Resolver(db, http, images, lambda: bus.publish({"type": "books"}))

    def scanned(episode_id: int) -> None:
        """A scan finished (or failed): new names of books get looked up."""
        changed(episode_id)
        resolver.wake()

    extracts = (
        [Extracts(db, kind, provider, queued, scanned) for kind in KINDS.values()]
        if provider is not None
        else []
    )
    indexes = Indexes(db, embedder, queued, changed, then=[e.stage for e in extracts])
    wake.extend(
        [
            downloads.wake,
            prepares.wake,
            transcriber.wake,
            indexes.wake,
            *(e.wake for e in extracts),
            transcriber.announce,
        ]
    )
    return Services(
        config=config,
        db=db,
        bus=bus,
        http=http,
        images=images,
        feeds=Feeds(db, http, images, folders=folders, queued=polled, polled=push.check_feeds),
        audio=audio,
        downloads=downloads,
        prepares=prepares,
        transcripts=transcripts,
        budget=budget,
        sessions=sessions,
        transcriber=transcriber,
        embedder=embedder,
        indexes=indexes,
        vectors=VectorIndex(db, embedder.model),
        resolver=resolver,
        push=push,
        retention=Retention(db, audio, changed),
        extracts=extracts,
        background=background,
    )
