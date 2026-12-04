"""Show selection types and Radio France URL validation."""

import re
from typing import TypedDict
from urllib.parse import urlsplit


class Show(TypedDict):
    slug: str
    url: str
    enabled: bool


class ShowSelection(TypedDict):
    shows: list[str]
    all_enabled: bool
    new_show_url: list[str]


def show_url(url: str) -> Show:
    """Accept only canonical HTTPS Radio France station/podcasts/slug URLs.

    Validate syntax locally; actual show existence is checked by acquisition.
    Refuse credentials, alternate hosts, queries, fragments and ambiguous slugs.
    """
    parsed = urlsplit(url.strip())
    match = re.fullmatch(r'/([a-z0-9]+(?:-[a-z0-9]+)*)/podcasts/([a-z0-9]+(?:-[a-z0-9]+)*)/?', parsed.path)
    if (parsed.scheme != 'https' or parsed.netloc != 'www.radiofrance.fr'
            or parsed.query or parsed.fragment or not match):
        raise ValueError('Use https://www.radiofrance.fr/<station>/podcasts/<show>')
    return {'slug': match[2], 'url': 'https://www.radiofrance.fr' + parsed.path.rstrip('/'), 'enabled': True}


