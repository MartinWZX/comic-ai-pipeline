"""Smart whitespace-gutter image slicing, slice-level checkpointing, prev-ref cropping, and stitching."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Optional

from PIL import Image

from backend.core.logger import get_logger

logger = get_logger("image_slicer")


def needs_slicing(width: int, height: int, max_aspect_ratio: float) -> bool:
    """Return True if height/width exceeds max_aspect_ratio."""
    if width <= 0:
        return False
    return (height / width) > max_aspect_ratio


def _row_variance(gray_bytes: bytes, width: int, y: int) -> float:
    """Compute grayscale pixel variance for row y (sampled every 2px for large widths)."""
    offset = y * width
    step = 2 if width > 400 else 1
    row = gray_bytes[offset : offset + width : step]
    n = len(row)
    if n == 0:
        return 0.0
    total = sum(row)
    mean = total / n
    return sum((px - mean) ** 2 for px in row) / n


def compute_slice_ranges(
    img: Image.Image,
    target_aspect_ratio: float = 1.5,
    min_tail_ratio: float = 0.35,
) -> list[tuple[int, int]]:
    """Compute vertical (y0, y1) cut ranges by scanning +-15% around target height for min-variance gutters."""
    width, height = img.size
    target_h = max(1, int(round(width * target_aspect_ratio)))
    if height <= target_h:
        return [(0, height)]

    gray = img.convert("L")
    gray_bytes = gray.tobytes()

    ranges: list[tuple[int, int]] = []
    y = 0
    min_tail_h = target_h * min_tail_ratio
    search_margin = max(1, int(round(target_h * 0.15)))

    while y < height:
        remaining = height - y
        if remaining <= target_h:
            ranges.append((y, height))
            break

        ideal_cut = y + target_h
        if (height - ideal_cut) < min_tail_h:
            ranges.append((y, height))
            break

        win_start = max(y + 1, ideal_cut - search_margin)
        win_end = min(height - 1, ideal_cut + search_margin)

        best_y = ideal_cut
        best_key = (float("inf"), 0)
        for row_y in range(win_start, win_end + 1):
            var = _row_variance(gray_bytes, width, row_y)
            key = (var, abs(row_y - ideal_cut))
            if key < best_key:
                best_key = key
                best_y = row_y

        ranges.append((y, best_y))
        y = best_y

    # Guard against a short trailing slice after gutter adjustment
    if len(ranges) >= 2 and (ranges[-1][1] - ranges[-1][0]) < min_tail_h:
        prev_start, _ = ranges[-2]
        _, last_end = ranges[-1]
        ranges[-2] = (prev_start, last_end)
        ranges.pop()

    return ranges


def get_slice_cache_dir(comic_dir: Path, chapter_code: str, page_index: int) -> Path:
    return comic_dir / ".tmp_slices" / chapter_code / f"{page_index:04d}"


def prepare_page_slices(
    raw_path: Path,
    comic_dir: Path,
    chapter_code: str,
    page_index: int,
    target_aspect_ratio: float = 1.5,
    min_tail_ratio: float = 0.35,
) -> list[tuple[Path, Path]]:
    """Create or reuse cached raw slices for a tall page.

    Returns ordered list of `(raw_slice_path, done_slice_path)` pairs.
    """
    cache_dir = get_slice_cache_dir(comic_dir, chapter_code, page_index)
    cache_dir.mkdir(parents=True, exist_ok=True)

    existing_raw = sorted(cache_dir.glob("raw_slice_*.png"))
    if existing_raw:
        pairs = []
        for idx, rpath in enumerate(existing_raw, start=1):
            dpath = cache_dir / f"done_slice_{idx:03d}.png"
            pairs.append((rpath, dpath))
        return pairs

    with Image.open(raw_path) as im:
        im.load()
        rgb = im.convert("RGB")
        ranges = compute_slice_ranges(
            rgb,
            target_aspect_ratio=target_aspect_ratio,
            min_tail_ratio=min_tail_ratio,
        )
        width = rgb.width
        pairs: list[tuple[Path, Path]] = []
        for idx, (y0, y1) in enumerate(ranges, start=1):
            crop = rgb.crop((0, y0, width, y1))
            rpath = cache_dir / f"raw_slice_{idx:03d}.png"
            dpath = cache_dir / f"done_slice_{idx:03d}.png"
            crop.save(rpath, format="PNG")
            pairs.append((rpath, dpath))

    logger.info(
        "Sliced %s [%s/%04d] into %d slice(s).",
        raw_path.name,
        chapter_code,
        page_index,
        len(pairs),
    )
    return pairs


def stitch_slices(done_slice_paths: list[Path], output_path: Path) -> tuple[int, int]:
    """Vertically stitch rendered slices aligned to the first slice's width using Lanczos."""
    if not done_slice_paths:
        raise ValueError("Cannot stitch empty slice list")

    images: list[Image.Image] = []
    try:
        for p in done_slice_paths:
            with Image.open(p) as im:
                im.load()
                images.append(im.convert("RGB"))

        base_w = images[0].width
        aligned: list[Image.Image] = []
        total_h = 0
        for im in images:
            if im.width != base_w:
                new_h = max(1, int(round(im.height * (base_w / im.width))))
                resized = im.resize((base_w, new_h), Image.Resampling.LANCZOS)
                aligned.append(resized)
                total_h += new_h
            else:
                aligned.append(im)
                total_h += im.height

        canvas = Image.new("RGB", (base_w, total_h), (255, 255, 255))
        cur_y = 0
        for piece in aligned:
            canvas.paste(piece, (0, cur_y))
            cur_y += piece.height

        output_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = output_path.with_name(f"{output_path.name}.tmp.{os.getpid()}")
        try:
            canvas.save(tmp_path, format="PNG")
            os.replace(tmp_path, output_path)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

        return base_w, total_h
    finally:
        for im in images:
            try:
                im.close()
            except Exception:
                pass


def cleanup_page_slices(comic_dir: Path, chapter_code: str, page_index: int) -> None:
    """Remove slice cache directory for a completed page."""
    cache_dir = get_slice_cache_dir(comic_dir, chapter_code, page_index)
    if cache_dir.exists():
        shutil.rmtree(cache_dir, ignore_errors=True)
    ch_dir = comic_dir / ".tmp_slices" / chapter_code
    if ch_dir.is_dir() and not any(ch_dir.iterdir()):
        try:
            ch_dir.rmdir()
        except OSError:
            pass
    root_tmp = comic_dir / ".tmp_slices"
    if root_tmp.is_dir() and not any(root_tmp.iterdir()):
        try:
            root_tmp.rmdir()
        except OSError:
            pass


def prepare_prev_ref(
    prev_colored_path: Optional[Path],
    comic_dir: Path,
    max_aspect_ratio: float = 2.2,
    target_aspect_ratio: float = 1.5,
) -> tuple[str, Optional[Path]]:
    """Prepare previous colored reference image path for prompt injection.

    If the previous colored image is tall (`H/W > max_aspect_ratio`), crops its bottom
    transition region (`W x target_aspect_ratio`) to `{comic_dir}/.tmp_prev_ref.png`.
    Returns `(prompt_path_str, temp_file_to_cleanup_or_None)`.
    """
    if prev_colored_path is None or not prev_colored_path.is_file():
        return "无", None

    with Image.open(prev_colored_path) as im:
        im.load()
        w, h = im.size
        if w > 0 and needs_slicing(w, h, max_aspect_ratio):
            crop_h = min(h, max(1, int(round(w * target_aspect_ratio))))
            y0 = max(0, h - crop_h)
            cropped = im.convert("RGB").crop((0, y0, w, h))
            tmp_ref = (comic_dir / ".tmp_prev_ref.png").resolve()
            cropped.save(tmp_ref, format="PNG")
            return str(tmp_ref), tmp_ref

    return str(prev_colored_path.resolve()), None
