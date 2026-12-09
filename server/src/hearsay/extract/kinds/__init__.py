"""The kinds of mention extraction looks for (design.md §6.1): a registry of modules, each
with a schema, a prompt and a normalizer (`base.Kind`). Adding a kind is adding a module
here; its `extract:<kind>` stage then scans the whole library for it in the background.
"""

from hearsay.extract.kinds import book
from hearsay.extract.kinds.base import Found, Kind

KINDS: dict[str, Kind] = {k.name: k for k in (book.KIND,)}

__all__ = ["KINDS", "Found", "Kind"]
