"""Comic-wide Style & Character Bible extraction with graceful non-quota fallback."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from backend.core.logger import get_logger
from backend.core.schemas import ComicManifest
from backend.pipeline.agy_runner import AgyRunner, QuotaExhaustedError

logger = get_logger("style_extractor")

_PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "extract_style_bible.txt"
_SCHEMA_PATH = Path(__file__).resolve().parent / "schemas" / "style_bible.schema.json"

DEFAULT_STYLE_BIBLE: dict[str, Any] = {
    "art_style": "细腻商业日系赛璐璐全彩漫画风，线条干净利落，色块明快通透",
    "lighting_palette": "自然柔和的商业全彩光影，冷暖对比协调，肤色自然红润，避免脏色与过曝",
    "characters": [
        {
            "identifier": "主要角色（按画面特征与前页参考保持一致）",
            "hair_color": "自然深黑或深棕发色，保持整部一致",
            "eye_color": "清晰深棕或深蓝瞳色，带自然高光",
            "outfit_colors": "简洁协调的日常或制服配色，保持整部连贯",
        }
    ],
    "environment_notes": "背景色调统一、层次分明，室内外光线随场景自然过渡，气泡底色保持纯白整洁",
}


def _uniform_sample_paths(paths: list[Path], max_samples: int = 5) -> list[Path]:
    if len(paths) <= max_samples:
        return paths
    n = len(paths)
    indices = [round(i * (n - 1) / (max_samples - 1)) for i in range(max_samples)]
    seen: set[int] = set()
    sampled: list[Path] = []
    for idx in indices:
        if idx not in seen:
            seen.add(idx)
            sampled.append(paths[idx])
    return sampled


def _validate_style_bible(data: dict[str, Any]) -> dict[str, Any]:
    required_str = ("art_style", "lighting_palette", "environment_notes")
    for key in required_str:
        val = data.get(key)
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"style_bible missing valid string field '{key}'")

    chars = data.get("characters")
    if not isinstance(chars, list):
        raise ValueError("style_bible 'characters' must be a list")

    normalized_chars: list[dict[str, str]] = []
    for item in chars:
        if not isinstance(item, dict):
            continue
        normalized_chars.append(
            {
                "identifier": str(item.get("identifier", "")),
                "hair_color": str(item.get("hair_color", "")),
                "eye_color": str(item.get("eye_color", "")),
                "outfit_colors": str(item.get("outfit_colors", "")),
            }
        )

    return {
        "art_style": data["art_style"].strip(),
        "lighting_palette": data["lighting_palette"].strip(),
        "characters": normalized_chars,
        "environment_notes": data["environment_notes"].strip(),
    }


def _save_json_atomic(target: Path, payload: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f"{target.name}.tmp.{os.getpid()}")
    try:
        tmp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp_path, target)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def ensure_style_bible(
    comic_dir: Path,
    manifest: ComicManifest,
    runner: AgyRunner,
) -> Path:
    """Ensure style_bible.json exists for the comic.

    Samples up to 5 pages uniformly from the first 20 pages. Re-raises QuotaExhaustedError;
    retries once on non-quota errors before gracefully falling back to DEFAULT_STYLE_BIBLE.
    """
    bible_path = (comic_dir / "style_bible.json").resolve()
    if bible_path.is_file():
        try:
            existing = json.loads(bible_path.read_text(encoding="utf-8"))
            _validate_style_bible(existing)
            return bible_path
        except Exception:
            logger.warning("Existing style_bible.json is invalid; regenerating.")

    first_20: list[Path] = []
    for ch in sorted(manifest.chapters, key=lambda c: c.chapter_index):
        for page in sorted(ch.pages, key=lambda p: p.page_index):
            raw_abs = (comic_dir / page.raw_path).resolve()
            if raw_abs.is_file():
                first_20.append(raw_abs)
                if len(first_20) >= 20:
                    break
        if len(first_20) >= 20:
            break

    if not first_20:
        logger.warning("No raw pages available for style extraction; writing default style bible.")
        _save_json_atomic(bible_path, DEFAULT_STYLE_BIBLE)
        return bible_path

    samples = _uniform_sample_paths(first_20, max_samples=5)
    sample_lines = "\n".join(f"- {p}" for p in samples)
    template = _PROMPT_PATH.read_text(encoding="utf-8")
    prompt = template.format(sample_image_paths=sample_lines)

    last_err: Exception | None = None
    for attempt in range(1, 3):
        try:
            logger.info(
                "Extracting Style & Character Bible for '%s' (attempt %d/2, %d samples)...",
                manifest.title,
                attempt,
                len(samples),
            )
            raw_json = runner.run_json_task(
                comic_dir=comic_dir,
                prompt_text=prompt,
                schema_path=_SCHEMA_PATH,
            )
            validated = _validate_style_bible(raw_json)
            _save_json_atomic(bible_path, validated)
            logger.info("Saved style_bible.json to %s", bible_path)
            return bible_path
        except QuotaExhaustedError:
            raise
        except Exception as exc:
            last_err = exc
            logger.warning("Style bible extraction attempt %d failed: %s", attempt, exc)

    logger.warning(
        "Falling back to default commercial full-color style bible after failure: %s",
        last_err,
    )
    _save_json_atomic(bible_path, DEFAULT_STYLE_BIBLE)
    return bible_path
