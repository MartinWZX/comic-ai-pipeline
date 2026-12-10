"""YAML-driven generic comic site adapter and crawl orchestrator."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Literal, Optional
from urllib.parse import urljoin

import yaml
from playwright.async_api import Page
from pydantic import BaseModel, Field

from backend.core.config import AppConfig
from backend.core.logger import get_logger
from backend.core.manifest_manager import (
    load_manifest,
    make_safe_slug,
    merge_manifest,
    normalize_url_without_fragment,
    save_manifest_atomic,
)
from backend.core.schemas import ChapterItem, ComicManifest
from backend.crawler.auth_manager import AuthManager, AuthMode
from backend.crawler.base_adapter import (
    BaseSiteAdapter,
    ChapterEntry,
    ComicDetailResult,
    ComicListEntry,
    DryRunReport,
)
from backend.crawler.downloader import download_chapter_images, download_cover_image

logger = get_logger("crawler")


class ComicListConfig(BaseModel):
    url: str
    item_selector: str
    title_selector: str
    link_selector: str
    cover_selector: Optional[str] = None
    max_comics: int = Field(default=10, ge=1)


class ComicDetailConfig(BaseModel):
    title_selector: str
    cover_selector: Optional[str] = None
    chapter_item_selector: str
    chapter_title_selector: str
    chapter_link_selector: str
    reverse_chapters: bool = False


class ChapterReaderConfig(BaseModel):
    pagination_mode: Literal["vertical_scroll", "next_page"] = "vertical_scroll"
    image_selector: str
    image_attrs: list[str] = Field(
        default_factory=lambda: ["data-src", "data-original", "data-lazy-src", "src"]
    )
    next_page_selector: Optional[str] = None
    exclude_url_patterns: list[str] = Field(default_factory=list)
    min_image_width: int = Field(default=250, ge=0)
    scroll_step_px: int = Field(default=800, ge=50)
    scroll_wait_ms: int = Field(default=400, ge=0)
    page_timeout_ms: int = Field(default=20000, ge=1000)


class SiteConfig(BaseModel):
    site_name: str
    base_url: str
    auth_mode: AuthMode = "none"
    login_url: Optional[str] = None
    login_required_selector: Optional[str] = None
    comic_list: Optional[ComicListConfig] = None
    comic_detail: ComicDetailConfig
    chapter_reader: ChapterReaderConfig


def load_site_config(site_yaml_path: str | Path) -> SiteConfig:
    """Load and validate a site YAML descriptor."""
    path = Path(site_yaml_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Site config not found: {path}")
    with path.open("r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    return SiteConfig(**raw)


class GenericSiteAdapter(BaseSiteAdapter):
    """YAML-configured Playwright adapter supporting vertical scroll & next-page readers."""

    def __init__(self, site_config: SiteConfig) -> None:
        self.cfg = site_config
        self._exclude_res = [
            re.compile(pat, re.IGNORECASE) for pat in site_config.chapter_reader.exclude_url_patterns
        ]

    def _is_excluded_url(self, url: str) -> bool:
        lower = url.strip().lower()
        if not lower or lower.startswith("data:image") or lower.startswith("javascript:"):
            return True
        for pattern in self._exclude_res:
            if pattern.search(url):
                return True
        return False

    async def _goto_and_wait(self, page: Page, url: str, wait_selector: str) -> None:
        timeout = self.cfg.chapter_reader.page_timeout_ms
        await page.goto(url, wait_until="domcontentloaded", timeout=timeout)
        await page.wait_for_selector(wait_selector, state="attached", timeout=timeout)

    async def fetch_comic_list(self, page: Page) -> list[ComicListEntry]:
        list_cfg = self.cfg.comic_list
        if list_cfg is None:
            raise ValueError("site config missing 'comic_list' section for whole-site crawl")

        await self._goto_and_wait(page, list_cfg.url, list_cfg.item_selector)
        raw_items = await page.eval_on_selector_all(
            list_cfg.item_selector,
            """(els, cfg) => els.map(el => {
                const titleEl = cfg.title_selector ? el.querySelector(cfg.title_selector) : el;
                const linkEl = cfg.link_selector ? (el.matches(cfg.link_selector) ? el : el.querySelector(cfg.link_selector)) : el.querySelector('a');
                const coverEl = cfg.cover_selector ? el.querySelector(cfg.cover_selector) : null;
                let cover = null;
                if (coverEl) {
                    cover = coverEl.getAttribute('data-src') || coverEl.getAttribute('src') || null;
                }
                return {
                    title: titleEl ? titleEl.textContent.trim() : '',
                    href: linkEl ? linkEl.getAttribute('href') : null,
                    cover: cover
                };
            })""",
            {
                "title_selector": list_cfg.title_selector,
                "link_selector": list_cfg.link_selector,
                "cover_selector": list_cfg.cover_selector,
            },
        )

        entries: list[ComicListEntry] = []
        seen_urls: set[str] = set()
        for item in raw_items:
            href = item.get("href")
            if not href:
                continue
            abs_url = urljoin(page.url, href)
            norm = normalize_url_without_fragment(abs_url)
            if norm in seen_urls:
                continue
            seen_urls.add(norm)
            cover_raw = item.get("cover")
            cover_url = urljoin(page.url, cover_raw) if cover_raw else None
            entries.append(
                ComicListEntry(
                    title=(item.get("title") or "").strip() or "Untitled Comic",
                    url=abs_url,
                    cover_url=cover_url,
                )
            )
            if len(entries) >= list_cfg.max_comics:
                break
        return entries

    async def fetch_comic_detail(self, page: Page, comic_url: str) -> ComicDetailResult:
        detail_cfg = self.cfg.comic_detail
        await self._goto_and_wait(page, comic_url, detail_cfg.chapter_item_selector)

        title_text = ""
        title_loc = page.locator(detail_cfg.title_selector)
        if await title_loc.count() > 0:
            title_text = (await title_loc.first.inner_text()).strip()
        if not title_text:
            title_text = (await page.title()).strip() or "Untitled Comic"

        cover_url: Optional[str] = None
        if detail_cfg.cover_selector:
            cover_loc = page.locator(detail_cfg.cover_selector)
            if await cover_loc.count() > 0:
                first_cover = cover_loc.first
                raw_cover = (
                    await first_cover.get_attribute("data-src")
                    or await first_cover.get_attribute("src")
                )
                if raw_cover and not raw_cover.strip().lower().startswith("data:image"):
                    cover_url = urljoin(page.url, raw_cover.strip())

        raw_chapters = await page.eval_on_selector_all(
            detail_cfg.chapter_item_selector,
            """(els, cfg) => els.map(el => {
                const titleEl = cfg.chapter_title_selector
                    ? (el.matches(cfg.chapter_title_selector) ? el : el.querySelector(cfg.chapter_title_selector))
                    : el;
                const linkEl = cfg.chapter_link_selector
                    ? (el.matches(cfg.chapter_link_selector) ? el : el.querySelector(cfg.chapter_link_selector))
                    : el.querySelector('a');
                return {
                    title: titleEl ? titleEl.textContent.trim() : '',
                    href: linkEl ? linkEl.getAttribute('href') : null
                };
            })""",
            {
                "chapter_title_selector": detail_cfg.chapter_title_selector,
                "chapter_link_selector": detail_cfg.chapter_link_selector,
            },
        )

        if detail_cfg.reverse_chapters:
            raw_chapters.reverse()

        chapters: list[ChapterEntry] = []
        seen_urls: set[str] = set()
        for item in raw_chapters:
            href = item.get("href")
            if not href:
                continue
            abs_url = urljoin(page.url, href)
            norm = normalize_url_without_fragment(abs_url)
            if norm in seen_urls:
                continue
            seen_urls.add(norm)
            chapters.append(
                ChapterEntry(
                    chapter_index=len(chapters) + 1,
                    title=(item.get("title") or "").strip() or f"Chapter {len(chapters) + 1}",
                    url=abs_url,
                )
            )

        return ComicDetailResult(
            title=title_text,
            source_url=page.url,
            cover_url=cover_url,
            chapters=chapters,
        )

    async def _scan_current_dom_images(
        self,
        page: Page,
        collected: list[str],
        seen: set[str],
    ) -> int:
        """Scan current DOM images incrementally, preserving first-seen order."""
        reader = self.cfg.chapter_reader
        items = await page.eval_on_selector_all(
            reader.image_selector,
            """(els, attrs) => els.map(el => {
                let chosen = null;
                for (const attr of attrs) {
                    const val = el.getAttribute(attr);
                    if (val && val.trim() && !val.trim().toLowerCase().startsWith('data:image')) {
                        chosen = val.trim();
                        break;
                    }
                }
                return {
                    url: chosen,
                    complete: Boolean(el.complete),
                    naturalWidth: Number(el.naturalWidth || 0)
                };
            })""",
            reader.image_attrs,
        )

        added = 0
        for item in items:
            raw_url = item.get("url")
            if not raw_url:
                continue
            if (
                item.get("complete")
                and item.get("naturalWidth", 0) > 0
                and item["naturalWidth"] < reader.min_image_width
            ):
                continue
            abs_url = urljoin(page.url, raw_url)
            if self._is_excluded_url(abs_url):
                continue
            if abs_url not in seen:
                seen.add(abs_url)
                collected.append(abs_url)
                added += 1
        return added

    async def fetch_chapter_images(self, page: Page, chapter_url: str) -> list[str]:
        reader = self.cfg.chapter_reader
        await self._goto_and_wait(page, chapter_url, reader.image_selector)

        collected: list[str] = []
        seen: set[str] = set()

        if reader.pagination_mode == "vertical_scroll":
            # Scan initial viewport first (critical for virtual scroll lists that unmount top nodes)
            await self._scan_current_dom_images(page, collected, seen)

            stagnant_bottom_steps = 0
            max_steps = 500
            for _ in range(max_steps):
                metrics = await page.evaluate(
                    """(step) => {
                        const prevY = window.scrollY;
                        const maxY = Math.max(
                            document.body.scrollHeight,
                            document.documentElement.scrollHeight
                        );
                        window.scrollBy(0, step);
                        return {
                            prevY,
                            newY: window.scrollY,
                            innerHeight: window.innerHeight,
                            scrollHeight: maxY
                        };
                    }""",
                    reader.scroll_step_px,
                )
                if reader.scroll_wait_ms > 0:
                    await page.wait_for_timeout(reader.scroll_wait_ms)

                added = await self._scan_current_dom_images(page, collected, seen)
                at_bottom = (
                    metrics["newY"] + metrics["innerHeight"] >= metrics["scrollHeight"] - 2
                    or metrics["newY"] == metrics["prevY"]
                )
                if at_bottom and added == 0:
                    stagnant_bottom_steps += 1
                    if stagnant_bottom_steps >= 2:
                        break
                else:
                    stagnant_bottom_steps = 0
        else:
            # next_page mode
            await self._scan_current_dom_images(page, collected, seen)
            if reader.next_page_selector:
                max_pages = 500
                for _ in range(max_pages):
                    btn = page.locator(reader.next_page_selector)
                    if await btn.count() == 0:
                        break
                    first_btn = btn.first
                    if not await first_btn.is_visible():
                        break
                    is_disabled = await first_btn.evaluate(
                        """el => Boolean(
                            el.disabled ||
                            el.getAttribute('aria-disabled') === 'true' ||
                            el.classList.contains('disabled')
                        )"""
                    )
                    if is_disabled:
                        break

                    prev_url = page.url
                    prev_count = len(collected)
                    await first_btn.click()
                    if reader.scroll_wait_ms > 0:
                        await page.wait_for_timeout(reader.scroll_wait_ms)
                    try:
                        await page.wait_for_selector(
                            reader.image_selector,
                            state="attached",
                            timeout=reader.page_timeout_ms,
                        )
                    except Exception:
                        break

                    await self._scan_current_dom_images(page, collected, seen)
                    if len(collected) == prev_count and page.url == prev_url:
                        break

        return collected


def _resolve_chapter_code(existing: Optional[ComicManifest], chapter_url: str, allocated: dict[str, str]) -> str:
    """Resolve immutable chapter_code for a chapter URL before downloading files."""
    norm = normalize_url_without_fragment(chapter_url)
    if norm in allocated:
        return allocated[norm]

    max_num = 0
    if existing is not None:
        for ch in existing.chapters:
            c_norm = normalize_url_without_fragment(ch.source_url)
            if c_norm == norm:
                allocated[norm] = ch.chapter_code
                return ch.chapter_code
            try:
                num = int(ch.chapter_code.split("_")[1])
                max_num = max(max_num, num)
            except (IndexError, ValueError):
                pass

    for code in allocated.values():
        try:
            num = int(code.split("_")[1])
            max_num = max(max_num, num)
        except (IndexError, ValueError):
            pass

    new_code = f"ch_{max_num + 1:04d}"
    allocated[norm] = new_code
    return new_code


async def crawl_site(
    site_config: SiteConfig,
    app_config: AppConfig,
    comic_url: Optional[str] = None,
    dry_run: bool = False,
    max_chapters: Optional[int] = None,
) -> list[ComicManifest] | list[DryRunReport]:
    """Execute full-site or single-comic crawl with ordered downloads and atomic manifest saves."""
    adapter = GenericSiteAdapter(site_config)
    auth = AuthManager(
        site_name=site_config.site_name,
        auth_mode=site_config.auth_mode,
        sessions_dir=app_config.sessions_path,
        login_url=site_config.login_url,
        login_required_selector=site_config.login_required_selector,
        page_timeout_ms=site_config.chapter_reader.page_timeout_ms,
    )

    check_url = comic_url or (site_config.comic_list.url if site_config.comic_list else site_config.base_url)

    async with auth.open_context(check_url=check_url) as context:
        page = await context.new_page()
        try:
            if comic_url:
                targets = [ComicListEntry(title="", url=comic_url)]
            else:
                targets = await adapter.fetch_comic_list(page)
                logger.info("Discovered %d comic(s) on %s", len(targets), site_config.site_name)

            if dry_run:
                reports: list[DryRunReport] = []
                for entry in targets:
                    detail = await adapter.fetch_comic_detail(page, entry.url)
                    sample_urls: list[str] = []
                    first_ch_title: Optional[str] = None
                    if detail.chapters:
                        first_ch = detail.chapters[0]
                        first_ch_title = first_ch.title
                        imgs = await adapter.fetch_chapter_images(page, first_ch.url)
                        sample_urls = imgs[:5]
                    report = DryRunReport(
                        title=detail.title,
                        source_url=detail.source_url,
                        chapter_count=len(detail.chapters),
                        first_chapter_title=first_ch_title,
                        sample_image_urls=sample_urls,
                    )
                    reports.append(report)
                    logger.info(
                        "[DRY-RUN] Comic: %s | Chapters: %d | First chapter sample URLs (%d): %s",
                        report.title,
                        report.chapter_count,
                        len(report.sample_image_urls),
                        report.sample_image_urls,
                    )
                return reports

            manifests: list[ComicManifest] = []
            for entry in targets:
                detail = await adapter.fetch_comic_detail(page, entry.url)
                slug = make_safe_slug(detail.title, detail.source_url)
                comic_dir = app_config.library_path / slug
                comic_dir.mkdir(parents=True, exist_ok=True)

                existing = load_manifest(comic_dir)
                cover_rel: Optional[str] = existing.cover_path if existing else None
                cover_candidate = detail.cover_url or entry.cover_url
                if cover_candidate and not cover_rel:
                    cover_rel = await download_cover_image(
                        context=context,
                        cover_url=cover_candidate,
                        referer=detail.source_url,
                        comic_dir=comic_dir,
                        timeout_ms=site_config.chapter_reader.page_timeout_ms,
                    )

                allocated_codes: dict[str, str] = {}
                # Pre-allocate chapter codes for all chapters in detail order
                chapter_items: list[ChapterItem] = []
                for ch in detail.chapters:
                    ch_code = _resolve_chapter_code(existing, ch.url, allocated_codes)
                    chapter_items.append(
                        ChapterItem(
                            chapter_index=ch.chapter_index,
                            chapter_code=ch_code,
                            title=ch.title,
                            source_url=ch.url,
                            status="pending",
                            pages=[],
                        )
                    )

                # Save initial chapter skeleton merged with existing manifest
                skeleton = ComicManifest(
                    comic_id=existing.comic_id if existing else slug,
                    title=detail.title,
                    slug=slug,
                    cover_path=cover_rel,
                    source_url=detail.source_url,
                    chapters=chapter_items,
                )
                current_manifest = merge_manifest(existing, skeleton)
                save_manifest_atomic(comic_dir, current_manifest)

                # Crawl & download each chapter, saving atomically after every chapter
                chapters_to_crawl = (
                    chapter_items[:max_chapters] if max_chapters is not None else chapter_items
                )
                for ch_item in chapters_to_crawl:
                    logger.info(
                        "Crawling '%s' [%s] (%d/%d): %s",
                        detail.title,
                        ch_item.chapter_code,
                        ch_item.chapter_index,
                        len(chapter_items),
                        ch_item.title,
                    )
                    image_urls = await adapter.fetch_chapter_images(page, ch_item.source_url)
                    if not image_urls:
                        logger.warning(
                            "No images found for %s (%s)", ch_item.chapter_code, ch_item.source_url
                        )
                        continue

                    pages = await download_chapter_images(
                        context=context,
                        chapter_url=ch_item.source_url,
                        image_urls=image_urls,
                        comic_dir=comic_dir,
                        chapter_code=ch_item.chapter_code,
                        concurrency=app_config.download_concurrency,
                        timeout_ms=site_config.chapter_reader.page_timeout_ms,
                    )

                    ch_item.pages = pages
                    ch_item.status = "crawled"

                    incoming_snapshot = ComicManifest(
                        comic_id=current_manifest.comic_id,
                        title=detail.title,
                        slug=slug,
                        cover_path=cover_rel,
                        source_url=detail.source_url,
                        chapters=chapter_items,
                    )
                    current_manifest = merge_manifest(current_manifest, incoming_snapshot)
                    save_manifest_atomic(comic_dir, current_manifest)
                    logger.info(
                        "Saved %d pages for '%s' [%s]",
                        len(pages),
                        detail.title,
                        ch_item.chapter_code,
                    )

                    if app_config.request_delay_sec > 0:
                        await asyncio.sleep(app_config.request_delay_sec)

                manifests.append(current_manifest)

            return manifests
        finally:
            await page.close()
