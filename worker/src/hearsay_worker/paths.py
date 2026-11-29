"""Filesystem layout on the VM."""

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Paths:
    home: Path  # /content/hearsay: bundle, logs, inbox, results

    @property
    def inbox(self) -> Path:
        """Where the server copies prepared audio (the only place /transcribe reads from)."""
        return self.home / "inbox"

    @property
    def results(self) -> Path:
        """Finished transcripts, kept until the server acknowledges them."""
        return self.home / "results"

    def ensure(self) -> None:
        for d in (self.home, self.inbox, self.results):
            d.mkdir(parents=True, exist_ok=True)

    def input_path(self, remote_path: str) -> Path:
        """The audio file `remote_path` names, which must be a file inside the inbox."""
        path = Path(remote_path)
        if not path.is_absolute():
            path = self.inbox / path
        path = path.resolve()
        if not path.is_relative_to(self.inbox.resolve()):
            raise ValueError(f"{remote_path} is not inside {self.inbox}")
        if not path.is_file():
            raise ValueError(f"{remote_path} does not exist")
        return path

    @classmethod
    def from_env(cls) -> "Paths":
        return cls(home=Path(os.environ.get("HEARSAY_WORKER_HOME", "/content/hearsay")))
