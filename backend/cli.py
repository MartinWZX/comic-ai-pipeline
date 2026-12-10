"""Unified Typer CLI for comic-ai-pipeline."""

from __future__ import annotations

import asyncio
import importlib
import shutil
import subprocess
from pathlib import Path
from typing import Optional

import typer

from backend.core.config import AppConfig, load_config
from backend.core.logger import get_logger, setup_logger
from backend.core.manifest_manager import load_manifest
from backend.crawler.generic_adapter import crawl_site, load_site_config
from backend.pipeline.renderer import RenderSummary, render_comic

app = typer.Typer(
    name="comic-ai-pipeline",
    help="Local end-to-end manga crawling, full-color Simplified Chinese translation, and Web UI.",
    no_args_is_help=True,
)

_STATE: dict[str, Optional[Path]] = {"config": None}


def _init_runtime(config: Optional[Path]) -> AppConfig:
    cfg_path = config or _STATE.get("config")
    app_cfg = load_config(cfg_path)
    setup_logger(app_cfg.logs_path)
    return app_cfg


def _resolve_target_comic_dirs(app_cfg: AppConfig, comic: str) -> list[Path]:
    lib_dir = app_cfg.library_path
    if not lib_dir.is_dir():
        return []
    if comic == "all":
        return sorted(
            d for d in lib_dir.iterdir() if d.is_dir() and (d / "manifest.json").is_file()
        )
    target = lib_dir / comic
    if target.is_dir() and (target / "manifest.json").is_file():
        return [target]
    raise typer.BadParameter(f"Comic '{comic}' not found in {lib_dir}")


def _print_render_summary(summary: RenderSummary) -> None:
    flags: list[str] = []
    if summary.paused_quota:
        flags.append("PAUSED_QUOTA")
    if summary.stopped_by_limit:
        flags.append("LIMIT_REACHED")
    if summary.interrupted:
        flags.append("INTERRUPTED")
    flag_str = f" [{', '.join(flags)}]" if flags else ""
    typer.echo(
        f"Render summary ({summary.slug} | {summary.title}): "
        f"calls={summary.calls_made}, done={summary.pages_completed}, "
        f"failed={summary.pages_failed}, blocked={summary.pages_blocked}{flag_str}"
    )


@app.callback()
def main_callback(
    config: Optional[Path] = typer.Option(
        None,
        "--config",
        help="Path to config.yaml (defaults to ./config.yaml).",
    ),
) -> None:
    """Global options shared across subcommands."""
    _STATE["config"] = config


@app.command("doctor")
def cmd_doctor(
    config: Optional[Path] = typer.Option(None, "--config", help="Path to config.yaml."),
) -> None:
    """Check Python dependencies, Playwright Chromium, agy CLI, and frontend/dist."""
    app_cfg = _init_runtime(config)
    logger = get_logger("cli")
    logger.info("Running doctor diagnostics...")

    typer.echo("=== Comic AI Pipeline Doctor ===")

    # 1. Python dependencies
    required_pkgs = [
        ("playwright", "playwright"),
        ("pillow", "PIL"),
        ("pydantic", "pydantic"),
        ("fastapi", "fastapi"),
        ("uvicorn", "uvicorn"),
        ("pyyaml", "yaml"),
        ("typer", "typer"),
        ("httpx", "httpx"),
        ("pytest", "pytest"),
    ]
    missing_pkgs: list[str] = []
    for display_name, mod_name in required_pkgs:
        try:
            importlib.import_module(mod_name)
            typer.echo(f"[OK]   Python package: {display_name}")
        except ImportError:
            missing_pkgs.append(display_name)
            typer.echo(f"[MISS] Python package: {display_name}")

    # 2. Playwright Chromium
    chromium_ok = False
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            exe = pw.chromium.executable_path
            if exe and Path(exe).is_file():
                chromium_ok = True
                typer.echo(f"[OK]   Playwright Chromium: {exe}")
            else:
                typer.echo(f"[WARN] Playwright Chromium executable not found ({exe})")
    except Exception as exc:
        typer.echo(f"[WARN] Playwright Chromium check error: {exc}")

    # 3. agy CLI availability & version/auth check (never invokes image-generator)
    resolved_agy = shutil.which(app_cfg.agy_bin)
    if not resolved_agy and Path(app_cfg.agy_bin).is_file():
        resolved_agy = str(Path(app_cfg.agy_bin).resolve())

    if resolved_agy:
        typer.echo(f"[OK]   agy CLI binary: {resolved_agy}")
        try:
            proc = subprocess.run(
                [resolved_agy, "--version"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            ver = (proc.stdout or proc.stderr or "").strip().splitlines()
            typer.echo(f"[INFO] agy --version: {ver[0] if ver else f'exit={proc.returncode}'}")
        except Exception as exc:
            typer.echo(f"[WARN] agy --version check failed: {exc}")
    else:
        typer.echo(f"[WARN] agy CLI binary '{app_cfg.agy_bin}' not found in PATH")

    # 4. frontend/dist
    project_root = Path(__file__).resolve().parent.parent
    dist_index = project_root / "frontend" / "dist" / "index.html"
    if dist_index.is_file():
        typer.echo(f"[OK]   Frontend build: {dist_index}")
    else:
        typer.echo(f"[WARN] Frontend build missing: {dist_index} (run `npm run build` in frontend/)")

    logger.info(
        "Doctor completed: missing_pkgs=%d, chromium_ok=%s, agy_found=%s, dist_ok=%s",
        len(missing_pkgs),
        chromium_ok,
        bool(resolved_agy),
        dist_index.is_file(),
    )


@app.command("status")
def cmd_status(
    config: Optional[Path] = typer.Option(None, "--config", help="Path to config.yaml."),
) -> None:
    """Display table of all comics in the local library with page status statistics."""
    app_cfg = _init_runtime(config)
    logger = get_logger("cli")
    lib_dir = app_cfg.library_path

    if not lib_dir.is_dir():
        typer.echo(f"Library directory is empty or does not exist: {lib_dir}")
        logger.info("Status checked: empty library at %s", lib_dir)
        return

    comic_dirs = sorted(
        d for d in lib_dir.iterdir() if d.is_dir() and (d / "manifest.json").is_file()
    )
    if not comic_dirs:
        typer.echo(f"No comics found in {lib_dir}")
        logger.info("Status checked: 0 comics in %s", lib_dir)
        return

    header = (
        f"{'SLUG':<32} {'TITLE':<20} {'CH':>4} {'TOTAL':>6} "
        f"{'DONE':>6} {'PEND':>6} {'QUOTA':>6} {'SAFE':>6} {'FAIL':>6}"
    )
    typer.echo(header)
    typer.echo("-" * len(header))

    for cdir in comic_dirs:
        manifest = load_manifest(cdir)
        if manifest is None:
            continue
        counts = {"done": 0, "pending": 0, "paused_quota": 0, "blocked_safety": 0, "failed": 0}
        total_pages = 0
        for ch in manifest.chapters:
            for pg in ch.pages:
                total_pages += 1
                counts[pg.status] = counts.get(pg.status, 0) + 1
        title_short = manifest.title[:18] + ".." if len(manifest.title) > 20 else manifest.title
        slug_short = manifest.slug[:30] + ".." if len(manifest.slug) > 32 else manifest.slug
        typer.echo(
            f"{slug_short:<32} {title_short:<20} {len(manifest.chapters):>4} {total_pages:>6} "
            f"{counts['done']:>6} {counts['pending']:>6} {counts['paused_quota']:>6} "
            f"{counts['blocked_safety']:>6} {counts['failed']:>6}"
        )

    logger.info("Status checked: %d comic(s) in %s", len(comic_dirs), lib_dir)


@app.command("crawl")
def cmd_crawl(
    site: Path = typer.Option(..., "--site", help="Path to site YAML config."),
    comic_url: Optional[str] = typer.Option(None, "--comic-url", help="Crawl a single comic URL."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview selectors without downloading."),
    max_chapters: Optional[int] = typer.Option(
        None, "--max-chapters", help="Limit number of chapters to download (default: all)."
    ),
    config: Optional[Path] = typer.Option(None, "--config", help="Path to config.yaml."),
) -> None:
    """Crawl a manga site or single comic URL into library/."""
    app_cfg = _init_runtime(config)
    site_cfg = load_site_config(site)
    results = asyncio.run(
        crawl_site(
            site_config=site_cfg,
            app_config=app_cfg,
            comic_url=comic_url,
            dry_run=dry_run,
            max_chapters=max_chapters,
        )
    )
    if dry_run:
        for rep in results:
            typer.echo(f"Title: {rep.title}")
            typer.echo(f"Chapters: {rep.chapter_count}")
            typer.echo(f"First chapter: {rep.first_chapter_title or 'N/A'}")
            typer.echo("Sample image URLs (up to 5):")
            for url in rep.sample_image_urls:
                typer.echo(f"  - {url}")
    else:
        typer.echo(f"Crawled {len(results)} comic(s) into {app_cfg.library_path}")


@app.command("render")
def cmd_render(
    comic: str = typer.Option(..., "--comic", help="Comic slug or 'all'."),
    chapter: Optional[str] = typer.Option(None, "--chapter", help="Filter by chapter_code (e.g. ch_0001)."),
    page: Optional[int] = typer.Option(None, "--page", help="Filter by 1-based page_index."),
    limit: Optional[int] = typer.Option(None, "--limit", help="Max number of agy image calls."),
    force: bool = typer.Option(False, "--force", help="Force re-render even if already done."),
    config: Optional[Path] = typer.Option(None, "--config", help="Path to config.yaml."),
) -> None:
    """Colorize and translate comic pages serially via `agy` image-generator."""
    app_cfg = _init_runtime(config)
    targets = _resolve_target_comic_dirs(app_cfg, comic)
    remaining_limit = limit

    for cdir in targets:
        summary = render_comic(
            comic_dir=cdir,
            app_config=app_cfg,
            chapter_code=chapter,
            page_index=page,
            limit=remaining_limit,
            force=force,
        )
        _print_render_summary(summary)
        if remaining_limit is not None:
            remaining_limit = max(0, remaining_limit - summary.calls_made)
            if remaining_limit == 0:
                break
        if summary.paused_quota or summary.interrupted:
            break


@app.command("resume")
def cmd_resume(
    comic: str = typer.Option(..., "--comic", help="Comic slug or 'all'."),
    chapter: Optional[str] = typer.Option(None, "--chapter", help="Filter by chapter_code."),
    limit: Optional[int] = typer.Option(None, "--limit", help="Max number of agy image calls."),
    retry_failed: bool = typer.Option(False, "--retry-failed", help="Retry pages marked 'failed'."),
    retry_blocked: bool = typer.Option(
        False, "--retry-blocked", help="Retry pages marked 'blocked_safety'."
    ),
    config: Optional[Path] = typer.Option(None, "--config", help="Path to config.yaml."),
) -> None:
    """Resume rendering from checkpoints, skipping completed pages and slices."""
    app_cfg = _init_runtime(config)
    targets = _resolve_target_comic_dirs(app_cfg, comic)
    remaining_limit = limit

    for cdir in targets:
        summary = render_comic(
            comic_dir=cdir,
            app_config=app_cfg,
            chapter_code=chapter,
            limit=remaining_limit,
            retry_failed=retry_failed,
            retry_blocked=retry_blocked,
            force=False,
        )
        _print_render_summary(summary)
        if remaining_limit is not None:
            remaining_limit = max(0, remaining_limit - summary.calls_made)
            if remaining_limit == 0:
                break
        if summary.paused_quota or summary.interrupted:
            break


@app.command("serve")
def cmd_serve(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host."),
    port: int = typer.Option(8000, "--port", help="Bind port."),
    config: Optional[Path] = typer.Option(None, "--config", help="Path to config.yaml."),
) -> None:
    """Start the local FastAPI bookshelf & vertical reader Web UI."""
    import uvicorn
    from backend.server.app import create_app

    app_cfg = _init_runtime(config)
    web_app = create_app(app_cfg)
    typer.echo(f"Serving Comic AI Pipeline UI at http://{host}:{port}")
    uvicorn.run(web_app, host=host, port=port)


@app.command("run-all")
def cmd_run_all(
    site: Path = typer.Option(..., "--site", help="Path to site YAML config."),
    comic_url: Optional[str] = typer.Option(None, "--comic-url", help="Single comic URL."),
    limit: Optional[int] = typer.Option(None, "--limit", help="Max agy image calls before serving."),
    port: int = typer.Option(8000, "--port", help="Web UI port."),
    host: str = typer.Option("127.0.0.1", "--host", help="Web UI host."),
    config: Optional[Path] = typer.Option(None, "--config", help="Path to config.yaml."),
) -> None:
    """Run crawl -> render -> serve in one command (still serves on quota pause or --limit)."""
    import uvicorn
    from backend.server.app import create_app

    app_cfg = _init_runtime(config)
    site_cfg = load_site_config(site)

    manifests = asyncio.run(
        crawl_site(
            site_config=site_cfg,
            app_config=app_cfg,
            comic_url=comic_url,
            dry_run=False,
        )
    )

    remaining_limit = limit
    for manifest in manifests:
        cdir = app_cfg.library_path / manifest.slug
        summary = render_comic(
            comic_dir=cdir,
            app_config=app_cfg,
            limit=remaining_limit,
        )
        _print_render_summary(summary)
        if remaining_limit is not None:
            remaining_limit = max(0, remaining_limit - summary.calls_made)
            if remaining_limit == 0:
                typer.echo("Checkpoint reached (--limit). Launching Web UI...")
                break
        if summary.paused_quota:
            typer.echo("Checkpoint reached (quota exhausted). Launching Web UI...")
            break
        if summary.interrupted:
            typer.echo("Render interrupted. Launching Web UI...")
            break

    web_app = create_app(app_cfg)
    typer.echo(f"Serving Comic AI Pipeline UI at http://{host}:{port}")
    uvicorn.run(web_app, host=host, port=port)


if __name__ == "__main__":
    app()
