"""Serial rendering scheduler with SIGINT graceful shutdown, slice resume, and output validation."""

from __future__ import annotations

import os
import signal
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from PIL import Image, ImageStat

from backend.core.config import AppConfig
from backend.core.logger import get_logger
from backend.core.manifest_manager import (
    comic_render_lock,
    compute_chapter_status,
    load_manifest,
    save_manifest_atomic,
)
from backend.core.schemas import ChapterItem, ComicManifest, PageItem
from backend.pipeline.agy_runner import (
    AgyRunner,
    AgyRunnerError,
    QuotaExhaustedError,
    SafetyBlockedError,
)
from backend.pipeline.image_slicer import (
    cleanup_page_slices,
    needs_slicing,
    prepare_page_slices,
    prepare_prev_ref,
    stitch_slices,
)
from backend.pipeline.style_extractor import ensure_style_bible

logger = get_logger("renderer")

_RENDER_PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "render_colorize_translate.txt"


@dataclass
class RenderSummary:
    """Summary of a render/resume invocation for a single comic."""

    slug: str
    title: str
    calls_made: int = 0
    pages_completed: int = 0
    pages_failed: int = 0
    pages_blocked: int = 0
    paused_quota: bool = False
    stopped_by_limit: bool = False
    interrupted: bool = False


def validate_and_normalize_output(
    output_path: Path,
    raw_path: Path,
    min_valid_dim: int = 200,
) -> tuple[int, int]:
    """Validate rendered image integrity and re-save atomically as standard RGB PNG.

    Rejects missing/empty files, unreadable images, dimensions below `min_valid_dim`,
    and flat/blank images (pixel stddev <= 1.0). Logs a warning if aspect ratio drifts > 25%.
    """
    if not output_path.is_file() or output_path.stat().st_size == 0:
        raise ValueError(f"Output image missing or empty: {output_path}")

    with Image.open(output_path) as im:
        im.load()
        rgb = im.convert("RGB")
        w, h = rgb.size

    if w < min_valid_dim or h < min_valid_dim:
        raise ValueError(
            f"Output image dimensions ({w}x{h}) below minimum {min_valid_dim}px: {output_path}"
        )

    stats = ImageStat.Stat(rgb)
    max_stddev = max(stats.stddev) if stats.stddev else 0.0
    if max_stddev <= 1.0:
        raise ValueError(
            f"Output image appears blank/flat (max channel stddev={max_stddev:.3f} <= 1.0)"
        )

    if raw_path.is_file():
        try:
            with Image.open(raw_path) as raw_im:
                rw, rh = raw_im.size
            if rw > 0 and rh > 0:
                raw_ratio = rh / rw
                out_ratio = h / w
                drift = abs(out_ratio - raw_ratio) / raw_ratio
                if drift > 0.25:
                    logger.warning(
                        "Aspect ratio drift %.1f%% for %s (raw=%dx%d, out=%dx%d)",
                        drift * 100,
                        output_path.name,
                        rw,
                        rh,
                        w,
                        h,
                    )
        except Exception:
            pass

    tmp_path = output_path.with_name(f"{output_path.name}.norm.tmp.{os.getpid()}")
    try:
        rgb.save(tmp_path, format="PNG")
        os.replace(tmp_path, output_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return w, h


def _is_valid_cached_slice(slice_path: Path, min_valid_dim: int) -> bool:
    if not slice_path.is_file() or slice_path.stat().st_size == 0:
        return False
    try:
        with Image.open(slice_path) as im:
            im.load()
            rgb = im.convert("RGB")
            w, h = rgb.size
            if w < min_valid_dim or h < min_valid_dim:
                return False
            stats = ImageStat.Stat(rgb)
            return max(stats.stddev or [0.0]) > 1.0
    except Exception:
        return False


def _find_prev_colored_path(
    chapter: ChapterItem,
    current_page_index: int,
    comic_dir: Path,
) -> Optional[Path]:
    """Find the most recent preceding 'done' page in the same chapter (skipping blocked/failed)."""
    preceding = [p for p in chapter.pages if p.page_index < current_page_index]
    preceding.sort(key=lambda p: p.page_index, reverse=True)
    for prev in preceding:
        if prev.status == "done":
            candidate = (comic_dir / prev.processed_path).resolve()
            if candidate.is_file() and candidate.stat().st_size > 0:
                return candidate
    return None


def _should_process_page(
    page: PageItem,
    force: bool,
    retry_failed: bool,
    retry_blocked: bool,
) -> bool:
    if force:
        return True
    if page.status == "done":
        return False
    if page.status == "blocked_safety":
        return retry_blocked
    if page.status == "failed":
        return retry_failed
    # pending or paused_quota
    return True


def _build_render_prompt(
    template: str,
    style_bible_path: Path,
    raw_path: Path,
    prev_colored_ref: str,
    output_path: Path,
) -> str:
    return template.format(
        style_bible_path=str(style_bible_path.resolve()),
        raw_path=str(raw_path.resolve()),
        prev_colored_path=prev_colored_ref,
        output_path=str(output_path.resolve()),
    )


def render_comic(
    comic_dir: Path,
    app_config: AppConfig,
    chapter_code: Optional[str] = None,
    page_index: Optional[int] = None,
    limit: Optional[int] = None,
    retry_failed: bool = False,
    retry_blocked: bool = False,
    force: bool = False,
    runner: Optional[AgyRunner] = None,
) -> RenderSummary:
    """Serially colorize and translate pages of a comic with full checkpointing & lock protection."""
    comic_dir = comic_dir.resolve()
    manifest = load_manifest(comic_dir)
    if manifest is None:
        raise FileNotFoundError(f"manifest.json not found in {comic_dir}")

    summary = RenderSummary(slug=manifest.slug, title=manifest.title)
    agy = runner or AgyRunner(app_config)
    prompt_template = _RENDER_PROMPT_PATH.read_text(encoding="utf-8")

    stop_event = threading.Event()
    in_main_thread = threading.current_thread() is threading.main_thread()
    prev_sigint = None
    prev_sigterm = None

    def _handle_signal(signum: int, _frame: object) -> None:
        logger.warning("Received signal %s; gracefully stopping render pipeline...", signum)
        stop_event.set()
        agy.terminate_active_process()

    with comic_render_lock(comic_dir):
        if in_main_thread:
            prev_sigint = signal.getsignal(signal.SIGINT)
            prev_sigterm = signal.getsignal(signal.SIGTERM)
            signal.signal(signal.SIGINT, _handle_signal)
            signal.signal(signal.SIGTERM, _handle_signal)

        try:
            # 1. Ensure style_bible.json exists
            try:
                style_bible_path = ensure_style_bible(comic_dir, manifest, agy)
            except QuotaExhaustedError as exc:
                logger.error("Quota exhausted while extracting style bible: %s", exc)
                summary.paused_quota = True
                return summary

            # 2. Collect target (chapter, page) list in strict ascending order
            targets: list[tuple[ChapterItem, PageItem]] = []
            for ch in sorted(manifest.chapters, key=lambda c: c.chapter_index):
                if chapter_code and ch.chapter_code != chapter_code:
                    continue
                for pg in sorted(ch.pages, key=lambda p: p.page_index):
                    if page_index is not None and pg.page_index != page_index:
                        continue
                    if _should_process_page(
                        pg, force=force, retry_failed=retry_failed, retry_blocked=retry_blocked
                    ):
                        targets.append((ch, pg))

            if not targets:
                logger.info("No pending pages to render for '%s'.", manifest.title)
                return summary

            # Track whether we need to sleep before the next agy image call
            need_cooldown_before_next_call = False

            def _cooldown_if_needed() -> None:
                nonlocal need_cooldown_before_next_call
                if need_cooldown_before_next_call and app_config.page_interval_sec > 0:
                    deadline = time.monotonic() + app_config.page_interval_sec
                    while time.monotonic() < deadline and not stop_event.is_set():
                        time.sleep(min(0.2, max(0.0, deadline - time.monotonic())))
                need_cooldown_before_next_call = False

            for ch, pg in targets:
                if stop_event.is_set():
                    summary.interrupted = True
                    break
                if limit is not None and summary.calls_made >= limit:
                    summary.stopped_by_limit = True
                    break

                raw_abs = (comic_dir / pg.raw_path).resolve()
                out_abs = (comic_dir / pg.processed_path).resolve()
                out_abs.parent.mkdir(parents=True, exist_ok=True)

                if not raw_abs.is_file():
                    pg.status = "failed"
                    pg.error_msg = f"Raw image missing: {pg.raw_path}"
                    ch.status = compute_chapter_status(ch.pages, fallback=ch.status)
                    save_manifest_atomic(comic_dir, manifest)
                    summary.pages_failed += 1
                    continue

                with Image.open(raw_abs) as raw_im:
                    raw_w, raw_h = raw_im.size

                prev_colored_path = _find_prev_colored_path(ch, pg.page_index, comic_dir)

                try:
                    if needs_slicing(raw_w, raw_h, app_config.max_aspect_ratio_before_slice):
                        slice_pairs = prepare_page_slices(
                            raw_path=raw_abs,
                            comic_dir=comic_dir,
                            chapter_code=ch.chapter_code,
                            page_index=pg.page_index,
                            target_aspect_ratio=app_config.target_slice_aspect_ratio,
                            min_tail_ratio=app_config.min_tail_slice_ratio,
                        )
                        all_slices_done = True
                        prev_slice_done: Optional[Path] = None

                        for s_idx, (raw_slice, done_slice) in enumerate(slice_pairs, start=1):
                            if not force and _is_valid_cached_slice(
                                done_slice, app_config.min_valid_image_dim
                            ):
                                logger.info(
                                    "Skipping cached slice %d/%d for %s/%04d",
                                    s_idx,
                                    len(slice_pairs),
                                    ch.chapter_code,
                                    pg.page_index,
                                )
                                prev_slice_done = done_slice
                                continue

                            if stop_event.is_set():
                                summary.interrupted = True
                                all_slices_done = False
                                break
                            if limit is not None and summary.calls_made >= limit:
                                summary.stopped_by_limit = True
                                all_slices_done = False
                                break

                            _cooldown_if_needed()
                            if stop_event.is_set():
                                summary.interrupted = True
                                all_slices_done = False
                                break

                            # Clean stale slice output before invoking agy
                            if done_slice.exists():
                                done_slice.unlink()

                            tmp_ref_file: Optional[Path] = None
                            try:
                                if s_idx == 1:
                                    prev_ref_str, tmp_ref_file = prepare_prev_ref(
                                        prev_colored_path=prev_colored_path,
                                        comic_dir=comic_dir,
                                        max_aspect_ratio=app_config.max_aspect_ratio_before_slice,
                                        target_aspect_ratio=app_config.target_slice_aspect_ratio,
                                    )
                                elif prev_slice_done is not None and prev_slice_done.is_file():
                                    prev_ref_str = str(prev_slice_done.resolve())
                                else:
                                    prev_ref_str = "无"

                                prompt = _build_render_prompt(
                                    template=prompt_template,
                                    style_bible_path=style_bible_path,
                                    raw_path=raw_slice,
                                    prev_colored_ref=prev_ref_str,
                                    output_path=done_slice,
                                )
                                logger.info(
                                    "Rendering %s [%s/%04d] slice %d/%d...",
                                    manifest.title,
                                    ch.chapter_code,
                                    pg.page_index,
                                    s_idx,
                                    len(slice_pairs),
                                )
                                summary.calls_made += 1
                                agy.run_image_task(
                                    comic_dir=comic_dir,
                                    prompt_text=prompt,
                                    output_path=done_slice,
                                )
                                validate_and_normalize_output(
                                    output_path=done_slice,
                                    raw_path=raw_slice,
                                    min_valid_dim=app_config.min_valid_image_dim,
                                )
                                prev_slice_done = done_slice
                                need_cooldown_before_next_call = True
                            finally:
                                if tmp_ref_file is not None and tmp_ref_file.exists():
                                    try:
                                        tmp_ref_file.unlink()
                                    except OSError:
                                        pass

                        if all_slices_done:
                            done_paths = [pair[1] for pair in slice_pairs]
                            stitch_slices(done_paths, out_abs)
                            validate_and_normalize_output(
                                output_path=out_abs,
                                raw_path=raw_abs,
                                min_valid_dim=app_config.min_valid_image_dim,
                            )
                            cleanup_page_slices(comic_dir, ch.chapter_code, pg.page_index)
                            pg.status = "done"
                            pg.error_msg = None
                            ch.status = compute_chapter_status(ch.pages, fallback=ch.status)
                            save_manifest_atomic(comic_dir, manifest)
                            summary.pages_completed += 1
                        else:
                            # Keep slices cached and status pending for clean resume
                            pg.status = "pending"
                            ch.status = compute_chapter_status(ch.pages, fallback=ch.status)
                            save_manifest_atomic(comic_dir, manifest)
                            break
                    else:
                        # Standard single-page render
                        _cooldown_if_needed()
                        if stop_event.is_set():
                            summary.interrupted = True
                            break

                        if out_abs.exists():
                            out_abs.unlink()

                        tmp_ref_file = None
                        try:
                            prev_ref_str, tmp_ref_file = prepare_prev_ref(
                                prev_colored_path=prev_colored_path,
                                comic_dir=comic_dir,
                                max_aspect_ratio=app_config.max_aspect_ratio_before_slice,
                                target_aspect_ratio=app_config.target_slice_aspect_ratio,
                            )
                            prompt = _build_render_prompt(
                                template=prompt_template,
                                style_bible_path=style_bible_path,
                                raw_path=raw_abs,
                                prev_colored_ref=prev_ref_str,
                                output_path=out_abs,
                            )
                            logger.info(
                                "Rendering %s [%s/%04d]...",
                                manifest.title,
                                ch.chapter_code,
                                pg.page_index,
                            )
                            summary.calls_made += 1
                            agy.run_image_task(
                                comic_dir=comic_dir,
                                prompt_text=prompt,
                                output_path=out_abs,
                            )
                            validate_and_normalize_output(
                                output_path=out_abs,
                                raw_path=raw_abs,
                                min_valid_dim=app_config.min_valid_image_dim,
                            )
                            pg.status = "done"
                            pg.error_msg = None
                            ch.status = compute_chapter_status(ch.pages, fallback=ch.status)
                            save_manifest_atomic(comic_dir, manifest)
                            summary.pages_completed += 1
                            need_cooldown_before_next_call = True
                        finally:
                            if tmp_ref_file is not None and tmp_ref_file.exists():
                                try:
                                    tmp_ref_file.unlink()
                                except OSError:
                                    pass

                except QuotaExhaustedError as exc:
                    logger.error(
                        "Quota exhausted at %s [%s/%04d]: %s",
                        manifest.title,
                        ch.chapter_code,
                        pg.page_index,
                        exc,
                    )
                    pg.status = "paused_quota"
                    pg.error_msg = str(exc)[:500]
                    ch.status = compute_chapter_status(ch.pages, fallback=ch.status)
                    save_manifest_atomic(comic_dir, manifest)
                    summary.paused_quota = True
                    break
                except SafetyBlockedError as exc:
                    logger.warning(
                        "Safety blocked at %s [%s/%04d]: %s",
                        manifest.title,
                        ch.chapter_code,
                        pg.page_index,
                        exc,
                    )
                    pg.status = "blocked_safety"
                    pg.error_msg = str(exc)[:500]
                    ch.status = compute_chapter_status(ch.pages, fallback=ch.status)
                    save_manifest_atomic(comic_dir, manifest)
                    summary.pages_blocked += 1
                    continue
                except (AgyRunnerError, ValueError, OSError) as exc:
                    if stop_event.is_set():
                        summary.interrupted = True
                        save_manifest_atomic(comic_dir, manifest)
                        break
                    logger.error(
                        "Render failed at %s [%s/%04d]: %s",
                        manifest.title,
                        ch.chapter_code,
                        pg.page_index,
                        exc,
                    )
                    pg.status = "failed"
                    pg.error_msg = str(exc)[:500]
                    ch.status = compute_chapter_status(ch.pages, fallback=ch.status)
                    save_manifest_atomic(comic_dir, manifest)
                    summary.pages_failed += 1
                    continue

            return summary
        finally:
            if in_main_thread and prev_sigint is not None:
                signal.signal(signal.SIGINT, prev_sigint)
            if in_main_thread and prev_sigterm is not None:
                signal.signal(signal.SIGTERM, prev_sigterm)
