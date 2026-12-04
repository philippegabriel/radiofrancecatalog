"""Episode metadata shared by download and database operations."""

from typing import TypedDict


class CatalogueRow(TypedDict):
    show: str
    published_iso: str
    published_ts: int
    title: str
    description: str
    web_url: str
    podcast_title: str
    podcast_url: str
    player_url: str
    id: str


