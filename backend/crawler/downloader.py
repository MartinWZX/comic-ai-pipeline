"""Ordered, session-sharing image downloader with Pillow validation and EXIF transpose."""

from __future__ import annotations

import asyncio
import os
from io import BytesIO
from pathlib import Path
from typing import Optional

from PIL import Image, ImageOps
from playwright.async_api import BrowserContext

from backend.core.logger import get_logger
from backend.core.manifest_manager import to_posix_relpath
from backend.core.schemas import PageItem

logger = get_logger("downloader")

_FORMAT_TO_EXT = {
    "JPEG": ("jpg", "JPEG"),
    "JPG": ("jpg", "JPEG"),
    "PNG": ("png", "PNG"),
    "WEBP": ("webp", "WEBP"),
}


def _normalize_image_to_rgb(img: Image.Image) -> tuple[Image.Image, str, str]:
    """Apply EXIF transpose, detect format, and normalize color mode to RGB."""
    orig_format = (img.format or "PNG").upper()
    ext, save_format = _FORMAT_TO_EXT.get(orig_format, ("png", "PNG"))

    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[3])
        rgb = bg
    elif img.mode != "RGB":
        rgb = img.convert("RGB")
    else:
        rgb = img
    return rgb, ext, save_format


def _find_existing_valid_raw(raw_chapter_dir: Path, page_index: int) -> Optional[tuple[Path, int, int]]:
    """Return (path, width, height) if a valid raw image already exists for page_index."""
    stem = f"{page_index:04d}"
    for ext in ("jpg", "png", "webp", "jpeg"):
        candidate = raw_chapter_dir / f"{stem}.{ext}"
        if candidate.is_file() and candidate.stat().st_size > 0:
            try:
                with Image.open(candidate) as im:
                    im.load()
                    w, h = im.size
                    if w > 0 and h > 0:
                        return candidate, w, h
            except Exception:
                continue
    return None


def _save_image_atomic(img: Image.Image, target: Path, save_format: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f"{target.name}.tmp.{os.getpid()}")
    try:
        save_kwargs: dict[str, object] = {}
        if save_format == "JPEG":
            save_kwargs["quality"] = 95
        img.save(tmp_path, format=save_format, **save_kwargs)
        os.replace(tmp_path, target)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


async def _fetch_bytes_with_retries(
    context: BrowserContext,
    url: str,
    referer: str,
    retries: int = 3,
    timeout_ms: int = 30000,
) -> bytes:
    """Download image bytes using Playwright's shared BrowserContext request client."""
    last_error: Optional[Exception] = None
    for attempt in range(1, retries + 1):
        try:
            resp = await context.request.get(
                url,
                headers={"Referer": referer},
                timeout=timeout_ms,
            )
            if not resp.ok:
                raise RuntimeError(f"HTTP {resp.status} for {url}")
            body = await resp.body()
            if not body:
                raise RuntimeError(f"Empty response body for {url}")
            return body
        except Exception as exc:
            last_error = exc
            if attempt < retries:
                await asyncio.sleep(0.5 * attempt)
    raise RuntimeError(f"Failed to download {url} after {retries} attempts: {last_error}")


async def download_cover_image(
    context: BrowserContext,
    cover_url: str,
    referer: str,
    comic_dir: Path,
    timeout_ms: int = 30000,
) -> Optional[str]:
    """Download and normalize comic cover image into comic_dir/cover.<ext>."""
    for ext in ("jpg", "png", "webp"):
        existing = comic_dir / f"cover.{ext}"
        if existing.is_file() and existing.stat().st_size > 0:
            try:
                with Image.open(existing) as im:
                    im.load()
                return to_posix_relpath(existing, comic_dir)
            except Exception:
                pass

    try:
        data = await _fetch_bytes_with_retries(
            context=context,
            url=cover_url,
            referer=referer,
            retries=3,
            timeout_ms=timeout_ms,
        )
        with Image.open(BytesIO(data)) as raw_im:
            raw_im.load()
            rgb, ext, save_format = _normalize_image_to_rgb(raw_im)
        target = comic_dir / f"cover.{ext}"
        _save_image_atomic(rgb, target, save_format)
        return to_posix_relpath(target, comic_dir)
    except Exception as exc:
        logger.warning("Failed to download cover %s: %s", cover_url, exc)
        return None


async def download_chapter_images(
    context: BrowserContext,
    chapter_url: str,
    image_urls: list[str],
    comic_dir: Path,
    chapter_code: str,
    concurrency: int = 4,
    timeout_ms: int = 30000,
) -> list[PageItem]:
    """Download an ordered list of chapter images while strictly preserving reading order.

    Order guarantee: URLs are bound to 1-based page_index BEFORE any concurrent download starts,
    and saved as 4-digit zero-padded filenames (`0001.jpg`, `0002.png`, ...).
    """
    ordered_tasks: list[tuple[int, str]] = list(enumerate(image_urls, start=1))
    raw_chapter_dir = comic_dir / "raw" / chapter_code
    raw_chapter_dir.mkdir(parents=True, exist_ok=True)
    sem = asyncio.Semaphore(max(1, concurrency))

    async def _download_one(page_index: int, url: str) -> PageItem:
        existing = _find_existing_valid_raw(raw_chapter_dir, page_index)
        if existing is not None:
            existing_path, w, h = existing
            return PageItem(
                page_index=page_index,
                filename=existing_path.name,
                raw_path=to_posix_relpath(existing_path, comic_dir),
                processed_path=f"processed/{chapter_code}/{page_index:04d}.png",
                width=w,
                height=h,
                status="pending",
            )

        async with sem:
            last_err: Optional[Exception] = None
            for attempt in range(1, 4):
                try:
                    data = await _fetch_bytes_with_retries(
                        context=context,
                        url=url,
                        referer=chapter_url,
                        retries=1,
                        timeout_ms=timeout_ms,
                    )
                    with Image.open(BytesIO(data)) as raw_im:
                        raw_im.load()
                        rgb, ext, save_format = _normalize_image_to_rgb(raw_im)
                        width, height = rgb.size
                    filename = f"{page_index:04d}.{ext}"
                    target = raw_chapter_dir / filename
                    _save_image_atomic(rgb, target, save_format)
                    return PageItem(
                        page_index=page_index,
                        filename=filename,
                        raw_path=to_posix_relpath(target, comic_dir),
                        processed_path=f"processed/{chapter_code}/{page_index:04d}.png",
                        width=width,
                        height=height,
                        status="pending",
                    )
                except Exception as exc:
                    last_err = exc
                    if attempt < 3:
                        await asyncio.sleep(0.4 * attempt)

            raise RuntimeError(
                f"Failed to download/decode page {page_index:04d} ({url}): {last_err}"
            )

    results = await asyncio.gather(*(_download_one(idx, u) for idx, u in ordered_tasks))
    results.sort(key=lambda item: item.page_index)
    return results
