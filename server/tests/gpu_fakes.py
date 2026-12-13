"""Fakes for the Colab CLI and the SSH tunnel. The worker is the real app, over ASGI, with stub
models, so the server's GPU code is tested against the worker's actual HTTP API, through a
tunnel that can drop and on a VM that Colab can reclaim."""

import asyncio
import shutil
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

import httpx2
from colabkit import Tunnel, TunnelError

from hearsay.config import Config, HuggingFaceConfig, SchedulerConfig
from hearsay.gpu import scheduler, session
from hearsay.gpu.cli import ColabError, ColabNoGpu, Usage
from hearsay.gpu.session import REMOTE, STARTED_MARKER
from hearsay.gpu.worker_client import WorkerClient
from hearsay.services import Services, build_services
from hearsay_worker.app import create_app as create_worker_app
from hearsay_worker.paths import Paths
from hearsay_worker.pipeline import (
    Aligner,
    AsrChunk,
    AsrResult,
    AsrWord,
    Audio,
    Diarizer,
    Engines,
    Progress,
    Turn,
)

from .conftest import FakeWeb, Pushed
from .embed_fakes import FakeEmbedder


class FakeColab:
    session = "hearsay"

    def __init__(self) -> None:
        self.alive = False
        self.calls: list[str] = []
        self.code: list[str] = []  # what each `exec` ran
        self.exec_output = f"{STARTED_MARKER} 123\n"
        self.no_gpu: set[str] = set()  # `new` fails for these
        self.on_new: Callable[[], Awaitable[None]] | None = None  # a fresh VM is needed

    async def new(self, gpu: str | None) -> None:
        self.calls.append(f"new {gpu}")
        if gpu in self.no_gpu:
            raise ColabNoGpu(gpu)
        if self.on_new is not None:
            await self.on_new()
        self.alive = True

    async def stop(self) -> None:
        self.calls.append("stop")
        self.alive = False

    async def is_alive(self) -> bool:
        return self.alive

    async def exec(self, code: str, timeout: float = 120) -> str:
        self.calls.append("exec")
        self.code.append(code)
        if not self.alive:
            raise ColabError("no such session")
        return self.exec_output

    async def usage(self) -> Usage:
        return Usage(100.0, 1.71 if self.alive else 0.0, int(self.alive))

    def proxy_command(self, identity: str) -> str:
        return "true"


@dataclass
class FakeVm:
    """The VM's disk, as far as the tunnel's commands reach it: `/content/hearsay` is the
    worker's home, and the hashes of what was installed."""

    home: Path
    bundle_sha: str | None = None
    deps_sha: str | None = None
    commands: list[str] = field(default_factory=list)
    uploads: list[str] = field(default_factory=list)


class FakeTunnel:
    def __init__(self, vm: FakeVm) -> None:
        self.vm = vm
        self.opened = False
        self.cut = asyncio.Event()  # set when it closes: requests through it fail

    @property
    def local_port(self) -> int:
        return 1

    async def open(self) -> None:
        self.opened = True

    async def close(self) -> None:
        self.drop()

    def drop(self) -> None:
        """The connection dies: what's in flight through it fails, and so does what follows."""
        self.opened = False
        self.cut.set()

    async def is_open(self) -> bool:
        return self.opened

    async def run(self, command: str, timeout: float = 120) -> str:
        if not self.opened:
            raise TunnelError("closed")
        self.vm.commands.append(command)
        if command.startswith("mkdir"):
            return "\n".join(s for s in (self.vm.bundle_sha, self.vm.deps_sha) if s)
        for name in ("bundle", "deps"):
            marker = f"> {name}.sha"
            if marker in command:
                sha = command.split(marker, maxsplit=1)[0].rsplit("echo ", maxsplit=1)[-1].strip()
                setattr(self.vm, f"{name}_sha", sha)
        return ""

    async def upload(self, local: Path, remote: str) -> None:
        if not self.opened:
            raise TunnelError("closed")
        self.vm.uploads.append(remote)
        if remote.startswith(f"{REMOTE}/inbox/"):
            dest = self.vm.home / Path(remote).relative_to(REMOTE)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(local, dest)


class TunnelTransport(httpx2.AsyncBaseTransport):
    """The worker app, reached through a tunnel: nothing gets through once it has dropped,
    and a request waiting on it (a job's event stream) fails when it drops."""

    def __init__(self, app: httpx2.AsyncBaseTransport, tunnel: FakeTunnel) -> None:
        self.app = app
        self.tunnel = tunnel

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        if not self.tunnel.opened:
            raise httpx2.ConnectError("the tunnel is closed")
        answer = asyncio.ensure_future(self.app.handle_async_request(request))
        cut = asyncio.ensure_future(self.tunnel.cut.wait())
        await asyncio.wait({answer, cut}, return_when=asyncio.FIRST_COMPLETED)
        cut.cancel()
        if answer.done():
            return answer.result()
        answer.cancel()
        await asyncio.gather(answer, return_exceptions=True)
        raise httpx2.ReadError("the tunnel dropped")


# ── stub models ──────────────────────────────────────────────────────────────────────────────


def words(text: str, start: float = 0.0, step: float = 0.5) -> list[AsrWord]:
    return [
        AsrWord(f" {w}", start + n * step, start + n * step + step * 0.8, 0.9)
        for n, w in enumerate(text.split())
    ]


@dataclass
class StubAsr:
    chunks: list[AsrChunk]
    fail: str | None = None
    name: str = "stub/asr"
    languages: list[str | None] = field(default_factory=list)
    # While `hold` is set, a job waits mid-ASR (`entered` says one has) until `release`.
    hold: bool = False
    entered: threading.Event = field(default_factory=threading.Event)
    release: threading.Event = field(default_factory=threading.Event)

    def transcribe(self, audio: Audio, language: str | None, progress: Progress) -> AsrResult:
        self.languages.append(language)
        if self.hold:
            self.entered.set()
            self.release.wait(10)
        if self.fail:
            raise RuntimeError(self.fail)
        progress(1.0)
        return AsrResult(language or "en", self.chunks)


@dataclass
class StubDiarizer:
    turns: list[Turn]
    name: str = "stub/diarize"

    def diarize(self, audio: Audio, num_speakers: int | None, progress: Progress) -> list[Turn]:
        progress(1.0)
        return self.turns


def stub_engines(asr: StubAsr, diarizer: Diarizer) -> Engines:
    def decode(path: Path) -> Audio:
        assert path.read_bytes()[:4] == b"OggS"  # the prepared Opus file arrived
        return Audio(path=path, duration_s=3.0, samples=None)

    aligner: Aligner | None = None
    return Engines(
        decode=decode,
        asr=lambda: asr,
        aligner=(lambda: aligner) if aligner else None,
        diarizer=lambda: diarizer,
    )


# ── the harness ──────────────────────────────────────────────────────────────────────────────


class FastSession(session.Intervals):
    health_wait = 5


class FastScheduler(scheduler.Intervals):
    tick = 0.02
    start_backoff = 3600


class Gpu:
    """Services wired to a fake Colab whose VM runs the real worker app."""

    def __init__(self, tmp_path: Path, web: FakeWeb) -> None:
        self.tmp_path = tmp_path
        self.colab = FakeColab()
        self.asr = StubAsr([AsrChunk(0, 3, words("Hello there. Welcome back to the show."))])
        self.diarizer = StubDiarizer([Turn(0, 1.2, "A"), Turn(1.2, 3.0, "B")])
        self.worker_exits = 0
        self.vms = 0
        self._new_vm()
        self._stack: AsyncExitStack | None = None
        token = tmp_path / "hf-token"
        token.write_text("hf_test_token\n")
        self.config = Config(
            data_dir=tmp_path / "data",
            web_dist=tmp_path / "no-web",
            scheduler=SchedulerConfig(idle_grace_minutes=0, gpus=["T4", "L4"]),
            huggingface=HuggingFaceConfig(token_file=token),
        )
        key = self.config.ssh_key
        key.parent.mkdir(parents=True)
        key.write_text("fake key")
        self.web = web
        self.tunnels: list[FakeTunnel] = []
        self.pushed = Pushed()

    def _new_vm(self) -> None:
        self.vms += 1
        self.vm = FakeVm(home=self.tmp_path / f"vm{self.vms}")
        self.worker_paths = Paths(home=self.vm.home)
        self.worker_app = create_worker_app(
            self.worker_paths, stub_engines(self.asr, self.diarizer), self._exit
        )

    def _exit(self) -> None:
        self.worker_exits += 1

    async def worker_up(self) -> None:
        """The VM's worker process (its lifespan), until the test ends."""
        assert self._stack is not None
        await self._stack.enter_async_context(
            self.worker_app.router.lifespan_context(self.worker_app)
        )

    def reclaim(self) -> None:
        """Colab takes the VM back: its tunnel dies, and the next `new` gets a fresh VM, whose
        worker knows nothing of the old one's jobs."""
        self.colab.alive = False
        for t in self.tunnels:
            t.drop()

        async def fresh() -> None:
            self.colab.on_new = None
            self._new_vm()
            await self.worker_up()

        self.colab.on_new = fresh

    def tunnel(self) -> Tunnel:
        t = FakeTunnel(self.vm)
        self.tunnels.append(t)
        return t

    def worker(self, tunnel: Tunnel) -> WorkerClient:
        assert isinstance(tunnel, FakeTunnel)
        app = httpx2.ASGITransport(app=self.worker_app)
        return WorkerClient("http://worker", transport=TunnelTransport(app, tunnel))

    def build(self) -> Services:
        svc = build_services(
            self.config,
            self.web.client(),
            background=False,
            colab=self.colab,
            tunnel_factory=self.tunnel,
            worker_factory=self.worker,
            embedder=FakeEmbedder(),
            push_sender=self.pushed,
        )
        svc.sessions.iv = FastSession()
        svc.transcriber.iv = FastScheduler()
        return svc

    @asynccontextmanager
    async def vm_up(self) -> AsyncIterator[None]:
        """The worker app's lifespan (each VM's, once there are several)."""
        async with AsyncExitStack() as stack:
            self._stack = stack
            await self.worker_up()
            try:
                yield
            finally:
                self.asr.release.set()  # a job left waiting ends with the test
                self._stack = None

    @asynccontextmanager
    async def server(self) -> AsyncIterator[Services]:
        """Services whose runners all run (inside `vm_up`): one server process."""
        svc = self.build()
        await svc.start_runners()
        try:
            yield svc
        finally:
            await svc.stop()

    @asynccontextmanager
    async def running(self) -> AsyncIterator[Services]:
        """The worker app's lifespan, and services whose runners all run."""
        async with self.vm_up(), self.server() as svc:
            yield svc
