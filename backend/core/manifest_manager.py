"""Atomic manifest persistence, immutable chapter_code merge, safe slug, and self-healing lock."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional
from urllib.parse import urldefrag

from backend.core.logger import get_logger
from backend.core.schemas import (
    ChapterItem,
    ChapterStatus,
    ComicManifest,
    PageItem,
    utc_now_iso,
)

logger = get_logger("manifest")

_INVALID_FS_CHARS = re.compile(r'[/\\:*?"<>|\x00-\x1f]+')
_WHITESPACE_RE = re.compile(r"\s+")
_MULTI_DASH_RE = re.compile(r"-{2,}")
_CHAPTER_CODE_RE = re.compile(r"^ch_(\d+)$")


class RenderLockError(RuntimeError):
    """Raised when an active process already holds the comic render lock."""


def normalize_url_without_fragment(url: str) -> str:
    """Strip URL #fragment and surrounding whitespace for stable matching."""
    clean_url, _ = urldefrag(url.strip())
    return clean_url


def make_safe_slug(title: str, source_url: str) -> str:
    """Build a Unicode-safe filesystem slug with a 6-char SHA1 suffix from source_url."""
    cleaned = _INVALID_FS_CHARS.sub(" ", title.strip())
    cleaned = _WHITESPACE_RE.sub("-", cleaned)
    cleaned = _MULTI_DASH_RE.sub("-", cleaned).strip(".- ")
    if not cleaned:
        cleaned = "comic"
    if len(cleaned) > 80:
        cleaned = cleaned[:80].rstrip(".- ")

    norm_url = normalize_url_without_fragment(source_url)
    short_hash = hashlib.sha1(norm_url.encode("utf-8")).hexdigest()[:6]
    return f"{cleaned}-{short_hash}"


def to_posix_relpath(path: Path, base_dir: Path) -> str:
    """Convert path to a POSIX relative path string ('/' separated)."""
    rel = path.resolve().relative_to(base_dir.resolve())
    return rel.as_posix()


def compute_chapter_status(
    pages: list[PageItem],
    fallback: ChapterStatus = "pending",
) -> ChapterStatus:
    """Derive chapter status from its page statuses."""
    if not pages:
        return fallback
    statuses = {p.status for p in pages}
    if statuses == {"done"}:
        return "processed"
    if "paused_quota" in statuses:
        return "paused_quota"
    if "failed" in statuses or "blocked_safety" in statuses:
        return "partial_failed"
    return "crawled"


def _extract_chapter_num(chapter_code: str) -> int:
    m = _CHAPTER_CODE_RE.match(chapter_code)
    return int(m.group(1)) if m else 0


def _rewrite_chapter_code_in_path(rel_path: str, old_code: str, new_code: str) -> str:
    """Update chapter_code segment inside a POSIX relative path if needed."""
    if not rel_path or old_code == new_code:
        return rel_path
    parts = rel_path.split("/")
    return "/".join(new_code if part == old_code else part for part in parts)


def load_manifest(comic_dir: Path) -> Optional[ComicManifest]:
    """Load manifest.json from comic_dir if present."""
    manifest_file = comic_dir / "manifest.json"
    if not manifest_file.is_file():
        return None
    raw = manifest_file.read_text(encoding="utf-8")
    return ComicManifest.model_validate_json(raw)


def save_manifest_atomic(comic_dir: Path, manifest: ComicManifest) -> Path:
    """Atomically write manifest.json with Windows PermissionError retry backoff."""
    comic_dir.mkdir(parents=True, exist_ok=True)
    manifest.updated_at = utc_now_iso()
    target = comic_dir / "manifest.json"
    tmp_name = f"manifest.json.tmp.{os.getpid()}.{threading.get_ident()}"
    tmp_path = comic_dir / tmp_name

    payload = manifest.model_dump_json(indent=2)
    try:
        with tmp_path.open("w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())

        last_err: Optional[OSError] = None
        for attempt in range(5):
            try:
                os.replace(tmp_path, target)
                last_err = None
                break
            except PermissionError as exc:
                last_err = exc
                time.sleep(0.05 * (attempt + 1))

        if last_err is not None:
            raise last_err
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass

    return target


def merge_manifest(
    existing: Optional[ComicManifest],
    incoming: ComicManifest,
) -> ComicManifest:
    """Merge incoming crawl manifest into existing manifest.

    Rules:
    - Match chapters by source_url with #fragment stripped.
    - Existing chapters permanently keep their original `chapter_code` (only `chapter_index` updates).
    - New chapters receive `ch_{max+1:04d}` sequentially.
    - Page-level merge preserves `done` and `blocked_safety` statuses and known `width`/`height`.
    """
    if existing is None:
        assigned_chapters: list[ChapterItem] = []
        for idx, ch in enumerate(incoming.chapters, start=1):
            code = ch.chapter_code or f"ch_{idx:04d}"
            fixed_pages = [
                p.model_copy(
                    update={
                        "raw_path": _rewrite_chapter_code_in_path(p.raw_path, ch.chapter_code, code),
                        "processed_path": _rewrite_chapter_code_in_path(
                            p.processed_path, ch.chapter_code, code
                        ),
                    }
                )
                for p in sorted(ch.pages, key=lambda item: item.page_index)
            ]
            assigned_chapters.append(
                ch.model_copy(
                    update={
                        "chapter_code": code,
                        "pages": fixed_pages,
                        "status": compute_chapter_status(fixed_pages, fallback=ch.status),
                    }
                )
            )
        return incoming.model_copy(
            update={
                "chapters": assigned_chapters,
                "updated_at": utc_now_iso(),
            }
        )

    existing_by_url: dict[str, ChapterItem] = {
        normalize_url_without_fragment(ch.source_url): ch for ch in existing.chapters
    }
    max_num = max((_extract_chapter_num(ch.chapter_code) for ch in existing.chapters), default=0)

    merged_chapters: list[ChapterItem] = []
    matched_urls: set[str] = set()

    for inc_ch in incoming.chapters:
        norm_url = normalize_url_without_fragment(inc_ch.source_url)
        if norm_url in existing_by_url:
            matched_urls.add(norm_url)
            ex_ch = existing_by_url[norm_url]
            locked_code = ex_ch.chapter_code

            if not inc_ch.pages:
                merged_pages = [p.model_copy() for p in ex_ch.pages]
                merged_status = compute_chapter_status(merged_pages, fallback=ex_ch.status)
            else:
                ex_pages_by_idx = {p.page_index: p for p in ex_ch.pages}
                merged_pages = []
                for inc_p in sorted(inc_ch.pages, key=lambda item: item.page_index):
                    raw_path = _rewrite_chapter_code_in_path(
                        inc_p.raw_path, inc_ch.chapter_code, locked_code
                    )
                    processed_path = _rewrite_chapter_code_in_path(
                        inc_p.processed_path, inc_ch.chapter_code, locked_code
                    )
                    ex_p = ex_pages_by_idx.get(inc_p.page_index)
                    if ex_p is not None and ex_p.status in ("done", "blocked_safety"):
                        merged_pages.append(
                            inc_p.model_copy(
                                update={
                                    "raw_path": ex_p.raw_path or raw_path,
                                    "processed_path": ex_p.processed_path or processed_path,
                                    "width": ex_p.width if ex_p.width is not None else inc_p.width,
                                    "height": ex_p.height if ex_p.height is not None else inc_p.height,
                                    "status": ex_p.status,
                                    "error_msg": ex_p.error_msg,
                                }
                            )
                        )
                    elif ex_p is not None:
                        merged_pages.append(
                            inc_p.model_copy(
                                update={
                                    "raw_path": raw_path,
                                    "processed_path": processed_path,
                                    "width": inc_p.width if inc_p.width is not None else ex_p.width,
                                    "height": inc_p.height if inc_p.height is not None else ex_p.height,
                                    "status": ex_p.status if inc_p.status == "pending" else inc_p.status,
                                    "error_msg": ex_p.error_msg if inc_p.error_msg is None else inc_p.error_msg,
                                }
                            )
                        )
                    else:
                        merged_pages.append(
                            inc_p.model_copy(
                                update={
                                    "raw_path": raw_path,
                                    "processed_path": processed_path,
                                }
                            )
                        )
                merged_status = compute_chapter_status(merged_pages, fallback=inc_ch.status)

            merged_chapters.append(
                ChapterItem(
                    chapter_index=inc_ch.chapter_index,
                    chapter_code=locked_code,
                    title=inc_ch.title or ex_ch.title,
                    source_url=inc_ch.source_url,
                    status=merged_status,
                    pages=merged_pages,
                )
            )
        else:
            max_num += 1
            new_code = f"ch_{max_num:04d}"
            fixed_pages = [
                p.model_copy(
                    update={
                        "raw_path": _rewrite_chapter_code_in_path(
                            p.raw_path, inc_ch.chapter_code, new_code
                        ),
                        "processed_path": _rewrite_chapter_code_in_path(
                            p.processed_path, inc_ch.chapter_code, new_code
                        ),
                    }
                )
                for p in sorted(inc_ch.pages, key=lambda item: item.page_index)
            ]
            merged_chapters.append(
                ChapterItem(
                    chapter_index=inc_ch.chapter_index,
                    chapter_code=new_code,
                    title=inc_ch.title,
                    source_url=inc_ch.source_url,
                    status=compute_chapter_status(fixed_pages, fallback=inc_ch.status),
                    pages=fixed_pages,
                )
            )

    # Preserve any pre-existing chapters that were not part of this incoming snapshot
    next_display_idx = max((c.chapter_index for c in merged_chapters), default=0) + 1
    for ex_ch in existing.chapters:
        norm_url = normalize_url_without_fragment(ex_ch.source_url)
        if norm_url not in matched_urls:
            merged_chapters.append(ex_ch.model_copy(update={"chapter_index": next_display_idx}))
            next_display_idx += 1

    merged_chapters.sort(key=lambda c: c.chapter_index)

    return ComicManifest(
        comic_id=existing.comic_id or incoming.comic_id,
        title=incoming.title or existing.title,
        slug=existing.slug,
        cover_path=incoming.cover_path or existing.cover_path,
        source_url=existing.source_url or incoming.source_url,
        updated_at=utc_now_iso(),
        chapters=merged_chapters,
    )


def is_pid_alive(pid: int) -> bool:
    """Cross-platform check for whether a process with the given PID is alive."""
    if pid <= 0:
        return False

    if sys.platform == "win32":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == STILL_ACTIVE
            return False
        finally:
            kernel32.CloseHandle(handle)

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False

    # On Linux, treat zombie ('Z') processes as dead so stale locks self-heal.
    proc_stat = Path(f"/proc/{pid}/stat")
    if proc_stat.is_file():
        try:
            stat_text = proc_stat.read_text(encoding="utf-8", errors="ignore")
            rparen = stat_text.rfind(")")
            if rparen != -1:
                state = stat_text[rparen + 2 : rparen + 3]
                if state == "Z":
                    return False
        except OSError:
            pass
    return True


def _read_lock_pid(lock_file: Path) -> Optional[int]:
    try:
        content = lock_file.read_text(encoding="utf-8").strip()
        if not content:
            return None
        if content.startswith("{"):
            data = json.loads(content)
            pid = data.get("pid")
            return int(pid) if isinstance(pid, int) else None
        return int(content)
    except (OSError, ValueError, json.JSONDecodeError):
        return None


@contextmanager
def comic_render_lock(comic_dir: Path) -> Iterator[Path]:
    """Acquire a self-healing PID lock at {comic_dir}/.render.lock."""
    comic_dir.mkdir(parents=True, exist_ok=True)
    lock_file = comic_dir / ".render.lock"
    my_pid = os.getpid()

    if lock_file.exists():
        existing_pid = _read_lock_pid(lock_file)
        if existing_pid is not None and is_pid_alive(existing_pid):
            raise RenderLockError(
                f"Comic directory {comic_dir} is locked by active PID {existing_pid}"
            )
        logger.warning(
            "Detected stale/zombie render lock in %s (PID=%s); reclaiming lock.",
            comic_dir,
            existing_pid,
        )
        try:
            lock_file.unlink()
        except OSError:
            pass

    lock_payload = json.dumps({"pid": my_pid, "started_at": utc_now_iso()})
    lock_file.write_text(lock_payload, encoding="utf-8")
    try:
        yield lock_file
    finally:
        current_pid = _read_lock_pid(lock_file)
        if current_pid == my_pid and lock_file.exists():
            try:
                lock_file.unlink()
            except OSError:
                pass
