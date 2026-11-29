"""The worker bundle: a reproducible tarball of `hearsay_worker` and the requirements the VM
installs for it."""

import hashlib
import io
import tarfile
from dataclasses import dataclass
from pathlib import Path

import hearsay_worker

PACKAGE = Path(hearsay_worker.__file__).parent
# worker/src/hearsay_worker → worker/requirements-worker.txt
REQUIREMENTS = PACKAGE.parents[1] / "requirements-worker.txt"
REQUIREMENTS_NAME = "requirements-worker.txt"


@dataclass(frozen=True)
class Bundle:
    data: bytes
    sha256: str  # of the whole tarball: a changed file means a new upload
    requirements_sha256: str  # of the requirements alone: a change means a new install


def _files(root: Path) -> list[Path]:
    return sorted(
        p
        for p in root.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts and p.suffix not in (".pyc", ".pyo")
    )


def _add(tar: tarfile.TarFile, name: str, data: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = 0o644
    info.mtime = 0
    tar.addfile(info, io.BytesIO(data))


def build_bundle(package: Path = PACKAGE, requirements: Path = REQUIREMENTS) -> Bundle:
    """Tar the package with fixed metadata, so identical sources hash identically."""
    buf = io.BytesIO()
    reqs = requirements.read_bytes()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for path in _files(package):
            _add(tar, f"{package.name}/{path.relative_to(package).as_posix()}", path.read_bytes())
        _add(tar, REQUIREMENTS_NAME, reqs)
    data = buf.getvalue()
    return Bundle(
        data=data,
        sha256=hashlib.sha256(data).hexdigest(),
        requirements_sha256=hashlib.sha256(reqs).hexdigest(),
    )
