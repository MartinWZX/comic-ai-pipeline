"""FastAPI application serving comic metadata APIs, safe media files, and React SPA."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal, Optional
from urllib.parse import quote

import os
import re
import yaml
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from backend.core.config import AppConfig, load_config
from backend.core.manifest_manager import load_manifest
from backend.core.schemas import ComicManifest, PageItem
from backend.crawler.generic_adapter import SiteConfig, load_site_config
from backend.server.job_manager import JobManager

_SAFE_SITE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}\.ya?ml$")


class SiteSaveRequest(BaseModel):
    filename: str = Field(..., description="YAML filename under sites/, e.g. mysite.yaml")
    config: SiteConfig


class CrawlJobRequest(BaseModel):
    site_filename: str
    comic_url: Optional[str] = None
    max_chapters: Optional[int] = Field(default=None, ge=1)
    dry_run: bool = False


class RenderJobRequest(BaseModel):
    comic: str
    chapter: Optional[str] = None
    page: Optional[int] = Field(default=None, ge=1)
    limit: Optional[int] = Field(default=None, ge=1)
    mode: Literal["render", "resume"] = "resume"
    force: bool = False
    retry_failed: bool = False
    retry_blocked: bool = False


class GlobalConfigUpdateRequest(BaseModel):
    agy_bin: str = "agy"
    agy_mode: Literal["accept-edits", "auto", "plan"] = "auto"
    dangerously_skip_permissions: bool = False
    agy_timeout_sec: int = Field(default=300, ge=10)
    page_interval_sec: float = Field(default=10.0, ge=0.0)
    request_delay_sec: float = Field(default=1.5, ge=0.0)
    download_concurrency: int = Field(default=4, ge=1, le=32)
    max_aspect_ratio_before_slice: float = Field(default=2.2, gt=1.0)
    target_slice_aspect_ratio: float = Field(default=1.5, gt=0.5)
    min_tail_slice_ratio: float = Field(default=0.35, gt=0.0, lt=1.0)
    min_valid_image_dim: int = Field(default=200, ge=16)


def _media_url(slug: str, rel_path: str, version: Optional[int] = None) -> str:
    encoded_slug = quote(slug, safe="")
    encoded_rel = "/".join(quote(part, safe="") for part in rel_path.split("/") if part)
    base = f"/media/{encoded_slug}/{encoded_rel}"
    return f"{base}?v={version}" if version is not None else base


def _build_page_payload(comic_dir: Path, slug: str, page: PageItem) -> dict[str, Any]:
    raw_url = _media_url(slug, page.raw_path)
    proc_file = comic_dir / page.processed_path
    is_processed = page.status == "done" and proc_file.is_file() and proc_file.stat().st_size > 0
    if is_processed:
        mtime = int(proc_file.stat().st_mtime)
        processed_url: Optional[str] = _media_url(slug, page.processed_path, version=mtime)
        display_url = processed_url
    else:
        processed_url = None
        display_url = raw_url

    return {
        "page_index": page.page_index,
        "filename": page.filename,
        "width": page.width,
        "height": page.height,
        "display_url": display_url,
        "processed_url": processed_url,
        "raw_url": raw_url,
        "status": page.status,
        "is_processed": is_processed,
        "error_msg": page.error_msg,
    }


def _resolve_cover_url(comic_dir: Path, manifest: ComicManifest) -> Optional[str]:
    if manifest.cover_path:
        cover_file = comic_dir / manifest.cover_path
        if cover_file.is_file() and cover_file.stat().st_size > 0:
            mtime = int(cover_file.stat().st_mtime)
            return _media_url(manifest.slug, manifest.cover_path, version=mtime)

    # Fallback: first page of the first chapter (by chapter_index, page_index)
    sorted_chapters = sorted(manifest.chapters, key=lambda c: c.chapter_index)
    for ch in sorted_chapters:
        if ch.pages:
            first_page = min(ch.pages, key=lambda p: p.page_index)
            payload = _build_page_payload(comic_dir, manifest.slug, first_page)
            return payload["display_url"]
    return None


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def create_app(
    app_config: Optional[AppConfig] = None,
    frontend_dist: Optional[Path] = None,
    sites_dir: Optional[Path] = None,
) -> FastAPI:
    """Create FastAPI instance with API & media routes registered before SPA fallback."""
    cfg = app_config or load_config()
    project_root = Path(__file__).resolve().parent.parent.parent
    dist_dir = (
        frontend_dist.resolve()
        if frontend_dist is not None
        else (project_root / "frontend" / "dist").resolve()
    )
    resolved_sites_dir = (
        sites_dir.resolve()
        if sites_dir is not None
        else (cfg.base_dir / "sites").resolve()
        if (cfg.base_dir / "sites").is_dir()
        else (project_root / "sites").resolve()
    )
    config_file_path = cfg.config_file or (cfg.base_dir / "config.yaml")
    job_manager = JobManager(project_root=project_root, config_file=cfg.config_file)

    app = FastAPI(title="Comic AI Pipeline", version="1.0.0")
    app.state.app_config = cfg
    app.state.frontend_dist = dist_dir
    app.state.sites_dir = resolved_sites_dir
    app.state.job_manager = job_manager

    def _lib_dir() -> Path:
        return cfg.library_path.resolve()

    @app.get("/api/comics")
    def list_comics(q: Optional[str] = Query(default=None, description="Fuzzy search query")) -> list[dict[str, Any]]:
        lib_dir = _lib_dir()
        if not lib_dir.is_dir():
            return []

        query = (q or "").strip().lower()
        items: list[dict[str, Any]] = []
        for entry in sorted(lib_dir.iterdir()):
            if not entry.is_dir():
                continue
            manifest = load_manifest(entry)
            if manifest is None:
                continue
            if query and query not in manifest.title.lower() and query not in manifest.slug.lower():
                continue

            total_pages = 0
            processed_pages = 0
            paused_pages = 0
            blocked_pages = 0
            failed_pages = 0
            for ch in manifest.chapters:
                for pg in ch.pages:
                    total_pages += 1
                    if pg.status == "done":
                        processed_pages += 1
                    elif pg.status == "paused_quota":
                        paused_pages += 1
                    elif pg.status == "blocked_safety":
                        blocked_pages += 1
                    elif pg.status == "failed":
                        failed_pages += 1

            sorted_chapters = sorted(manifest.chapters, key=lambda c: c.chapter_index)
            items.append(
                {
                    "slug": manifest.slug,
                    "title": manifest.title,
                    "cover_url": _resolve_cover_url(entry, manifest),
                    "total_chapters": len(manifest.chapters),
                    "total_pages": total_pages,
                    "processed_pages": processed_pages,
                    "paused_pages": paused_pages,
                    "blocked_pages": blocked_pages,
                    "failed_pages": failed_pages,
                    "first_chapter_code": sorted_chapters[0].chapter_code if sorted_chapters else None,
                    "updated_at": manifest.updated_at,
                }
            )

        items.sort(key=lambda x: x["updated_at"], reverse=True)
        return items

    @app.get("/api/comics/{slug}")
    def get_comic(slug: str) -> dict[str, Any]:
        lib_dir = _lib_dir()
        comic_dir = (lib_dir / slug).resolve()
        if not _is_within(comic_dir, lib_dir) or not comic_dir.is_dir():
            raise HTTPException(status_code=404, detail="Comic not found")

        manifest = load_manifest(comic_dir)
        if manifest is None:
            raise HTTPException(status_code=404, detail="Comic manifest not found")

        chapters_payload: list[dict[str, Any]] = []
        for ch in sorted(manifest.chapters, key=lambda c: c.chapter_index):
            chapters_payload.append(
                {
                    "chapter_index": ch.chapter_index,
                    "chapter_code": ch.chapter_code,
                    "title": ch.title,
                    "source_url": ch.source_url,
                    "status": ch.status,
                    "total_pages": len(ch.pages),
                    "processed_pages": sum(1 for p in ch.pages if p.status == "done"),
                    "paused_pages": sum(1 for p in ch.pages if p.status == "paused_quota"),
                    "blocked_pages": sum(1 for p in ch.pages if p.status == "blocked_safety"),
                }
            )

        return {
            "comic_id": manifest.comic_id,
            "slug": manifest.slug,
            "title": manifest.title,
            "cover_url": _resolve_cover_url(comic_dir, manifest),
            "source_url": manifest.source_url,
            "updated_at": manifest.updated_at,
            "chapters": chapters_payload,
        }

    @app.get("/api/comics/{slug}/chapters/{chapter_code}")
    def get_chapter(slug: str, chapter_code: str) -> dict[str, Any]:
        lib_dir = _lib_dir()
        comic_dir = (lib_dir / slug).resolve()
        if not _is_within(comic_dir, lib_dir) or not comic_dir.is_dir():
            raise HTTPException(status_code=404, detail="Comic not found")

        manifest = load_manifest(comic_dir)
        if manifest is None:
            raise HTTPException(status_code=404, detail="Comic manifest not found")

        sorted_chapters = sorted(manifest.chapters, key=lambda c: c.chapter_index)
        target_idx: Optional[int] = None
        for idx, ch in enumerate(sorted_chapters):
            if ch.chapter_code == chapter_code:
                target_idx = idx
                break

        if target_idx is None:
            raise HTTPException(status_code=404, detail="Chapter not found")

        target_ch = sorted_chapters[target_idx]
        prev_code = sorted_chapters[target_idx - 1].chapter_code if target_idx > 0 else None
        next_code = (
            sorted_chapters[target_idx + 1].chapter_code
            if target_idx + 1 < len(sorted_chapters)
            else None
        )

        sorted_pages = sorted(target_ch.pages, key=lambda p: p.page_index)
        pages_payload = [_build_page_payload(comic_dir, manifest.slug, pg) for pg in sorted_pages]

        return {
            "slug": manifest.slug,
            "comic_title": manifest.title,
            "chapter_index": target_ch.chapter_index,
            "chapter_code": target_ch.chapter_code,
            "title": target_ch.title,
            "status": target_ch.status,
            "prev_chapter_code": prev_code,
            "next_chapter_code": next_code,
            "pages": pages_payload,
        }

    # ------------------------------------------------------------------
    # Site Configurations Management (/api/sites)
    # ------------------------------------------------------------------

    def _safe_site_path(filename: str) -> Path:
        if not _SAFE_SITE_FILENAME_RE.match(filename):
            raise HTTPException(
                status_code=400,
                detail="Invalid site filename (use letters, digits, '_', '-', '.' ending with .yaml)",
            )
        resolved_sites_dir.mkdir(parents=True, exist_ok=True)
        target = (resolved_sites_dir / filename).resolve()
        if not _is_within(target, resolved_sites_dir):
            raise HTTPException(status_code=403, detail="Access denied")
        return target

    @app.get("/api/sites")
    def list_sites() -> list[dict[str, Any]]:
        if not resolved_sites_dir.is_dir():
            return []
        items: list[dict[str, Any]] = []
        for path in sorted(resolved_sites_dir.glob("*.y*ml")):
            if not path.is_file():
                continue
            try:
                site_cfg = load_site_config(path)
                items.append(
                    {
                        "filename": path.name,
                        "config": site_cfg.model_dump(),
                    }
                )
            except Exception as exc:
                items.append(
                    {
                        "filename": path.name,
                        "error": str(exc),
                        "config": None,
                    }
                )
        return items

    @app.post("/api/sites")
    def save_site(payload: SiteSaveRequest) -> dict[str, Any]:
        filename = payload.filename.strip()
        if not filename.endswith((".yaml", ".yml")):
            filename = f"{filename}.yaml"
        target = _safe_site_path(filename)
        yaml_text = yaml.safe_dump(
            payload.config.model_dump(),
            allow_unicode=True,
            sort_keys=False,
        )
        tmp_path = target.with_name(f"{target.name}.tmp.{os.getpid()}")
        try:
            tmp_path.write_text(yaml_text, encoding="utf-8")
            os.replace(tmp_path, target)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
        return {"filename": target.name, "config": payload.config.model_dump()}

    @app.delete("/api/sites/{filename}")
    def delete_site(filename: str) -> dict[str, Any]:
        target = _safe_site_path(filename)
        if not target.is_file():
            raise HTTPException(status_code=404, detail="Site config not found")
        target.unlink()
        return {"deleted": filename}

    # ------------------------------------------------------------------
    # Global Pipeline Config Management (/api/config)
    # ------------------------------------------------------------------

    @app.get("/api/config")
    def get_global_config() -> dict[str, Any]:
        return cfg.model_dump()

    @app.put("/api/config")
    def update_global_config(payload: GlobalConfigUpdateRequest) -> dict[str, Any]:
        updated_data = {**cfg.model_dump(), **payload.model_dump()}
        validated = AppConfig(
            **updated_data,
            base_dir=cfg.base_dir,
            config_file=config_file_path,
        )
        for field_name in payload.model_dump().keys():
            setattr(cfg, field_name, getattr(validated, field_name))

        config_file_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = config_file_path.with_name(f"{config_file_path.name}.tmp.{os.getpid()}")
        try:
            yaml_text = yaml.safe_dump(cfg.model_dump(), allow_unicode=True, sort_keys=False)
            tmp_path.write_text(yaml_text, encoding="utf-8")
            os.replace(tmp_path, config_file_path)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
        return cfg.model_dump()

    # ------------------------------------------------------------------
    # Background Crawl / Render Job Orchestration (/api/jobs)
    # ------------------------------------------------------------------

    @app.get("/api/jobs")
    def list_jobs() -> list[dict[str, Any]]:
        return job_manager.list_jobs()

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str) -> dict[str, Any]:
        job = job_manager.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        return job

    @app.post("/api/jobs/{job_id}/stop")
    def stop_job(job_id: str) -> dict[str, Any]:
        job = job_manager.stop_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        return job

    @app.post("/api/jobs/crawl")
    def start_crawl_job(payload: CrawlJobRequest) -> dict[str, Any]:
        site_path = _safe_site_path(payload.site_filename)
        if not site_path.is_file():
            raise HTTPException(status_code=404, detail=f"Site config not found: {payload.site_filename}")

        args = ["crawl", "--site", str(site_path)]
        if payload.comic_url and payload.comic_url.strip():
            args.extend(["--comic-url", payload.comic_url.strip()])
        if payload.max_chapters is not None:
            args.extend(["--max-chapters", str(payload.max_chapters)])
        if payload.dry_run:
            args.append("--dry-run")

        mode_label = "试跑调试" if payload.dry_run else "采集"
        target_label = payload.comic_url.strip() if payload.comic_url else payload.site_filename
        job = job_manager.start_job(
            job_type="crawl",
            label=f"[{mode_label}] {target_label}",
            cli_args=args,
        )
        return job.to_dict(include_logs=True)

    @app.post("/api/jobs/render")
    def start_render_job(payload: RenderJobRequest) -> dict[str, Any]:
        if payload.mode == "resume":
            args = ["resume", "--comic", payload.comic]
            if payload.retry_failed:
                args.append("--retry-failed")
            if payload.retry_blocked:
                args.append("--retry-blocked")
        else:
            args = ["render", "--comic", payload.comic]
            if payload.page is not None:
                args.extend(["--page", str(payload.page)])
            if payload.force:
                args.append("--force")

        if payload.chapter and payload.chapter.strip():
            args.extend(["--chapter", payload.chapter.strip()])
        if payload.limit is not None:
            args.extend(["--limit", str(payload.limit)])

        ch_part = f" / {payload.chapter}" if payload.chapter else ""
        job = job_manager.start_job(
            job_type=payload.mode,
            label=f"[{'续跑' if payload.mode == 'resume' else '彩译'}] {payload.comic}{ch_part}",
            cli_args=args,
        )
        return job.to_dict(include_logs=True)

    @app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
    def api_not_found(rest: str) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": f"API route not found: /api/{rest}"})

    @app.get("/media/{slug}/{file_path:path}")
    def serve_media(slug: str, file_path: str, request: Request) -> FileResponse:
        lib_dir = _lib_dir()
        comic_dir = (lib_dir / slug).resolve()
        if not _is_within(comic_dir, lib_dir):
            raise HTTPException(status_code=403, detail="Access denied")

        target = (comic_dir / file_path).resolve()
        if not _is_within(target, comic_dir):
            raise HTTPException(status_code=403, detail="Path traversal detected")

        if not target.is_file():
            raise HTTPException(status_code=404, detail="Media file not found")

        has_version = "v" in request.query_params
        cache_header = "public, max-age=31536000, immutable" if has_version else "public, max-age=3600"
        return FileResponse(path=target, headers={"Cache-Control": cache_header})

    @app.get("/media/{rest:path}")
    def media_not_found(rest: str) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": f"Media not found: /media/{rest}"})

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa(full_path: str) -> Any:
        # Strict guard: never serve index.html for /api or /media prefixes
        if (
            full_path == "api"
            or full_path.startswith("api/")
            or full_path == "media"
            or full_path.startswith("media/")
        ):
            return JSONResponse(status_code=404, content={"detail": "Not Found"})

        if dist_dir.is_dir():
            if full_path:
                candidate = (dist_dir / full_path).resolve()
                if _is_within(candidate, dist_dir) and candidate.is_file():
                    return FileResponse(path=candidate)
            index_file = dist_dir / "index.html"
            if index_file.is_file():
                return FileResponse(path=index_file)

        return JSONResponse(
            status_code=404,
            content={"detail": "Frontend build not found. Run `npm run build` in frontend/."},
        )

    return app


app = create_app()
