export interface ComicSummary {
  slug: string;
  title: string;
  cover_url: string | null;
  total_chapters: number;
  total_pages: number;
  processed_pages: number;
  paused_pages: number;
  blocked_pages: number;
  failed_pages: number;
  first_chapter_code: string | null;
  updated_at: string;
}

export interface ChapterSummary {
  chapter_index: number;
  chapter_code: string;
  title: string;
  source_url: string;
  status: 'pending' | 'crawled' | 'processed' | 'paused_quota' | 'partial_failed';
  total_pages: number;
  processed_pages: number;
  paused_pages: number;
  blocked_pages: number;
}

export interface ComicDetail {
  comic_id: string;
  slug: string;
  title: string;
  cover_url: string | null;
  source_url: string;
  updated_at: string;
  chapters: ChapterSummary[];
}

export interface PageData {
  page_index: number;
  filename: string;
  width: number | null;
  height: number | null;
  display_url: string;
  processed_url: string | null;
  raw_url: string;
  status: 'pending' | 'done' | 'failed' | 'paused_quota' | 'blocked_safety';
  is_processed: boolean;
  error_msg: string | null;
}

export interface ChapterDetail {
  slug: string;
  comic_title: string;
  chapter_index: number;
  chapter_code: string;
  title: string;
  status: string;
  prev_chapter_code: string | null;
  next_chapter_code: string | null;
  pages: PageData[];
}

export interface ReadingProgress {
  chapterCode: string;
  pageIndex: number;
  updatedAt: number;
}

const PROGRESS_KEY_PREFIX = 'comic_reader_progress_v1:';

export function getReadingProgress(slug: string): ReadingProgress | null {
  try {
    const raw = localStorage.getItem(`${PROGRESS_KEY_PREFIX}${slug}`);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as ReadingProgress;
    if (parsed && typeof parsed.chapterCode === 'string' && typeof parsed.pageIndex === 'number') {
      return parsed;
    }
    return null;
  } catch {
    return null;
  }
}

export function saveReadingProgress(slug: string, chapterCode: string, pageIndex: number): void {
  try {
    const payload: ReadingProgress = {
      chapterCode,
      pageIndex,
      updatedAt: Date.now(),
    };
    localStorage.setItem(`${PROGRESS_KEY_PREFIX}${slug}`, JSON.stringify(payload));
  } catch {
    // Ignore storage quota errors
  }
}

export async function fetchComics(query = ''): Promise<ComicSummary[]> {
  const qs = query.trim() ? `?q=${encodeURIComponent(query.trim())}` : '';
  const res = await fetch(`/api/comics${qs}`);
  if (!res.ok) {
    throw new Error(`加载书架失败 (${res.status})`);
  }
  return (await res.json()) as ComicSummary[];
}

export async function fetchComicDetail(slug: string): Promise<ComicDetail> {
  const res = await fetch(`/api/comics/${encodeURIComponent(slug)}`);
  if (!res.ok) {
    throw new Error(`加载漫画详情失败 (${res.status})`);
  }
  return (await res.json()) as ComicDetail;
}

export async function fetchChapterDetail(
  slug: string,
  chapterCode: string
): Promise<ChapterDetail> {
  const res = await fetch(
    `/api/comics/${encodeURIComponent(slug)}/chapters/${encodeURIComponent(chapterCode)}`
  );
  if (!res.ok) {
    throw new Error(`加载章节内容失败 (${res.status})`);
  }
  return (await res.json()) as ChapterDetail;
}

// ------------------------------------------------------------------
// Sites, Global Config, and Background Jobs API
// ------------------------------------------------------------------

export interface SiteConfigData {
  site_name: string;
  base_url: string;
  auth_mode: 'none' | 'interactive';
  login_url: string | null;
  login_required_selector: string | null;
  comic_list: {
    url: string;
    item_selector: string;
    title_selector: string;
    link_selector: string;
    cover_selector: string | null;
    max_comics: number;
  } | null;
  comic_detail: {
    title_selector: string;
    cover_selector: string | null;
    chapter_item_selector: string;
    chapter_title_selector: string;
    chapter_link_selector: string;
    reverse_chapters: boolean;
  };
  chapter_reader: {
    pagination_mode: 'vertical_scroll' | 'next_page';
    image_selector: string;
    image_attrs: string[];
    next_page_selector: string | null;
    exclude_url_patterns: string[];
    min_image_width: number;
    scroll_step_px: number;
    scroll_wait_ms: number;
    page_timeout_ms: number;
  };
}

export interface SiteEntry {
  filename: string;
  config: SiteConfigData | null;
  error?: string;
}

export interface GlobalConfigData {
  agy_bin: string;
  agy_mode: 'accept-edits' | 'auto' | 'plan';
  dangerously_skip_permissions: boolean;
  agy_timeout_sec: number;
  page_interval_sec: number;
  request_delay_sec: number;
  download_concurrency: number;
  max_aspect_ratio_before_slice: number;
  target_slice_aspect_ratio: number;
  min_tail_slice_ratio: number;
  min_valid_image_dim: number;
  library_dir: string;
  sessions_dir: string;
  logs_dir: string;
}

export interface JobData {
  id: string;
  job_type: string;
  label: string;
  status: 'running' | 'completed' | 'failed' | 'stopped';
  started_at: string;
  finished_at: string | null;
  exit_code: number | null;
  log_count: number;
  logs: string[];
}

async function parseError(res: Response, fallback: string): Promise<string> {
  try {
    const body = (await res.json()) as { detail?: unknown };
    if (typeof body.detail === 'string') return body.detail;
    if (body.detail) return JSON.stringify(body.detail);
  } catch {
    // ignore
  }
  return `${fallback} (${res.status})`;
}

export async function fetchSites(): Promise<SiteEntry[]> {
  const res = await fetch('/api/sites');
  if (!res.ok) throw new Error(await parseError(res, '加载站点配置失败'));
  return (await res.json()) as SiteEntry[];
}

export async function saveSiteConfig(
  filename: string,
  config: SiteConfigData
): Promise<SiteEntry> {
  const res = await fetch('/api/sites', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ filename, config }),
  });
  if (!res.ok) throw new Error(await parseError(res, '保存站点配置失败'));
  return (await res.json()) as SiteEntry;
}

export async function deleteSiteConfig(filename: string): Promise<void> {
  const res = await fetch(`/api/sites/${encodeURIComponent(filename)}`, {
    method: 'DELETE',
  });
  if (!res.ok) throw new Error(await parseError(res, '删除站点配置失败'));
}

export async function fetchGlobalConfig(): Promise<GlobalConfigData> {
  const res = await fetch('/api/config');
  if (!res.ok) throw new Error(await parseError(res, '加载全局配置失败'));
  return (await res.json()) as GlobalConfigData;
}

export async function updateGlobalConfig(
  payload: Omit<GlobalConfigData, 'library_dir' | 'sessions_dir' | 'logs_dir'>
): Promise<GlobalConfigData> {
  const res = await fetch('/api/config', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(await parseError(res, '保存全局配置失败'));
  return (await res.json()) as GlobalConfigData;
}

export async function fetchJobs(): Promise<JobData[]> {
  const res = await fetch('/api/jobs');
  if (!res.ok) throw new Error(await parseError(res, '加载任务列表失败'));
  return (await res.json()) as JobData[];
}

export async function startCrawlJob(params: {
  site_filename: string;
  comic_url?: string;
  max_chapters?: number;
  dry_run?: boolean;
}): Promise<JobData> {
  const res = await fetch('/api/jobs/crawl', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(params),
  });
  if (!res.ok) throw new Error(await parseError(res, '启动采集任务失败'));
  return (await res.json()) as JobData;
}

export async function startRenderJob(params: {
  comic: string;
  chapter?: string;
  page?: number;
  limit?: number;
  mode: 'render' | 'resume';
  force?: boolean;
  retry_failed?: boolean;
  retry_blocked?: boolean;
}): Promise<JobData> {
  const res = await fetch('/api/jobs/render', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(params),
  });
  if (!res.ok) throw new Error(await parseError(res, '启动彩译任务失败'));
  return (await res.json()) as JobData;
}

export async function stopJob(jobId: string): Promise<JobData> {
  const res = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/stop`, {
    method: 'POST',
  });
  if (!res.ok) throw new Error(await parseError(res, '停止任务失败'));
  return (await res.json()) as JobData;
}
