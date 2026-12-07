"""The Colab session's lifecycle (design.md §5.3): allocate a VM, open the tunnel, install and
start the worker, watch it, and stop the VM.

States: starting → ready → stopping → ended. The scheduler decides when a session starts and
stops; this module only knows how. One session at a time, named `colab.session_name`.
"""

import asyncio
import contextlib
import logging
import shlex
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Unpack

from colabkit import Tunnel, TunnelError

from hearsay.config import Config
from hearsay.db import Database, SessionRow, SessionUpdate, now
from hearsay.errors import HearsayError
from hearsay.gpu.budget import Budget
from hearsay.gpu.bundle import REQUIREMENTS_NAME, Bundle, build_bundle
from hearsay.gpu.cli import Colab, ColabError, ColabNoGpu, Usage
from hearsay.gpu.worker_client import WorkerClient, WorkerError

log = logging.getLogger(__name__)

REMOTE = "/content/hearsay"  # the worker's home on the VM (hearsay_worker.paths)
INBOX = f"{REMOTE}/inbox"
WORKER_APP = "hearsay_worker.app:create_app"  # an app factory: uvicorn --factory
WORKER_MATCH = "hearsay_worker.app:"  # finds the worker in `ps`, however it was started
STARTED_MARKER = "@@hearsay-worker-started"
PORT_WAIT_S = 60  # how long a new worker waits for an old one's port

# Runs in the Colab kernel so the worker inherits its CUDA environment (Phase 0, M0.2). It only
# `Popen`s: an `exec` that prints nothing for a minute can return early (spikes.md §M0.2).
# Settings go in the child's environment, never `exec --env`, which persists in the kernel.
# An old worker is killed outright, and its port waited for, as in Degas.
BOOTSTRAP = f"""
import os, socket, subprocess, sys, time
subprocess.run(["pkill", "-KILL", "-f", {WORKER_MATCH!r}])
def _port_free():
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # as uvicorn binds
        try:
            s.bind(("127.0.0.1", {{port}}))
        except OSError:
            return False
        return True
for _ in range({PORT_WAIT_S * 10}):
    if _port_free():
        break
    time.sleep(0.1)
if _port_free():
    _env = dict(os.environ, PYTHONPATH="{REMOTE}/worker", HEARSAY_WORKER_HOME="{REMOTE}")
    _token = {{token}}
    if _token:
        _env["HF_TOKEN"] = _token
    _log = open("{REMOTE}/worker.log", "ab")
    _p = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "--factory", {WORKER_APP!r}, "--host",
         "127.0.0.1", "--port", "{{port}}"],
        env=_env, cwd="{REMOTE}", stdin=subprocess.DEVNULL, stdout=_log,
        stderr=subprocess.STDOUT, start_new_session=True)
    print("{STARTED_MARKER}", _p.pid)
else:
    print("port {{port}} is still in use {PORT_WAIT_S} s after the old worker was killed")
"""

# The worker's requirements, on top of the image's torch and torchaudio, which the constraints
# pin so the resolver never swaps out CUDA torch (spikes.md §M0.1.7). Once per VM: the hash of
# the requirements is kept beside them.
INSTALL = (
    f"cd {REMOTE} && python3 -m pip install -q uv"
    " && python3 -c 'import torch, torchaudio;"
    ' print(f"torch=={torch.__version__}\\ntorchaudio=={torchaudio.__version__}")\''
    " > constraints.txt"
    f" && python3 -m uv pip install --system -q -c constraints.txt -r worker/{REQUIREMENTS_NAME}"
)
INSTALL_TIMEOUT_S = 900


class SessionError(HearsayError):
    pass


async def ensure_key(key: Path) -> None:
    """Hearsay's own SSH key, generated on first use."""
    if key.exists():  # noqa: ASYNC240 - a stat, once per session start
        return
    key.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    proc = await asyncio.create_subprocess_exec(
        "ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "hearsay", "-f", str(key),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )  # fmt: skip
    out, _ = await proc.communicate()
    if proc.returncode != 0:
        raise SessionError(f"ssh-keygen failed: {out.decode(errors='replace').strip()}")


class Intervals:
    """Timings in seconds (overridable in tests)."""

    health_wait = 300.0  # worker start-up: the first torch import, on a fresh VM


class SessionManager:
    def __init__(  # noqa: PLR0913, PLR0917 - the services it works with
        self,
        config: Config,
        db: Database,
        colab: Colab,
        tunnel_factory: Callable[[], Tunnel],
        worker_factory: Callable[[Tunnel], WorkerClient],
        budget: Budget,
        bundle: Callable[[], Bundle] = build_bundle,
        intervals: Intervals | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.colab = colab
        self.budget = budget
        self._tunnel_factory = tunnel_factory
        self._worker_factory = worker_factory
        self._bundle = bundle
        self.iv = intervals or Intervals()

        self.session: SessionRow | None = None
        self.tunnel: Tunnel | None = None
        self.worker: WorkerClient | None = None
        self.health: dict[str, Any] | None = None
        self.step: str | None = None  # what starting or stopping is doing now, for the UI
        self.on_change: Callable[[], None] = lambda: None  # state or step changed

    # -- state -----------------------------------------------------------------------------

    @property
    def state(self) -> str | None:
        return self.session["state"] if self.session else None

    @property
    def ready(self) -> bool:
        return self.state == "ready" and self.worker is not None

    @property
    def active(self) -> bool:
        return self.state in ("starting", "ready", "stopping")

    def snapshot(self) -> dict[str, Any]:
        return {"session": self.session, "step": self.step, "worker": self.health}

    def _update(self, **fields: Unpack[SessionUpdate]) -> None:
        assert self.session is not None
        self.db.update_session(self.session["id"], **fields)
        self.session = self.db.session(self.session["id"])
        self.on_change()

    def _step(self, text: str | None) -> None:
        self.step = text
        if text:
            log.info("session: %s", text)
        self.on_change()

    # -- start / stop ----------------------------------------------------------------------

    async def start(self, started_by: str) -> None:
        """Allocate a VM (down the GPU list when one isn't available), and start the worker.
        Returns once it's healthy. On failure the VM is stopped and SessionError raised.
        `started_by` records why (the scheduler's rule)."""
        if self.active:
            raise SessionError("A session is already active")
        gpus = self.config.scheduler.gpus
        self.session = self.db.session(self.db.create_session(gpus[0]))
        self._update(started_by=started_by)
        self.health = None
        try:
            await self._allocate(gpus)
            self._step("Connecting")
            await self._connect()
            self._step("Installing the worker")
            await self._install()
            self._step("Starting the worker")
            await self._start_worker()
            self._step("Loading")
            await self._wait_health()
        except asyncio.CancelledError:
            await self._end("cancelled", None, stop_vm=True)
            raise
        except (ColabError, TunnelError, WorkerError, SessionError, OSError) as e:
            log.warning("session start failed: %s", e)
            await self._end("error", f"Session start failed: {e}", stop_vm=True)
            raise SessionError(f"Session start failed: {e}") from e
        self._step(None)
        self._update(state="ready", ready_at=now())
        if self.session is not None:
            log.info("session %d ready on %s", self.session["id"], self.session["gpu"])

    async def _allocate(self, gpus: list[str]) -> None:
        base = await self.budget.read()  # the account before, to tell this VM's rate apart
        last: ColabError | None = None
        for gpu in gpus:
            self._step(f"Allocating a {gpu}")
            self._update(gpu=gpu)
            try:
                await self.colab.new(gpu)
            except ColabNoGpu as e:
                log.info("no %s available: %s", gpu, e)
                last = e
                continue
            self._attribute(base, await self.budget.read())
            return
        assert last is not None
        raise last

    def _attribute(self, base: Usage | None, usage: Usage | None) -> None:
        """This VM's rate is what `colab new` added to the account's, if it added one VM
        (Degas's may have come or gone meanwhile; then the GPU's last known rate stands)."""
        if (
            base is None
            or usage is None
            or usage.assignments != base.assignments + 1
            or usage.rate_per_hour <= base.rate_per_hour
        ):
            log.info("couldn't tell this session's unit rate apart from the account's")
            return
        self._update(unit_rate=round(usage.rate_per_hour - base.rate_per_hour, 3))

    async def stop(self, reason: str) -> None:
        """Shut the worker down and stop the VM."""
        if not self.active or self.session is None:
            return
        self._update(state="stopping")
        self._step("Stopping")
        if self.worker is not None:
            with contextlib.suppress(WorkerError):
                await self.worker.shutdown()
        await self._end(reason, None, stop_vm=True)

    async def fail(self, error: str) -> None:
        """The session can't go on (the VM is gone, or the worker can't be reached)."""
        if not self.active:
            return
        log.error("session failed: %s", error)
        await self._end("error", error, stop_vm=True)

    async def _end(self, reason: str, error: str | None, *, stop_vm: bool) -> None:
        await self._teardown()
        if stop_vm:
            try:
                await self.colab.stop()
            except ColabError as e:
                log.warning("colab stop failed: %s", e)
        self.step = None
        self.health = None
        if self.session is not None:
            self._update(state="ended", ended_at=now(), end_reason=reason, error=error)

    async def _teardown(self) -> None:
        if self.worker is not None:
            await self.worker.aclose()
            self.worker = None
        if self.tunnel is not None:
            await self.tunnel.close()
            self.tunnel = None

    async def aclose(self) -> None:
        """Server shutdown: drop the connection, leave the VM (`recover` deals with it)."""
        await self._teardown()

    async def recover(self) -> bool:
        """After a server (re)start: find the session the last process left (design.md §5.3).

        A ready session whose VM is still there is taken back: the tunnel is opened again and
        the worker checked, and True returned so the scheduler drains it (collecting what the
        worker finished meanwhile). A VM that's gone ends the session; one that was starting
        or stopping, or whose worker doesn't answer, is stopped. Its work was put back in the
        queue already.
        """
        row = self.db.latest_session()
        self.session = row
        self.health = None
        if row is None or row["state"] == "ended":
            return False
        try:
            alive = await self.colab.is_alive()
        except ColabError as e:
            log.warning("colab status failed during recovery: %s", e)
            alive = True  # try to reach it; it's stopped if that fails
        if not alive:
            self._log_reclaim()
            await self._end("lost", "The Colab VM was gone after a server restart", stop_vm=False)
            return False
        if row["state"] != "ready":
            await self._end("server restart", None, stop_vm=True)
            return False
        self._step("Reconnecting")
        if not await self.reconnect():
            await self._end(
                "error", "Couldn't reach the worker after a server restart", stop_vm=True
            )
            return False
        self._step(None)
        log.info("took back session %d on %s after a server restart", row["id"], row["gpu"])
        return True

    def age_s(self) -> float | None:
        """How long ago the session's VM was allocated."""
        if self.session is None:
            return None
        started = datetime.fromisoformat(self.session["started_at"])
        return (datetime.now(UTC) - started).total_seconds()

    def _log_reclaim(self) -> None:
        """Colab took the VM back unasked: its age shows the real lifetime limit over time
        (design.md §5.3, `max_session_hours`)."""
        age = self.age_s()
        if age is not None:
            log.warning("the Colab VM was reclaimed %.2f h after it was allocated", age / 3600)

    async def reclaimed(self) -> None:
        """Colab no longer has the VM."""
        if not self.active:
            return
        self._log_reclaim()
        await self._end("lost", "The Colab VM was reclaimed", stop_vm=False)

    # -- bootstrap -------------------------------------------------------------------------

    async def _connect(self) -> None:
        await ensure_key(self.config.ssh_key)
        tunnel = self._tunnel_factory()
        await tunnel.open()
        self.tunnel = tunnel
        self.worker = self._worker_factory(tunnel)

    async def reconnect(self) -> bool:
        """Re-open the tunnel and check the worker answers. Returns whether it does."""
        await self._teardown()
        try:
            await self._connect()
            assert self.worker is not None
            self.health = await self.worker.health()
        except (TunnelError, WorkerError, SessionError, OSError) as e:
            log.warning("reconnecting to the worker failed: %s", e)
            return False
        return True

    async def is_alive(self) -> bool:
        """Whether Colab still has the VM; True when it can't say."""
        try:
            return await self.colab.is_alive()
        except ColabError as e:
            log.warning("colab status failed: %s", e)
            return True

    async def _install(self) -> None:
        """Upload the bundle if it changed, and install its requirements if they changed."""
        assert self.tunnel is not None
        t = self.tunnel
        bundle = self._bundle()
        current = await t.run(
            f"mkdir -p {INBOX} && cat {REMOTE}/bundle.sha {REMOTE}/deps.sha 2>/dev/null; true"
        )
        have = current.split()
        if bundle.sha256 not in have:
            with tempfile.TemporaryDirectory() as tmp:
                local = Path(tmp) / "bundle.tar"
                local.write_bytes(bundle.data)
                await t.upload(local, f"{REMOTE}/bundle.tar")
            await t.run(
                f"cd {REMOTE} && rm -rf worker && mkdir worker && tar xf bundle.tar -C worker"
                f" && rm bundle.tar && echo {bundle.sha256} > bundle.sha"
            )
        if bundle.requirements_sha256 not in have:
            await t.run(
                f"{INSTALL} && echo {bundle.requirements_sha256} > deps.sha",
                timeout=INSTALL_TIMEOUT_S,
            )

    def _hf_token(self) -> str | None:
        path = self.config.huggingface.token_file
        try:
            token = path.read_text().strip()
        except OSError:
            log.warning("no Hugging Face token at %s: diarization will fail to load", path)
            return None
        return token or None

    async def _start_worker(self) -> None:
        code = BOOTSTRAP.replace("{port}", str(self.config.colab.worker_port)).replace(
            "{token}", repr(self._hf_token())
        )
        out = await self.colab.exec(code, timeout=PORT_WAIT_S + 60)
        if STARTED_MARKER not in out:
            raise SessionError(f"The worker did not start: {out.strip()[-500:]}")

    async def _wait_health(self) -> None:
        assert self.worker is not None
        deadline = time.monotonic() + self.iv.health_wait
        last: Exception | None = None
        while time.monotonic() < deadline:
            try:
                self.health = await self.worker.health(timeout=60)
                return
            except WorkerError as e:
                last = e
                await asyncio.sleep(1)
        log_tail = ""
        if self.tunnel is not None:
            with contextlib.suppress(TunnelError):
                log_tail = await self.tunnel.run(f"tail -n 20 {shlex.quote(REMOTE)}/worker.log")
        raise SessionError(f"The worker did not become healthy: {last}\n{log_tail}".strip())
