"""Names reduced to what tells things apart, so two spellings of one name are one key: the
mentions of a film or a person across episodes, and the people a feed credits
(`podcast:person`), meet by these keys (design.md §6.1, §7.2 `entity_names`)."""

import re
import unicodedata

_ARTICLE = re.compile(r"^(the|a|an)\s+")
_NOT_WORD = re.compile(r"[^\w]+")
_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*://")


def fold(text: str) -> str:
    """No case, accents or punctuation, and single spaces: "Café-Society!" is "cafe society"."""
    t = unicodedata.normalize("NFKD", text)
    t = "".join(c for c in t if not unicodedata.combining(c)).casefold()
    return _NOT_WORD.sub(" ", t).strip()


def title_key(title: str) -> str:
    """A title without its subtitle or leading article: "The Wire: Season 1" is "wire"."""
    t = fold(title.split(":", maxsplit=1)[0])
    return _ARTICLE.sub("", t) or t


def person_key(name: str) -> str:
    """A person's name, folded: "Ezra  Klein" and "ezra klein" are one person."""
    return fold(name)


def url_key(url: str) -> str:
    """A web address as it's told apart: no scheme, "www.", case or trailing slash
    ("https://www.Example.com/show/" is "example.com/show")."""
    u = _SCHEME.sub("", url.strip().casefold())
    u = u.removeprefix("www.")
    return u.rstrip("/.,;")
