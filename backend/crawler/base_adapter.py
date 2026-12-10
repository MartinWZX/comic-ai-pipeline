"""Base classes and data models for comic site adapters."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Optional

from playwright.async_api import Page


@dataclass
class ComicListEntry:
    """Single comic discovered from a site's listing page."""

    title: str
    url: str
    cover_url: Optional[str] = None


@dataclass
class ChapterEntry:
    """Single chapter discovered from a comic's detail page."""

    chapter_index: int
    title: str
    url: str


@dataclass
class ComicDetailResult:
    """Metadata and ordered chapter list for a single comic."""

    title: str
    source_url: str
    cover_url: Optional[str] = None
    chapters: list[ChapterEntry] = field(default_factory=list)


@dataclass
class DryRunReport:
    """Preview result returned by --dry-run without downloading images."""

    title: str
    source_url: str
    chapter_count: int
    first_chapter_title: Optional[str]
    sample_image_urls: list[str] = field(default_factory=list)


class BaseSiteAdapter(ABC):
    """Abstract interface for site-specific or YAML-driven comic adapters."""

    @abstractmethod
    async def fetch_comic_list(self, page: Page) -> list[ComicListEntry]:
        """Collect comic entries from the site's list page."""

    @abstractmethod
    async def fetch_comic_detail(self, page: Page, comic_url: str) -> ComicDetailResult:
        """Collect comic metadata and ordered chapters from a comic detail page."""

    @abstractmethod
    async def fetch_chapter_images(self, page: Page, chapter_url: str) -> list[str]:
        """Collect ordered, deduplicated, normalized image URLs for a chapter."""
