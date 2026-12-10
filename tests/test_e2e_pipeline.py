"""End-to-end sandbox acceptance tests for comic-ai-pipeline.

All tests execute strictly within pytest's `tmp_path` sandbox using a local Mock HTTP server
and a local Mock `agy` CLI script. Zero real `image-generator` quota is consumed and the real
project workspace is never mutated.
"""

from __future__ import annotations

import asyncio
import http.server
import json
import os
import socketserver
import stat
import sys
import threading
import time
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pytest
import yaml
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from typer.testing import CliRunner

from backend.cli import app as cli_app
from backend.core.config import AppConfig, load_config
from backend.core.manifest_manager import (
    RenderLockError,
    comic_render_lock,
    load_manifest,
    save_manifest_atomic,
)
from backend.core.schemas import ChapterItem, ComicManifest, PageItem
from backend.crawler.generic_adapter import crawl_site, load_site_config
from backend.pipeline.agy_runner import AgyRunner
from backend.pipeline.image_slicer import compute_slice_ranges, get_slice_cache_dir
from backend.pipeline.renderer import render_comic
from backend.pipeline.style_extractor import DEFAULT_STYLE_BIBLE, ensure_style_bible
from backend.server.app import create_app


# ---------------------------------------------------------------------------
# Helpers: synthetic manga images & local Mock HTTP server
# ---------------------------------------------------------------------------


def _make_manga_bytes(
    width: int,
    height: int,
    fmt: str = "PNG",
    seed: int = 1,
    color_mode: str = "L",
) -> bytes:
    """Create a synthetic high-contrast manga page image with distinct geometric panels."""
    img = Image.new("RGB", (width, height), (250, 250, 250))
    draw = ImageDraw.Draw(img)
    # Draw panel borders and diagonal lines so stddev is well above 1.0
    step = max(20, min(width, height) // 8)
    for y in range(10, height - 10, step):
        shade = (seed * 37 + y) % 140
        draw.rectangle([15, y, width - 15, min(height - 10, y + step // 2)], outline=(shade, shade, shade), width=3)
        draw.line([(20, y), (width - 20, min(height - 10, y + step // 2))], fill=(30, 30, 30), width=2)
    if color_mode == "L":
        img = img.convert("L")
    buf = BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def _make_tall_manga_with_gutter(path: Path, width: int = 400, height: int = 1350) -> None:
    """Create a tall image (H/W = 3.375 > 2.2) with a clean white horizontal gutter around y=600
    and a short tail (< 35% of target_h=600) so tail-merging yields exactly 2 slices."""
    img = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    # Top panel region: y = 10..580
    for y in range(10, 580, 30):
        draw.rectangle([10, y, width - 10, y + 15], fill=(40, 40, 40))
    # Pure white gutter: y = 585..615 (zero variance right around ideal cut y=600)
    # Bottom region: y = 620..1340 (length 720 = 600 + 120 tail; 120 < 600*0.35=210 => merged!)
    for y in range(620, height - 10, 30):
        draw.rectangle([10, y, width - 10, y + 15], fill=(60, 60, 60))
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="PNG")


class _MockSiteState:
    def __init__(self) -> None:
        self.chapters: list[dict[str, str]] = [
            {"id": "ch1", "title": "第1话 初遇", "href": "/chapter/ch1#top"},
        ]
        self.img_bytes: dict[str, tuple[bytes, str, float]] = {
            # Out-of-order delays: page 1 is slower than page 3 to verify strict ordering
            "1": (_make_manga_bytes(420, 600, "JPEG", seed=1), "image/jpeg", 0.12),
            "2": (_make_manga_bytes(420, 620, "PNG", seed=2), "image/png", 0.05),
            "3": (_make_manga_bytes(420, 640, "JPEG", seed=3), "image/jpeg", 0.01),
            "4": (_make_manga_bytes(420, 580, "PNG", seed=4), "image/png", 0.02),
            "5": (_make_manga_bytes(420, 590, "PNG", seed=5), "image/png", 0.01),
            "small": (_make_manga_bytes(60, 60, "PNG", seed=9), "image/png", 0.0),
            "ad": (_make_manga_bytes(500, 120, "JPEG", seed=8), "image/jpeg", 0.0),
        }


def _start_mock_http_server(state: _MockSiteState) -> tuple[socketserver.TCPServer, str]:
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_html(self, html: str) -> None:
            data = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path == "/comic/1":
                ch_lis = "".join(
                    f'<li><a class="ch-link" href="{c["href"]}">{c["title"]}</a></li>'
                    for c in state.chapters
                )
                self._send_html(
                    f"""<!doctype html><html><body>
                    <h1 class="comic-title">进击的测试漫画</h1>
                    <ul class="chapter-list">{ch_lis}</ul>
                    </body></html>"""
                )
                return

            if path in ("/chapter/ch1", "/chapter/ch0", "/chapter/ch2"):
                # Virtual-scroll reader: mounts img1 & img2 initially, unmounts img1 on scroll and mounts img3
                # Also includes an excluded banner ad, a data:image placeholder, and a small <250px icon.
                img_ids = ["1", "2", "3"] if path == "/chapter/ch1" else ["4", "5"]
                self._send_html(
                    f"""<!doctype html><html><body style="height: 2800px; margin: 0;">
                    <div class="reader-box" id="reader">
                      <img class="page-img" src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" data-src="/img?id={img_ids[0]}" />
                      <img class="page-img" src="/img?id=small" />
                      <img class="page-img" data-src="/banner/ad.jpg" />
                      <img class="page-img" data-src="/img?id={img_ids[1]}" />
                    </div>
                    <script>
                      let mountedLate = false;
                      window.addEventListener('scroll', () => {{
                        if (window.scrollY > 300 && !mountedLate) {{
                          mountedLate = true;
                          const box = document.getElementById('reader');
                          // Simulate virtual scroll unmounting the first page node
                          const first = box.querySelector('img');
                          if (first) first.remove();
                          const lastImg = document.createElement('img');
                          lastImg.className = 'page-img';
                          lastImg.setAttribute('data-src', '/img?id={img_ids[-1]}');
                          box.appendChild(lastImg);
                        }}
                      }});
                    </script>
                    </body></html>"""
                )
                return

            if path == "/chapter/nextpage":
                self._send_html(
                    """<!doctype html><html><body>
                    <div class="reader-box" id="reader">
                      <img class="page-img" data-src="/img?id=1" />
                    </div>
                    <button id="next-btn" class="next-page">Next</button>
                    <script>
                      let cur = 1;
                      const pages = ['/img?id=1', '/img?id=2', '/img?id=3'];
                      const btn = document.getElementById('next-btn');
                      btn.addEventListener('click', () => {
                        cur += 1;
                        if (cur <= pages.length) {
                          document.getElementById('reader').innerHTML =
                            '<img class="page-img" data-src="' + pages[cur - 1] + '" />';
                        }
                        if (cur >= pages.length) {
                          btn.disabled = true;
                        }
                      });
                    </script>
                    </body></html>"""
                )
                return

            if path == "/img":
                img_id = qs.get("id", ["1"])[0]
                data, ctype, delay = state.img_bytes.get(img_id, state.img_bytes["1"])
                if delay > 0:
                    time.sleep(delay)
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return

            if path == "/banner/ad.jpg":
                data, ctype, _ = state.img_bytes["ad"]
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return

            self.send_response(404)
            self.end_headers()

    class ThreadedServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True

    server = ThreadedServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


# ---------------------------------------------------------------------------
# Helper: Mock `agy` executable script inside tmp_path
# ---------------------------------------------------------------------------


def _create_mock_agy(tmp_path: Path, state_file: Path) -> Path:
    """Create a Python executable mock `agy` CLI that records every invocation and simulates
    JSON extraction, full-color rendering, 429 quota, safety blocks, and blank images."""
    script = tmp_path / "mock_agy.py"
    code = f"""#!{sys.executable}
import json
import re
import sys
from pathlib import Path
from PIL import Image, ImageDraw

STATE_FILE = Path({str(state_file)!r})

def load_state():
    return json.loads(STATE_FILE.read_text(encoding="utf-8"))

def save_state(st):
    STATE_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")

def main():
    args = sys.argv[1:]
    if "--version" in args:
        print("agy mock 1.0.0")
        return 0

    st = load_state()
    prompt_arg = ""
    if "-p" in args:
        prompt_arg = args[args.index("-p") + 1]

    # Locate prompt file path from short command
    m = re.search(r"instructions in (.+)$", prompt_arg)
    prompt_file = Path(m.group(1).strip()) if m else None
    prompt_text = prompt_file.read_text(encoding="utf-8") if prompt_file and prompt_file.is_file() else ""

    call_record = {{
        "args": args,
        "prompt_file": str(prompt_file) if prompt_file else None,
        "prompt_file_exists_during_run": bool(prompt_file and prompt_file.is_file()),
        "is_json": "--json-schema" in args,
        "prompt_text": prompt_text,
    }}

    if "--json-schema" in args:
        st["calls"].append(call_record)
        mode = st.get("style_mode", "markdown_envelope")
        save_state(st)
        if mode == "quota":
            print("HTTP 429 RESOURCE_EXHAUSTED", file=sys.stderr)
            return 1
        if mode == "bad_json":
            print("not valid json output at all")
            return 0
        bible = {{
            "art_style": "细腻日系赛璐璐全彩漫画风",
            "lighting_palette": "温暖通透商业全彩",
            "characters": [
                {{
                    "identifier": "黑发少年主角",
                    "hair_color": "深黑色",
                    "eye_color": "琥珀色",
                    "outfit_colors": "深蓝制服配白色衬衫"
                }}
            ],
            "environment_notes": "晴朗自然光"
        }}
        if mode == "markdown_envelope":
            envelope = {{"result": "```json\\n" + json.dumps(bible, ensure_ascii=False) + "\\n```"}}
            print(json.dumps(envelope, ensure_ascii=False))
            return 0
        print(json.dumps(bible, ensure_ascii=False))
        return 0

    # Image generation task: extract raw_path, prev_colored_path, output_path
    out_match = re.search(r"精确目标路径：`([^`]+)`", prompt_text)
    raw_match = re.search(r"当前待处理黑白漫画原图（核心底图）：`([^`]+)`", prompt_text)
    prev_match = re.search(r"上一页/上一片已上色成图[^`]*：`([^`]+)`", prompt_text)

    out_path = Path(out_match.group(1)) if out_match else None
    raw_path = Path(raw_match.group(1)) if raw_match else None
    prev_ref = prev_match.group(1) if prev_match else "无"

    call_record["raw_path"] = str(raw_path) if raw_path else None
    call_record["output_path"] = str(out_path) if out_path else None
    call_record["prev_ref"] = prev_ref
    if prev_ref != "无" and Path(prev_ref).is_file():
        with Image.open(prev_ref) as pim:
            call_record["prev_ref_size"] = list(pim.size)

    # Pop next scripted behavior if queued, else default "ok"
    queue = st.get("image_behaviors", [])
    behavior = queue.pop(0) if queue else "ok"
    call_record["behavior"] = behavior
    st["calls"].append(call_record)
    save_state(st)

    if behavior == "quota":
        print("Error 429 RESOURCE_EXHAUSTED: quota exceeded", file=sys.stderr)
        return 1
    if behavior == "safety":
        print("Request refused due to content policy / safety violation", file=sys.stderr)
        return 1
    if behavior == "blank":
        assert out_path is not None
        out_path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (400, 600), (255, 255, 255)).save(out_path, format="PNG")
        print(f"Saved {{out_path}}")
        return 0

    # Normal colorful output matching raw image dimensions
    assert out_path is not None and raw_path is not None
    with Image.open(raw_path) as rim:
        w, h = rim.size
    colored = Image.new("RGB", (w, h), (235, 245, 255))
    draw = ImageDraw.Draw(colored)
    for y in range(0, h, 40):
        draw.rectangle([10, y + 5, w - 10, min(h - 1, y + 25)], fill=(60, 130, 210), outline=(220, 90, 70), width=2)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    colored.save(out_path, format="PNG")
    print(f"OK: {{out_path}}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
"""
    script.write_text(code, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script


# ---------------------------------------------------------------------------
# Test 1: Crawl, virtual scroll, next_page, dry-run, and incremental chapter updates
# ---------------------------------------------------------------------------


def test_crawl_order_and_incremental_update(tmp_path: Path) -> None:
    site_state = _MockSiteState()
    server, base_url = _start_mock_http_server(site_state)
    try:
        app_cfg = AppConfig(
            library_dir=str(tmp_path / "library"),
            sessions_dir=str(tmp_path / "sessions"),
            logs_dir=str(tmp_path / "logs"),
            request_delay_sec=0.0,
            download_concurrency=4,
            base_dir=tmp_path,
        )

        site_yaml = tmp_path / "mock_site.yaml"
        site_yaml.write_text(
            yaml.safe_dump(
                {
                    "site_name": "mock_manga",
                    "base_url": base_url,
                    "auth_mode": "none",
                    "comic_detail": {
                        "title_selector": "h1.comic-title",
                        "chapter_item_selector": "ul.chapter-list li",
                        "chapter_title_selector": "a.ch-link",
                        "chapter_link_selector": "a.ch-link",
                        "reverse_chapters": False,
                    },
                    "chapter_reader": {
                        "pagination_mode": "vertical_scroll",
                        "image_selector": ".reader-box img.page-img",
                        "image_attrs": ["data-src", "src"],
                        "exclude_url_patterns": ["banner", "advert"],
                        "min_image_width": 250,
                        "scroll_step_px": 500,
                        "scroll_wait_ms": 150,
                        "page_timeout_ms": 10000,
                    },
                },
                allow_unicode=True,
            ),
            encoding="utf-8",
        )
        site_cfg = load_site_config(site_yaml)

        # 1. Dry-run should preview without creating any files in library/
        dry_reports = asyncio.run(
            crawl_site(site_cfg, app_cfg, comic_url=f"{base_url}/comic/1", dry_run=True)
        )
        assert len(dry_reports) == 1
        assert dry_reports[0].title == "进击的测试漫画"
        assert dry_reports[0].chapter_count == 1
        assert len(dry_reports[0].sample_image_urls) == 3
        assert all("/banner/" not in u and "small" not in u for u in dry_reports[0].sample_image_urls)
        assert not (tmp_path / "library").exists()

        # 2. Real single-comic crawl
        manifests = asyncio.run(
            crawl_site(site_cfg, app_cfg, comic_url=f"{base_url}/comic/1", dry_run=False)
        )
        assert len(manifests) == 1
        m = manifests[0]
        assert "进击的测试漫画" in m.slug
        assert len(m.chapters) == 1
        ch1 = m.chapters[0]
        assert ch1.chapter_code == "ch_0001"
        assert ch1.chapter_index == 1
        assert len(ch1.pages) == 3
        # Verify strict reading order despite out-of-order HTTP delays (heights: 600, 620, 640)
        assert [p.page_index for p in ch1.pages] == [1, 2, 3]
        assert [p.filename for p in ch1.pages] == ["0001.jpg", "0002.png", "0003.jpg"]
        assert [p.height for p in ch1.pages] == [600, 620, 640]
        assert all(p.width == 420 for p in ch1.pages)

        # 3. Simulate ch_0001 page 1 already rendered ('done'), then site inserts ch0 at front and ch2 at tail
        comic_dir = tmp_path / "library" / m.slug
        ch1.pages[0].status = "done"
        save_manifest_atomic(comic_dir, m)

        site_state.chapters = [
            {"id": "ch0", "title": "第0话 序章", "href": "/chapter/ch0"},
            {"id": "ch1", "title": "第1话 初遇", "href": "/chapter/ch1#new-anchor"},
            {"id": "ch2", "title": "第2话 续篇", "href": "/chapter/ch2"},
        ]
        updated = asyncio.run(
            crawl_site(site_cfg, app_cfg, comic_url=f"{base_url}/comic/1", dry_run=False)
        )[0]
        assert len(updated.chapters) == 3
        # Ch0 inserted at front -> chapter_index=1, new physical dir ch_0002
        assert updated.chapters[0].title == "第0话 序章"
        assert updated.chapters[0].chapter_index == 1
        assert updated.chapters[0].chapter_code == "ch_0002"
        # Original Ch1 -> chapter_index=2, physical dir LOCKED to ch_0001, page 1 STILL 'done'!
        assert updated.chapters[1].title == "第1话 初遇"
        assert updated.chapters[1].chapter_index == 2
        assert updated.chapters[1].chapter_code == "ch_0001"
        assert updated.chapters[1].pages[0].status == "done"
        # Ch2 appended at tail -> chapter_index=3, physical dir ch_0003
        assert updated.chapters[2].title == "第2话 续篇"
        assert updated.chapters[2].chapter_index == 3
        assert updated.chapters[2].chapter_code == "ch_0003"

        # 4. Verify next_page pagination mode
        site_cfg_next = site_cfg.model_copy(
            update={
                "chapter_reader": site_cfg.chapter_reader.model_copy(
                    update={
                        "pagination_mode": "next_page",
                        "next_page_selector": "button#next-btn",
                    }
                )
            }
        )
        from backend.crawler.auth_manager import AuthManager
        from backend.crawler.generic_adapter import GenericSiteAdapter

        async def _check_next_page() -> list[str]:
            adapter = GenericSiteAdapter(site_cfg_next)
            auth = AuthManager("mock_next", "none", tmp_path / "sessions")
            async with auth.open_context() as ctx:
                pg = await ctx.new_page()
                try:
                    return await adapter.fetch_chapter_images(pg, f"{base_url}/chapter/nextpage")
                finally:
                    await pg.close()

        next_urls = asyncio.run(_check_next_page())
        assert [urlparse(u).query for u in next_urls] == ["id=1", "id=2", "id=3"]
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# Test 2: Slicing, slice-level resume, 429 pause, safety backtrack, blank reject,
#         prev_ref crop, --force single page, zombie/active locks, style fallback
# ---------------------------------------------------------------------------


def test_slicing_render_resume_locks_and_style_bible(tmp_path: Path) -> None:
    state_file = tmp_path / "mock_agy_state.json"
    state_file.write_text(
        json.dumps({"style_mode": "markdown_envelope", "image_behaviors": [], "calls": []}),
        encoding="utf-8",
    )
    mock_agy = _create_mock_agy(tmp_path, state_file)

    app_cfg = AppConfig(
        agy_bin=str(mock_agy),
        page_interval_sec=0.0,
        max_aspect_ratio_before_slice=2.2,
        target_slice_aspect_ratio=1.5,
        min_tail_slice_ratio=0.35,
        min_valid_image_dim=200,
        library_dir=str(tmp_path / "library"),
        sessions_dir=str(tmp_path / "sessions"),
        logs_dir=str(tmp_path / "logs"),
        base_dir=tmp_path,
    )

    comic_dir = tmp_path / "library" / "test-comic-123456"
    raw_dir = comic_dir / "raw" / "ch_0001"
    raw_dir.mkdir(parents=True, exist_ok=True)

    # Page 1: tall image (400x1350, H/W=3.375 > 2.2) with white gutter at y~600 & short tail
    p1_raw = raw_dir / "0001.png"
    _make_tall_manga_with_gutter(p1_raw, width=400, height=1350)
    with Image.open(p1_raw) as im:
        ranges = compute_slice_ranges(im, target_aspect_ratio=1.5, min_tail_ratio=0.35)
    assert len(ranges) == 2
    assert 585 <= ranges[0][1] <= 615  # Cut cleanly inside white gutter
    assert ranges[1][1] == 1350  # Short tail merged into slice 2

    # Page 2: normal (will hit safety block)
    p2_raw = raw_dir / "0002.png"
    p2_raw.write_bytes(_make_manga_bytes(400, 600, "PNG", seed=2))
    # Page 3: normal (should backtrack prev_colored_path to Page 1 & crop bottom transition!)
    p3_raw = raw_dir / "0003.png"
    p3_raw.write_bytes(_make_manga_bytes(400, 600, "PNG", seed=3))
    # Page 4: normal (will return pure white blank dead image -> rejected as failed)
    p4_raw = raw_dir / "0004.png"
    p4_raw.write_bytes(_make_manga_bytes(400, 600, "PNG", seed=4))

    manifest = ComicManifest(
        comic_id="test-comic-123456",
        title="切片测试漫画",
        slug="test-comic-123456",
        source_url="https://example.com/test",
        chapters=[
            ChapterItem(
                chapter_index=1,
                chapter_code="ch_0001",
                title="第1话",
                source_url="https://example.com/test/ch1",
                status="crawled",
                pages=[
                    PageItem(
                        page_index=1, filename="0001.png",
                        raw_path="raw/ch_0001/0001.png", processed_path="processed/ch_0001/0001.png",
                        width=400, height=1350, status="pending",
                    ),
                    PageItem(
                        page_index=2, filename="0002.png",
                        raw_path="raw/ch_0001/0002.png", processed_path="processed/ch_0001/0002.png",
                        width=400, height=600, status="pending",
                    ),
                    PageItem(
                        page_index=3, filename="0003.png",
                        raw_path="raw/ch_0001/0003.png", processed_path="processed/ch_0001/0003.png",
                        width=400, height=600, status="pending",
                    ),
                    PageItem(
                        page_index=4, filename="0004.png",
                        raw_path="raw/ch_0001/0004.png", processed_path="processed/ch_0001/0004.png",
                        width=400, height=600, status="pending",
                    ),
                ],
            )
        ],
    )
    save_manifest_atomic(comic_dir, manifest)

    # A. --limit 1: extracts style_bible (markdown envelope), renders slice 1 of page 1, keeps slices & status pending
    s1 = render_comic(comic_dir, app_cfg, limit=1)
    assert s1.calls_made == 1
    assert s1.stopped_by_limit is True
    assert (comic_dir / "style_bible.json").is_file()
    assert not (comic_dir / ".tmp_task_prompt.txt").exists()  # temp prompt cleaned up
    slice_dir = get_slice_cache_dir(comic_dir, "ch_0001", 1)
    assert (slice_dir / "done_slice_001.png").is_file()
    assert not (slice_dir / "done_slice_002.png").is_file()
    m_after_limit = load_manifest(comic_dir)
    assert m_after_limit is not None
    assert m_after_limit.chapters[0].pages[0].status == "pending"

    # B. Next run hits 429 on slice 2 -> marks page 1 'paused_quota' and keeps slice 1 cached
    st = json.loads(state_file.read_text(encoding="utf-8"))
    st["image_behaviors"] = ["quota"]
    state_file.write_text(json.dumps(st), encoding="utf-8")

    s2 = render_comic(comic_dir, app_cfg)
    assert s2.paused_quota is True
    assert s2.calls_made == 1
    m_after_quota = load_manifest(comic_dir)
    assert m_after_quota is not None
    assert m_after_quota.chapters[0].pages[0].status == "paused_quota"
    assert (slice_dir / "done_slice_001.png").is_file()

    # C. Resume: skips cached slice 1 (0 duplicate calls!), finishes slice 2 & stitches page 1,
    #    then page 2 -> safety blocked, page 3 -> ok (backtracks to tall page 1 via cropped .tmp_prev_ref.png),
    #    page 4 -> blank dead image -> failed!
    st = json.loads(state_file.read_text(encoding="utf-8"))
    calls_before_resume = len(st["calls"])
    st["image_behaviors"] = ["ok", "safety", "ok", "blank"]
    state_file.write_text(json.dumps(st), encoding="utf-8")

    s3 = render_comic(comic_dir, app_cfg)
    assert s3.paused_quota is False
    assert s3.pages_completed == 2  # Page 1 + Page 3
    assert s3.pages_blocked == 1    # Page 2
    assert s3.pages_failed == 1     # Page 4 (blank image rejected)
    assert not slice_dir.exists()   # Slice cache cleaned up after stitching
    assert not (comic_dir / ".tmp_prev_ref.png").exists()  # Temp prev ref cleaned up

    m_final = load_manifest(comic_dir)
    assert m_final is not None
    statuses = [p.status for p in m_final.chapters[0].pages]
    assert statuses == ["done", "blocked_safety", "done", "failed"]

    # Verify stitched page 1 is valid RGB PNG with full height 1350
    with Image.open(comic_dir / "processed" / "ch_0001" / "0001.png") as stitched:
        assert stitched.mode == "RGB"
        assert stitched.size == (400, 1350)

    # Verify resume calls: slice 1 was NOT re-run; page 3 received cropped prev_ref (400x600) from tall page 1!
    st_after = json.loads(state_file.read_text(encoding="utf-8"))
    resume_calls = st_after["calls"][calls_before_resume:]
    assert len(resume_calls) == 4  # p1 slice2, p2, p3, p4
    assert all(c["prompt_file_exists_during_run"] for c in resume_calls)
    assert "raw_slice_002.png" in (resume_calls[0]["raw_path"] or "")
    # Page 3 call (index 2 in resume_calls) should have used .tmp_prev_ref.png cropped to 400x600
    assert ".tmp_prev_ref.png" in resume_calls[2]["prev_ref"]
    assert resume_calls[2]["prev_ref_size"] == [400, 600]

    # D. Targeted single-page --chapter --page --force
    st_force = json.loads(state_file.read_text(encoding="utf-8"))
    calls_before_force = len(st_force["calls"])
    st_force["image_behaviors"] = ["ok"]
    state_file.write_text(json.dumps(st_force), encoding="utf-8")

    s_force = render_comic(comic_dir, app_cfg, chapter_code="ch_0001", page_index=3, force=True)
    assert s_force.calls_made == 1
    assert s_force.pages_completed == 1
    st_force_after = json.loads(state_file.read_text(encoding="utf-8"))
    assert len(st_force_after["calls"]) == calls_before_force + 1
    assert "0003.png" in (st_force_after["calls"][-1]["raw_path"] or "")

    # E. Zombie lock self-healing & active lock rejection
    lock_path = comic_dir / ".render.lock"
    lock_path.write_text(json.dumps({"pid": 99999999}), encoding="utf-8")
    with comic_render_lock(comic_dir):
        assert lock_path.is_file()
        with pytest.raises(RenderLockError):
            with comic_render_lock(comic_dir):
                pass
    assert not lock_path.exists()

    # F. Style extractor graceful fallback on non-quota parse error
    fallback_dir = tmp_path / "library" / "fallback-comic"
    (fallback_dir / "raw" / "ch_0001").mkdir(parents=True, exist_ok=True)
    (fallback_dir / "raw" / "ch_0001" / "0001.png").write_bytes(_make_manga_bytes(300, 400))
    fb_manifest = ComicManifest(
        comic_id="fallback-comic",
        title="降级测试",
        slug="fallback-comic",
        source_url="https://example.com/fb",
        chapters=[
            ChapterItem(
                chapter_index=1,
                chapter_code="ch_0001",
                title="Ch1",
                source_url="https://example.com/fb/1",
                pages=[
                    PageItem(
                        page_index=1, filename="0001.png",
                        raw_path="raw/ch_0001/0001.png", processed_path="processed/ch_0001/0001.png",
                    )
                ],
            )
        ],
    )
    st_fb = json.loads(state_file.read_text(encoding="utf-8"))
    st_fb["style_mode"] = "bad_json"
    state_file.write_text(json.dumps(st_fb), encoding="utf-8")
    bible_path = ensure_style_bible(fallback_dir, fb_manifest, AgyRunner(app_cfg))
    saved_bible = json.loads(bible_path.read_text(encoding="utf-8"))
    assert saved_bible["art_style"] == DEFAULT_STYLE_BIBLE["art_style"]


# ---------------------------------------------------------------------------
# Test 3: FastAPI Web UI server & CLI status/doctor
# ---------------------------------------------------------------------------


def test_web_api_security_and_cli_commands(tmp_path: Path) -> None:
    lib_dir = tmp_path / "library"
    comic_dir = lib_dir / "web-demo-abcdef"
    (comic_dir / "raw" / "ch_0001").mkdir(parents=True, exist_ok=True)
    (comic_dir / "processed" / "ch_0001").mkdir(parents=True, exist_ok=True)

    (comic_dir / "raw" / "ch_0001" / "0001.jpg").write_bytes(_make_manga_bytes(400, 600, "JPEG"))
    (comic_dir / "raw" / "ch_0001" / "0002.jpg").write_bytes(_make_manga_bytes(400, 650, "JPEG"))
    (comic_dir / "processed" / "ch_0001" / "0001.png").write_bytes(_make_manga_bytes(400, 600, "PNG"))

    # Deliberately omit cover_path to verify automatic fallback to ch1 page 1 display_url
    manifest = ComicManifest(
        comic_id="web-demo-abcdef",
        title="书架演示漫画",
        slug="web-demo-abcdef",
        cover_path=None,
        source_url="https://example.com/web-demo",
        chapters=[
            ChapterItem(
                chapter_index=2,
                chapter_code="ch_0002",
                title="第2话",
                source_url="https://example.com/web-demo/2",
                status="crawled",
                pages=[],
            ),
            ChapterItem(
                chapter_index=1,
                chapter_code="ch_0001",
                title="第1话",
                source_url="https://example.com/web-demo/1",
                status="partial_failed",
                pages=[
                    PageItem(
                        page_index=2, filename="0002.jpg",
                        raw_path="raw/ch_0001/0002.jpg", processed_path="processed/ch_0001/0002.png",
                        width=400, height=650, status="paused_quota",
                    ),
                    PageItem(
                        page_index=1, filename="0001.jpg",
                        raw_path="raw/ch_0001/0001.jpg", processed_path="processed/ch_0001/0001.png",
                        width=400, height=600, status="done",
                    ),
                ],
            ),
        ],
    )
    save_manifest_atomic(comic_dir, manifest)

    # Create a minimal dist dir to verify SPA fallback does NOT swallow /api or /media 404s
    fake_dist = tmp_path / "dist"
    fake_dist.mkdir(parents=True, exist_ok=True)
    (fake_dist / "index.html").write_text("<html><body>SPA_INDEX</body></html>", encoding="utf-8")

    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "agy_bin": "agy",
                "library_dir": "library",
                "sessions_dir": "sessions",
                "logs_dir": "logs",
            }
        ),
        encoding="utf-8",
    )
    app_cfg = load_config(cfg_path)

    web_app = create_app(app_cfg, frontend_dist=fake_dist)
    client = TestClient(web_app)

    # 1. Bookshelf list & fuzzy search & missing cover fallback
    r_list = client.get("/api/comics")
    assert r_list.status_code == 200
    comics = r_list.json()
    assert len(comics) == 1
    c = comics[0]
    assert c["title"] == "书架演示漫画"
    assert c["total_chapters"] == 2
    assert c["total_pages"] == 2
    assert c["processed_pages"] == 1
    assert c["paused_pages"] == 1
    assert c["cover_url"] is not None
    assert "/media/web-demo-abcdef/processed/ch_0001/0001.png?v=" in c["cover_url"]

    assert len(client.get("/api/comics?q=演示").json()) == 1
    assert len(client.get("/api/comics?q=不存在").json()) == 0

    # 2. Comic detail: chapters sorted by chapter_index ascending
    r_detail = client.get("/api/comics/web-demo-abcdef")
    assert r_detail.status_code == 200
    chs = r_detail.json()["chapters"]
    assert [ch["chapter_code"] for ch in chs] == ["ch_0001", "ch_0002"]

    # 3. Chapter detail: pages sorted by page_index asc, ?v=mtime on done, raw_url fallback on pending
    r_ch = client.get("/api/comics/web-demo-abcdef/chapters/ch_0001")
    assert r_ch.status_code == 200
    ch_data = r_ch.json()
    assert ch_data["prev_chapter_code"] is None
    assert ch_data["next_chapter_code"] == "ch_0002"
    pages = ch_data["pages"]
    assert [p["page_index"] for p in pages] == [1, 2]
    assert pages[0]["width"] == 400 and pages[0]["height"] == 600
    assert pages[0]["is_processed"] is True
    assert "?v=" in pages[0]["display_url"]
    assert pages[1]["is_processed"] is False
    assert pages[1]["display_url"] == pages[1]["raw_url"]

    # 4. Media serving + 404 guards + path traversal defense
    assert client.get(pages[0]["display_url"]).status_code == 200
    r_api_404 = client.get("/api/notfound")
    assert r_api_404.status_code == 404
    assert "SPA_INDEX" not in r_api_404.text
    r_media_404 = client.get("/media/notfound")
    assert r_media_404.status_code == 404
    assert "SPA_INDEX" not in r_media_404.text
    r_trav = client.get("/media/web-demo-abcdef/%2e%2e/%2e%2e/config.yaml")
    assert r_trav.status_code in (403, 404)

    # 5. CLI status & doctor exit cleanly and create logs/pipeline.log inside tmp_path
    runner = CliRunner()
    res_status = runner.invoke(cli_app, ["status", "--config", str(cfg_path)])
    assert res_status.exit_code == 0
    assert "web-demo-abcdef" in res_status.stdout

    res_doctor = runner.invoke(cli_app, ["doctor", "--config", str(cfg_path)])
    assert res_doctor.exit_code == 0
    assert "Comic AI Pipeline Doctor" in res_doctor.stdout
    assert (tmp_path / "logs" / "pipeline.log").is_file()

    # 6. Management APIs: /api/sites CRUD, /api/config GET/PUT, /api/jobs
    sites_sandbox = tmp_path / "sites"
    mgmt_app = create_app(app_cfg, frontend_dist=fake_dist, sites_dir=sites_sandbox)
    mgmt_client = TestClient(mgmt_app)

    assert mgmt_client.get("/api/sites").json() == []
    r_save = mgmt_client.post(
        "/api/sites",
        json={
            "filename": "demo_site.yaml",
            "config": {
                "site_name": "demo_site",
                "base_url": "https://demo.example.com",
                "auth_mode": "none",
                "comic_detail": {
                    "title_selector": "h1",
                    "chapter_item_selector": "ul li",
                    "chapter_title_selector": "a",
                    "chapter_link_selector": "a",
                    "reverse_chapters": True,
                },
                "chapter_reader": {
                    "pagination_mode": "vertical_scroll",
                    "image_selector": ".reader img",
                },
            },
        },
    )
    assert r_save.status_code == 200
    assert (sites_sandbox / "demo_site.yaml").is_file()
    assert len(mgmt_client.get("/api/sites").json()) == 1
    assert mgmt_client.post("/api/sites", json={"filename": "../evil.yaml", "config": r_save.json()["config"]}).status_code == 400
    assert mgmt_client.delete("/api/sites/demo_site.yaml").status_code == 200
    assert not (sites_sandbox / "demo_site.yaml").exists()

    r_cfg = mgmt_client.put(
        "/api/config",
        json={
            "agy_bin": "agy",
            "agy_mode": "auto",
            "dangerously_skip_permissions": False,
            "agy_timeout_sec": 240,
            "page_interval_sec": 5.0,
            "request_delay_sec": 1.0,
            "download_concurrency": 6,
            "max_aspect_ratio_before_slice": 2.2,
            "target_slice_aspect_ratio": 1.5,
            "min_tail_slice_ratio": 0.35,
            "min_valid_image_dim": 200,
        },
    )
    assert r_cfg.status_code == 200
    assert r_cfg.json()["agy_timeout_sec"] == 240
    assert load_config(cfg_path).agy_timeout_sec == 240
    assert mgmt_client.get("/api/jobs").status_code == 200
