"""Pydantic v2 data models for comic manifests, chapters, and pages."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal, Optional

from pydantic import BaseModel, Field

PageStatus = Literal["pending", "done", "failed", "paused_quota", "blocked_safety"]
ChapterStatus = Literal["pending", "crawled", "processed", "paused_quota", "partial_failed"]


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class PageItem(BaseModel):
    """Single comic page metadata and processing status."""

    page_index: int = Field(..., ge=1)
    filename: str
    raw_path: str
    processed_path: str
    width: Optional[int] = None
    height: Optional[int] = None
    status: PageStatus = "pending"
    error_msg: Optional[str] = None


class ChapterItem(BaseModel):
    """Single chapter metadata with immutable physical chapter_code."""

    chapter_index: int = Field(..., ge=1)
    chapter_code: str
    title: str
    source_url: str
    status: ChapterStatus = "pending"
    pages: list[PageItem] = Field(default_factory=list)


class ComicManifest(BaseModel):
    """Top-level manifest.json model stored inside library/<slug>/."""

    comic_id: str
    title: str
    slug: str
    cover_path: Optional[str] = None
    source_url: str
    updated_at: str = Field(default_factory=utc_now_iso)
    chapters: list[ChapterItem] = Field(default_factory=list)
