import React, { useCallback, useEffect, useState } from 'react';
import {
  ChapterSummary,
  ComicSummary,
  GlobalConfigData,
  JobData,
  SiteConfigData,
  SiteEntry,
  deleteSiteConfig,
  fetchComicDetail,
  fetchComics,
  fetchGlobalConfig,
  fetchJobs,
  fetchSites,
  saveSiteConfig,
  startCrawlJob,
  startRenderJob,
  stopJob,
  updateGlobalConfig,
} from '../api/client';

interface ManageProps {
  onBack: () => void;
}

type TabKey = 'tasks' | 'sites' | 'config';

const DEFAULT_NEW_SITE: SiteConfigData = {
  site_name: 'new_manga_site',
  base_url: 'https://example.com',
  auth_mode: 'none',
  login_url: null,
  login_required_selector: null,
  comic_list: {
    url: 'https://example.com/comics',
    item_selector: '.comic-card',
    title_selector: '.comic-title',
    link_selector: 'a',
    cover_selector: 'img',
    max_comics: 10,
  },
  comic_detail: {
    title_selector: 'h1',
    cover_selector: 'img',
    chapter_item_selector: 'ul.chapters li',
    chapter_title_selector: 'a',
    chapter_link_selector: 'a',
    reverse_chapters: false,
  },
  chapter_reader: {
    pagination_mode: 'vertical_scroll',
    image_selector: '.reader img',
    image_attrs: ['data-src', 'data-original', 'data-lazy-src', 'src'],
    next_page_selector: null,
    exclude_url_patterns: ['banner', 'advert', 'logo'],
    min_image_width: 250,
    scroll_step_px: 1000,
    scroll_wait_ms: 300,
    page_timeout_ms: 20000,
  },
};

export const Manage: React.FC<ManageProps> = ({ onBack }) => {
  const [tab, setTab] = useState<TabKey>('tasks');
  const [notice, setNotice] = useState<{ type: 'ok' | 'err'; text: string } | null>(null);

  // Shared lists
  const [sites, setSites] = useState<SiteEntry[]>([]);
  const [comics, setComics] = useState<ComicSummary[]>([]);
  const [jobs, setJobs] = useState<JobData[]>([]);
  const [selectedJobId, setSelectedJobId] = useState<string | null>(null);

  // Tab 1: Crawl form
  const [crawlSite, setCrawlSite] = useState('');
  const [crawlComicUrl, setCrawlComicUrl] = useState('');
  const [crawlMaxChapters, setCrawlMaxChapters] = useState('');

  // Tab 1: Render form
  const [renderComic, setRenderComic] = useState('all');
  const [renderChapters, setRenderChapters] = useState<ChapterSummary[]>([]);
  const [renderChapter, setRenderChapter] = useState('');
  const [renderPage, setRenderPage] = useState('');
  const [renderLimit, setRenderLimit] = useState('');
  const [renderMode, setRenderMode] = useState<'render' | 'resume'>('resume');
  const [renderForce, setRenderForce] = useState(false);
  const [renderRetryFailed, setRenderRetryFailed] = useState(false);
  const [renderRetryBlocked, setRenderRetryBlocked] = useState(false);

  // Tab 2: Site editor
  const [editFilename, setEditFilename] = useState('new_site.yaml');
  const [editSite, setEditSite] = useState<SiteConfigData>(DEFAULT_NEW_SITE);
  const [imageAttrsText, setImageAttrsText] = useState(
    DEFAULT_NEW_SITE.chapter_reader.image_attrs.join(', ')
  );
  const [excludePatternsText, setExcludePatternsText] = useState(
    DEFAULT_NEW_SITE.chapter_reader.exclude_url_patterns.join(', ')
  );

  // Tab 3: Global config editor
  const [globalCfg, setGlobalCfg] = useState<GlobalConfigData | null>(null);

  const showNotice = (type: 'ok' | 'err', text: string) => {
    setNotice({ type, text });
  };

  const loadAll = useCallback(async () => {
    try {
      const [siteList, comicList, jobList, cfg] = await Promise.all([
        fetchSites(),
        fetchComics(),
        fetchJobs(),
        fetchGlobalConfig(),
      ]);
      setSites(siteList);
      setComics(comicList);
      setJobs(jobList);
      setGlobalCfg(cfg);

      if (siteList.length > 0 && !crawlSite) {
        const firstValid = siteList.find((s) => s.config);
        if (firstValid) {
          setCrawlSite(firstValid.filename);
          if (firstValid.config?.base_url) {
            setCrawlComicUrl(firstValid.config.base_url);
          }
          setEditFilename(firstValid.filename);
          if (firstValid.config) {
            setEditSite(firstValid.config);
            setImageAttrsText(firstValid.config.chapter_reader.image_attrs.join(', '));
            setExcludePatternsText(firstValid.config.chapter_reader.exclude_url_patterns.join(', '));
          }
        }
      }
      if (comicList.length > 0 && renderComic === 'all') {
        setRenderComic(comicList[0].slug);
      }
      if (jobList.length > 0 && !selectedJobId) {
        setSelectedJobId(jobList[0].id);
      }
    } catch (err) {
      showNotice('err', err instanceof Error ? err.message : '加载管理数据失败');
    }
  }, [crawlSite, renderComic, selectedJobId]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  // Load chapters when renderComic changes
  useEffect(() => {
    if (!renderComic || renderComic === 'all') {
      setRenderChapters([]);
      setRenderChapter('');
      return;
    }
    fetchComicDetail(renderComic)
      .then((detail) => setRenderChapters(detail.chapters))
      .catch(() => setRenderChapters([]));
  }, [renderComic]);

  // Poll jobs every 2s while any job is running
  useEffect(() => {
    const hasRunning = jobs.some((j) => j.status === 'running');
    const intervalMs = hasRunning ? 2000 : 6000;
    const timer = window.setInterval(() => {
      fetchJobs()
        .then((latest) => setJobs(latest))
        .catch(() => {});
    }, intervalMs);
    return () => window.clearInterval(timer);
  }, [jobs]);

  const handleSelectSiteForEdit = (entry: SiteEntry) => {
    setEditFilename(entry.filename);
    if (entry.config) {
      setEditSite(entry.config);
      setImageAttrsText(entry.config.chapter_reader.image_attrs.join(', '));
      setExcludePatternsText(entry.config.chapter_reader.exclude_url_patterns.join(', '));
    }
  };

  const handleNewSite = () => {
    setEditFilename('custom_site.yaml');
    setEditSite(DEFAULT_NEW_SITE);
    setImageAttrsText(DEFAULT_NEW_SITE.chapter_reader.image_attrs.join(', '));
    setExcludePatternsText(DEFAULT_NEW_SITE.chapter_reader.exclude_url_patterns.join(', '));
  };

  const handleSaveSite = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      const attrs = imageAttrsText
        .split(',')
        .map((s) => s.trim())
        .filter(Boolean);
      const patterns = excludePatternsText
        .split(',')
        .map((s) => s.trim())
        .filter(Boolean);
      const payload: SiteConfigData = {
        ...editSite,
        chapter_reader: {
          ...editSite.chapter_reader,
          image_attrs: attrs.length > 0 ? attrs : ['data-src', 'src'],
          exclude_url_patterns: patterns,
        },
      };
      const saved = await saveSiteConfig(editFilename, payload);
      showNotice('ok', `已保存站点配置: sites/${saved.filename}`);
      const updated = await fetchSites();
      setSites(updated);
      setCrawlSite(saved.filename);
    } catch (err) {
      showNotice('err', err instanceof Error ? err.message : '保存站点配置失败');
    }
  };

  const handleDeleteSite = async (filename: string) => {
    if (!window.confirm(`确定删除站点配置 ${filename} 吗？`)) return;
    try {
      await deleteSiteConfig(filename);
      showNotice('ok', `已删除站点配置: ${filename}`);
      const updated = await fetchSites();
      setSites(updated);
    } catch (err) {
      showNotice('err', err instanceof Error ? err.message : '删除站点配置失败');
    }
  };

  const handleStartCrawl = async (dryRun: boolean) => {
    if (!crawlSite) {
      showNotice('err', '请先选择一个站点配置文件');
      return;
    }
    try {
      const maxCh = crawlMaxChapters.trim() ? parseInt(crawlMaxChapters.trim(), 10) : undefined;
      const job = await startCrawlJob({
        site_filename: crawlSite,
        comic_url: crawlComicUrl.trim() || undefined,
        max_chapters: Number.isNaN(maxCh) ? undefined : maxCh,
        dry_run: dryRun,
      });
      setSelectedJobId(job.id);
      setJobs((prev) => [job, ...prev]);
      showNotice('ok', `已启动${dryRun ? '试跑调试' : '采集'}任务 (${job.id})`);
    } catch (err) {
      showNotice('err', err instanceof Error ? err.message : '启动采集任务失败');
    }
  };

  const handleStartRender = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      const pg = renderPage.trim() ? parseInt(renderPage.trim(), 10) : undefined;
      const lim = renderLimit.trim() ? parseInt(renderLimit.trim(), 10) : undefined;
      const job = await startRenderJob({
        comic: renderComic,
        chapter: renderChapter || undefined,
        page: renderMode === 'render' && pg && !Number.isNaN(pg) ? pg : undefined,
        limit: lim && !Number.isNaN(lim) ? lim : undefined,
        mode: renderMode,
        force: renderMode === 'render' ? renderForce : false,
        retry_failed: renderMode === 'resume' ? renderRetryFailed : false,
        retry_blocked: renderMode === 'resume' ? renderRetryBlocked : false,
      });
      setSelectedJobId(job.id);
      setJobs((prev) => [job, ...prev]);
      showNotice('ok', `已启动${renderMode === 'resume' ? '断点续跑' : '彩译'}任务 (${job.id})`);
    } catch (err) {
      showNotice('err', err instanceof Error ? err.message : '启动彩译任务失败');
    }
  };

  const handleStopJob = async (jobId: string) => {
    try {
      const updated = await stopJob(jobId);
      setJobs((prev) => prev.map((j) => (j.id === jobId ? updated : j)));
      showNotice('ok', `已停止任务 ${jobId}`);
    } catch (err) {
      showNotice('err', err instanceof Error ? err.message : '停止任务失败');
    }
  };

  const handleSaveGlobalConfig = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!globalCfg) return;
    try {
      const saved = await updateGlobalConfig({
        agy_bin: globalCfg.agy_bin,
        agy_mode: globalCfg.agy_mode,
        dangerously_skip_permissions: globalCfg.dangerously_skip_permissions,
        agy_timeout_sec: Number(globalCfg.agy_timeout_sec),
        page_interval_sec: Number(globalCfg.page_interval_sec),
        request_delay_sec: Number(globalCfg.request_delay_sec),
        download_concurrency: Number(globalCfg.download_concurrency),
        max_aspect_ratio_before_slice: Number(globalCfg.max_aspect_ratio_before_slice),
        target_slice_aspect_ratio: Number(globalCfg.target_slice_aspect_ratio),
        min_tail_slice_ratio: Number(globalCfg.min_tail_slice_ratio),
        min_valid_image_dim: Number(globalCfg.min_valid_image_dim),
      });
      setGlobalCfg(saved);
      showNotice('ok', '全局配置已保存至 config.yaml 并即时生效');
    } catch (err) {
      showNotice('err', err instanceof Error ? err.message : '保存全局配置失败');
    }
  };

  const activeJob = jobs.find((j) => j.id === selectedJobId) || jobs[0] || null;

  const statusBadge = (status: JobData['status']) => {
    switch (status) {
      case 'running':
        return 'bg-sky-600/20 text-sky-300 border-sky-500/40';
      case 'completed':
        return 'bg-emerald-600/20 text-emerald-300 border-emerald-500/40';
      case 'stopped':
        return 'bg-amber-600/20 text-amber-300 border-amber-500/40';
      default:
        return 'bg-rose-600/20 text-rose-300 border-rose-500/40';
    }
  };

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <header className="sticky top-0 z-20 border-b border-slate-800 bg-slate-950/90 backdrop-blur-md">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-4 px-4 py-4 sm:px-6">
          <div className="flex items-center gap-3">
            <button
              type="button"
              onClick={onBack}
              className="rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-sm font-medium text-slate-100 hover:bg-slate-700"
            >
              ← 返回书架
            </button>
            <div>
              <h1 className="text-lg font-bold text-white">采集与彩译管理中心</h1>
              <p className="text-xs text-slate-400">
                站点规则配置 · 采集/彩译任务调度 · 全局运行参数
              </p>
            </div>
          </div>

          <div className="flex gap-1 rounded-xl border border-slate-800 bg-slate-900 p-1 text-xs font-medium">
            {(
              [
                ['tasks', '采集与彩译任务'],
                ['sites', '站点规则配置'],
                ['config', '全局运行参数'],
              ] as const
            ).map(([k, label]) => (
              <button
                key={k}
                type="button"
                onClick={() => setTab(k)}
                className={`rounded-lg px-3.5 py-1.5 transition ${
                  tab === k ? 'bg-sky-600 text-white' : 'text-slate-300 hover:bg-slate-800'
                }`}
              >
                {label}
              </button>
            ))}
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-7xl space-y-6 px-4 py-6 sm:px-6">
        {notice && (
          <div
            className={`flex items-center justify-between rounded-xl border px-4 py-3 text-sm ${
              notice.type === 'ok'
                ? 'border-emerald-500/40 bg-emerald-950/40 text-emerald-200'
                : 'border-rose-500/40 bg-rose-950/40 text-rose-200'
            }`}
          >
            <span>{notice.text}</span>
            <button
              type="button"
              onClick={() => setNotice(null)}
              className="text-xs opacity-70 hover:opacity-100"
            >
              关闭
            </button>
          </div>
        )}

        {/* TAB 1: CRAWL & RENDER TASKS */}
        {tab === 'tasks' && (
          <div className="space-y-6">
            <div className="grid gap-6 lg:grid-cols-2">
              {/* Crawl Card */}
              <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5">
                <h2 className="text-base font-semibold text-white">1. 漫画采集任务</h2>
                <p className="mt-1 text-xs text-slate-400">
                  选择站点规则与目标漫画网址，支持先试跑校验选择器或直接下载原图入库。
                </p>

                <div className="mt-4 space-y-3 text-sm">
                  <div>
                    <label className="mb-1 block text-xs text-slate-300">站点配置 (sites/*.yaml)</label>
                    <select
                      value={crawlSite}
                      onChange={(e) => {
                        setCrawlSite(e.target.value);
                        const match = sites.find((s) => s.filename === e.target.value);
                        if (match?.config?.base_url) {
                          setCrawlComicUrl(match.config.base_url);
                        }
                      }}
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100 focus:border-sky-500 focus:outline-none"
                    >
                      {sites.map((s) => (
                        <option key={s.filename} value={s.filename}>
                          {s.filename} ({s.config?.site_name || '无效配置'})
                        </option>
                      ))}
                    </select>
                  </div>

                  <div>
                    <label className="mb-1 block text-xs text-slate-300">
                      目标漫画详情页 URL（留空则按站点 comic_list 整站采集）
                    </label>
                    <input
                      type="url"
                      value={crawlComicUrl}
                      onChange={(e) => setCrawlComicUrl(e.target.value)}
                      placeholder="https://example.com/comic/1"
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100 placeholder-slate-500 focus:border-sky-500 focus:outline-none"
                    />
                  </div>

                  <div>
                    <label className="mb-1 block text-xs text-slate-300">
                      最大采集话数 --max-chapters（留空=采集全部章节）
                    </label>
                    <input
                      type="number"
                      min={1}
                      value={crawlMaxChapters}
                      onChange={(e) => setCrawlMaxChapters(e.target.value)}
                      placeholder="留空采集全部"
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100 placeholder-slate-500 focus:border-sky-500 focus:outline-none"
                    />
                  </div>

                  <div className="flex flex-wrap gap-2 pt-2">
                    <button
                      type="button"
                      onClick={() => void handleStartCrawl(true)}
                      className="rounded-lg border border-slate-700 bg-slate-800 px-4 py-2 text-xs font-medium text-slate-200 hover:bg-slate-700"
                    >
                      试跑调试 (Dry-Run)
                    </button>
                    <button
                      type="button"
                      onClick={() => void handleStartCrawl(false)}
                      className="rounded-lg bg-sky-600 px-4 py-2 text-xs font-semibold text-white hover:bg-sky-500"
                    >
                      开始采集入库
                    </button>
                  </div>
                </div>
              </section>

              {/* Render / Resume Card */}
              <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5">
                <h2 className="text-base font-semibold text-white">2. 全彩简中重绘 / 断点续跑</h2>
                <p className="mt-1 text-xs text-slate-400">
                  调用本机 agy image-generator 串行执行全彩上色与简体中文嵌字重绘。
                </p>

                <form onSubmit={(e) => void handleStartRender(e)} className="mt-4 space-y-3 text-sm">
                  <div className="grid gap-3 sm:grid-cols-2">
                    <div>
                      <label className="mb-1 block text-xs text-slate-300">目标漫画</label>
                      <select
                        value={renderComic}
                        onChange={(e) => setRenderComic(e.target.value)}
                        className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100 focus:border-sky-500 focus:outline-none"
                      >
                        <option value="all">全部漫画 (all)</option>
                        {comics.map((c) => (
                          <option key={c.slug} value={c.slug}>
                            {c.title} ({c.processed_pages}/{c.total_pages})
                          </option>
                        ))}
                      </select>
                    </div>

                    <div>
                      <label className="mb-1 block text-xs text-slate-300">指定章节（留空=全部）</label>
                      <select
                        value={renderChapter}
                        onChange={(e) => setRenderChapter(e.target.value)}
                        disabled={renderComic === 'all'}
                        className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100 focus:border-sky-500 focus:outline-none disabled:opacity-50"
                      >
                        <option value="">全部章节</option>
                        {renderChapters.map((ch) => (
                          <option key={ch.chapter_code} value={ch.chapter_code}>
                            {ch.chapter_code} · {ch.title} ({ch.processed_pages}/{ch.total_pages})
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>

                  <div className="grid gap-3 sm:grid-cols-3">
                    <div>
                      <label className="mb-1 block text-xs text-slate-300">执行模式</label>
                      <select
                        value={renderMode}
                        onChange={(e) => setRenderMode(e.target.value as 'render' | 'resume')}
                        className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100 focus:border-sky-500 focus:outline-none"
                      >
                        <option value="resume">断点续跑 (resume)</option>
                        <option value="render">标准渲染 (render)</option>
                      </select>
                    </div>

                    <div>
                      <label className="mb-1 block text-xs text-slate-300">单次生图上限 --limit</label>
                      <input
                        type="number"
                        min={1}
                        value={renderLimit}
                        onChange={(e) => setRenderLimit(e.target.value)}
                        placeholder="留空不限"
                        className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100 placeholder-slate-500 focus:border-sky-500 focus:outline-none"
                      />
                    </div>

                    <div>
                      <label className="mb-1 block text-xs text-slate-300">指定单页 --page</label>
                      <input
                        type="number"
                        min={1}
                        disabled={renderMode !== 'render'}
                        value={renderPage}
                        onChange={(e) => setRenderPage(e.target.value)}
                        placeholder="仅 render 模式"
                        className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100 placeholder-slate-500 focus:border-sky-500 focus:outline-none disabled:opacity-50"
                      />
                    </div>
                  </div>

                  <div className="flex flex-wrap gap-4 pt-1 text-xs text-slate-300">
                    {renderMode === 'resume' ? (
                      <>
                        <label className="flex items-center gap-1.5">
                          <input
                            type="checkbox"
                            checked={renderRetryFailed}
                            onChange={(e) => setRenderRetryFailed(e.target.checked)}
                          />
                          重试失败页 (--retry-failed)
                        </label>
                        <label className="flex items-center gap-1.5">
                          <input
                            type="checkbox"
                            checked={renderRetryBlocked}
                            onChange={(e) => setRenderRetryBlocked(e.target.checked)}
                          />
                          重试安全拦截 (--retry-blocked)
                        </label>
                      </>
                    ) : (
                      <label className="flex items-center gap-1.5">
                        <input
                          type="checkbox"
                          checked={renderForce}
                          onChange={(e) => setRenderForce(e.target.checked)}
                        />
                        强制覆盖重绘 (--force)
                      </label>
                    )}
                  </div>

                  <div className="pt-2">
                    <button
                      type="submit"
                      className="rounded-lg bg-emerald-600 px-4 py-2 text-xs font-semibold text-white hover:bg-emerald-500"
                    >
                      启动彩译任务
                    </button>
                  </div>
                </form>
              </section>
            </div>

            {/* Live Jobs & Logs Panel */}
            <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5">
              <div className="flex items-center justify-between">
                <h2 className="text-base font-semibold text-white">后台任务与实时日志</h2>
                <button
                  type="button"
                  onClick={() => void fetchJobs().then(setJobs)}
                  className="rounded-lg border border-slate-700 bg-slate-800 px-3 py-1 text-xs text-slate-300 hover:bg-slate-700"
                >
                  刷新日志
                </button>
              </div>

              {jobs.length === 0 ? (
                <p className="mt-4 text-xs text-slate-500">暂无通过 Web UI 启动的任务记录。</p>
              ) : (
                <div className="mt-4 grid gap-4 lg:grid-cols-3">
                  <div className="space-y-2">
                    {jobs.map((job) => (
                      <div
                        key={job.id}
                        onClick={() => setSelectedJobId(job.id)}
                        className={`cursor-pointer rounded-xl border p-3 transition ${
                          activeJob?.id === job.id
                            ? 'border-sky-500/60 bg-slate-800/80'
                            : 'border-slate-800 bg-slate-950/60 hover:border-slate-700'
                        }`}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="truncate text-xs font-medium text-slate-100">
                            {job.label}
                          </span>
                          <span
                            className={`shrink-0 rounded-full border px-2 py-0.5 text-[10px] font-medium ${statusBadge(
                              job.status
                            )}`}
                          >
                            {job.status}
                          </span>
                        </div>
                        <div className="mt-2 flex items-center justify-between text-[11px] text-slate-400">
                          <span>ID: {job.id}</span>
                          {job.status === 'running' && (
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                void handleStopJob(job.id);
                              }}
                              className="rounded bg-rose-600/80 px-2 py-0.5 text-[11px] font-medium text-white hover:bg-rose-500"
                            >
                              停止任务
                            </button>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>

                  <div className="lg:col-span-2">
                    <div className="h-80 overflow-y-auto rounded-xl border border-slate-800 bg-black/80 p-3 font-mono text-xs leading-relaxed text-slate-200">
                      {activeJob && activeJob.logs.length > 0 ? (
                        activeJob.logs.map((line, i) => (
                          <div key={i} className="whitespace-pre-wrap break-all">
                            {line}
                          </div>
                        ))
                      ) : (
                        <span className="text-slate-500">等待任务日志输出...</span>
                      )}
                    </div>
                  </div>
                </div>
              )}
            </section>
          </div>
        )}

        {/* TAB 2: SITE CONFIG EDITOR */}
        {tab === 'sites' && (
          <div className="grid gap-6 lg:grid-cols-4">
            <aside className="space-y-2 rounded-2xl border border-slate-800 bg-slate-900/70 p-4">
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-semibold text-white">已配置站点</h2>
                <button
                  type="button"
                  onClick={handleNewSite}
                  className="rounded-lg bg-sky-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-sky-500"
                >
                  + 新建
                </button>
              </div>
              <div className="space-y-1.5 pt-2">
                {sites.map((s) => (
                  <div
                    key={s.filename}
                    className={`flex items-center justify-between rounded-lg border px-3 py-2 text-xs ${
                      editFilename === s.filename
                        ? 'border-sky-500/60 bg-sky-950/30 text-sky-200'
                        : 'border-slate-800 bg-slate-950/60 text-slate-300 hover:border-slate-700'
                    }`}
                  >
                    <button
                      type="button"
                      onClick={() => handleSelectSiteForEdit(s)}
                      className="min-w-0 flex-1 truncate text-left"
                    >
                      <div className="truncate font-medium">{s.filename}</div>
                      <div className="truncate text-[11px] text-slate-400">
                        {s.config?.base_url || s.error}
                      </div>
                    </button>
                    {s.filename !== 'example_site.yaml' && (
                      <button
                        type="button"
                        onClick={() => void handleDeleteSite(s.filename)}
                        className="ml-2 text-rose-400 hover:text-rose-300"
                        title="删除"
                      >
                        ✕
                      </button>
                    )}
                  </div>
                ))}
              </div>
            </aside>

            <form
              onSubmit={(e) => void handleSaveSite(e)}
              className="space-y-5 rounded-2xl border border-slate-800 bg-slate-900/70 p-5 text-sm lg:col-span-3"
            >
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-3">
                <h2 className="text-base font-semibold text-white">站点规则编辑器 (YAML)</h2>
                <button
                  type="submit"
                  className="rounded-lg bg-sky-600 px-4 py-1.5 text-xs font-semibold text-white hover:bg-sky-500"
                >
                  保存站点配置
                </button>
              </div>

              {/* Basic site info */}
              <div className="grid gap-3 sm:grid-cols-2">
                <div>
                  <label className="mb-1 block text-xs text-slate-300">配置文件名 (.yaml)</label>
                  <input
                    required
                    value={editFilename}
                    onChange={(e) => setEditFilename(e.target.value)}
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-300">站点名称 (site_name)</label>
                  <input
                    required
                    value={editSite.site_name}
                    onChange={(e) => setEditSite({ ...editSite, site_name: e.target.value })}
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-300">站点根网址 (base_url)</label>
                  <input
                    required
                    value={editSite.base_url}
                    onChange={(e) => setEditSite({ ...editSite, base_url: e.target.value })}
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-300">认证模式 (auth_mode)</label>
                  <select
                    value={editSite.auth_mode}
                    onChange={(e) =>
                      setEditSite({
                        ...editSite,
                        auth_mode: e.target.value as 'none' | 'interactive',
                      })
                    }
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                  >
                    <option value="none">none（无需登录，无头采集）</option>
                    <option value="interactive">interactive（人工登录一次复用会话）</option>
                  </select>
                </div>
                {editSite.auth_mode === 'interactive' && (
                  <>
                    <div>
                      <label className="mb-1 block text-xs text-slate-300">登录页 URL (login_url)</label>
                      <input
                        value={editSite.login_url || ''}
                        onChange={(e) =>
                          setEditSite({ ...editSite, login_url: e.target.value || null })
                        }
                        className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                      />
                    </div>
                    <div>
                      <label className="mb-1 block text-xs text-slate-300">
                        需登录特征选择器 (login_required_selector)
                      </label>
                      <input
                        value={editSite.login_required_selector || ''}
                        onChange={(e) =>
                          setEditSite({
                            ...editSite,
                            login_required_selector: e.target.value || null,
                          })
                        }
                        className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                      />
                    </div>
                  </>
                )}
              </div>

              {/* Comic detail selectors */}
              <div className="space-y-3 border-t border-slate-800 pt-4">
                <h3 className="text-xs font-semibold uppercase tracking-wider text-sky-400">
                  漫画详情页选择器 (comic_detail)
                </h3>
                <div className="grid gap-3 sm:grid-cols-2">
                  <div>
                    <label className="mb-1 block text-xs text-slate-300">书名选择器</label>
                    <input
                      required
                      value={editSite.comic_detail.title_selector}
                      onChange={(e) =>
                        setEditSite({
                          ...editSite,
                          comic_detail: { ...editSite.comic_detail, title_selector: e.target.value },
                        })
                      }
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-xs text-slate-300">封面图选择器</label>
                    <input
                      value={editSite.comic_detail.cover_selector || ''}
                      onChange={(e) =>
                        setEditSite({
                          ...editSite,
                          comic_detail: {
                            ...editSite.comic_detail,
                            cover_selector: e.target.value || null,
                          },
                        })
                      }
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-xs text-slate-300">章节项选择器</label>
                    <input
                      required
                      value={editSite.comic_detail.chapter_item_selector}
                      onChange={(e) =>
                        setEditSite({
                          ...editSite,
                          comic_detail: {
                            ...editSite.comic_detail,
                            chapter_item_selector: e.target.value,
                          },
                        })
                      }
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-xs text-slate-300">章节标题 / 链接选择器</label>
                    <input
                      required
                      value={editSite.comic_detail.chapter_link_selector}
                      onChange={(e) =>
                        setEditSite({
                          ...editSite,
                          comic_detail: {
                            ...editSite.comic_detail,
                            chapter_title_selector: e.target.value,
                            chapter_link_selector: e.target.value,
                          },
                        })
                      }
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                    />
                  </div>
                </div>
                <label className="flex items-center gap-2 text-xs text-slate-300">
                  <input
                    type="checkbox"
                    checked={editSite.comic_detail.reverse_chapters}
                    onChange={(e) =>
                      setEditSite({
                        ...editSite,
                        comic_detail: {
                          ...editSite.comic_detail,
                          reverse_chapters: e.target.checked,
                        },
                      })
                    }
                  />
                  章节倒序排列（站点最新话在前时勾选，自动反转为第 1 话起）
                </label>
              </div>

              {/* Chapter reader selectors */}
              <div className="space-y-3 border-t border-slate-800 pt-4">
                <h3 className="text-xs font-semibold uppercase tracking-wider text-sky-400">
                  章节阅读页采集参数 (chapter_reader)
                </h3>
                <div className="grid gap-3 sm:grid-cols-2">
                  <div>
                    <label className="mb-1 block text-xs text-slate-300">翻页模式</label>
                    <select
                      value={editSite.chapter_reader.pagination_mode}
                      onChange={(e) =>
                        setEditSite({
                          ...editSite,
                          chapter_reader: {
                            ...editSite.chapter_reader,
                            pagination_mode: e.target.value as 'vertical_scroll' | 'next_page',
                          },
                        })
                      }
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                    >
                      <option value="vertical_scroll">vertical_scroll（条漫边滚边采）</option>
                      <option value="next_page">next_page（点击下一页逐页采集）</option>
                    </select>
                  </div>
                  <div>
                    <label className="mb-1 block text-xs text-slate-300">漫画图片选择器</label>
                    <input
                      required
                      value={editSite.chapter_reader.image_selector}
                      onChange={(e) =>
                        setEditSite({
                          ...editSite,
                          chapter_reader: {
                            ...editSite.chapter_reader,
                            image_selector: e.target.value,
                          },
                        })
                      }
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-xs text-slate-300">
                      图片属性优先级（逗号分隔）
                    </label>
                    <input
                      value={imageAttrsText}
                      onChange={(e) => setImageAttrsText(e.target.value)}
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-xs text-slate-300">
                      排除广告/杂图 URL 正则（逗号分隔）
                    </label>
                    <input
                      value={excludePatternsText}
                      onChange={(e) => setExcludePatternsText(e.target.value)}
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-xs text-slate-300">最小有效图片宽度 (px)</label>
                    <input
                      type="number"
                      min={0}
                      value={editSite.chapter_reader.min_image_width}
                      onChange={(e) =>
                        setEditSite({
                          ...editSite,
                          chapter_reader: {
                            ...editSite.chapter_reader,
                            min_image_width: Number(e.target.value),
                          },
                        })
                      }
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-xs text-slate-300">页面超时 (ms)</label>
                    <input
                      type="number"
                      min={1000}
                      value={editSite.chapter_reader.page_timeout_ms}
                      onChange={(e) =>
                        setEditSite({
                          ...editSite,
                          chapter_reader: {
                            ...editSite.chapter_reader,
                            page_timeout_ms: Number(e.target.value),
                          },
                        })
                      }
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                    />
                  </div>
                </div>
              </div>
            </form>
          </div>
        )}

        {/* TAB 3: GLOBAL CONFIG EDITOR */}
        {tab === 'config' && globalCfg && (
          <form
            onSubmit={(e) => void handleSaveGlobalConfig(e)}
            className="mx-auto max-w-3xl space-y-5 rounded-2xl border border-slate-800 bg-slate-900/70 p-6 text-sm"
          >
            <div className="flex items-center justify-between border-b border-slate-800 pb-3">
              <div>
                <h2 className="text-base font-semibold text-white">全局运行参数 (config.yaml)</h2>
                <p className="text-xs text-slate-400">
                  修改后原子写回 config.yaml，新建采集与彩译任务即时生效。
                </p>
              </div>
              <button
                type="submit"
                className="rounded-lg bg-sky-600 px-4 py-2 text-xs font-semibold text-white hover:bg-sky-500"
              >
                保存全局配置
              </button>
            </div>

            <div className="grid gap-4 sm:grid-cols-2">
              <div>
                <label className="mb-1 block text-xs text-slate-300">agy 可执行命令 (agy_bin)</label>
                <input
                  value={globalCfg.agy_bin}
                  onChange={(e) => setGlobalCfg({ ...globalCfg, agy_bin: e.target.value })}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-300">agy 执行模式 (agy_mode)</label>
                <select
                  value={globalCfg.agy_mode}
                  onChange={(e) =>
                    setGlobalCfg({
                      ...globalCfg,
                      agy_mode: e.target.value as GlobalConfigData['agy_mode'],
                    })
                  }
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                >
                  <option value="auto">auto（推荐：非交互自动执行复制）</option>
                  <option value="accept-edits">accept-edits</option>
                  <option value="plan">plan</option>
                </select>
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-300">单次生图超时 (秒)</label>
                <input
                  type="number"
                  min={10}
                  value={globalCfg.agy_timeout_sec}
                  onChange={(e) =>
                    setGlobalCfg({ ...globalCfg, agy_timeout_sec: Number(e.target.value) })
                  }
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-300">每页生图冷却间隔 (秒)</label>
                <input
                  type="number"
                  step="0.5"
                  min={0}
                  value={globalCfg.page_interval_sec}
                  onChange={(e) =>
                    setGlobalCfg({ ...globalCfg, page_interval_sec: Number(e.target.value) })
                  }
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-300">采集话间请求延迟 (秒)</label>
                <input
                  type="number"
                  step="0.1"
                  min={0}
                  value={globalCfg.request_delay_sec}
                  onChange={(e) =>
                    setGlobalCfg({ ...globalCfg, request_delay_sec: Number(e.target.value) })
                  }
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-300">图片下载并发数</label>
                <input
                  type="number"
                  min={1}
                  max={32}
                  value={globalCfg.download_concurrency}
                  onChange={(e) =>
                    setGlobalCfg({ ...globalCfg, download_concurrency: Number(e.target.value) })
                  }
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-300">触发长图切分高宽比阈值</label>
                <input
                  type="number"
                  step="0.1"
                  min={1.1}
                  value={globalCfg.max_aspect_ratio_before_slice}
                  onChange={(e) =>
                    setGlobalCfg({
                      ...globalCfg,
                      max_aspect_ratio_before_slice: Number(e.target.value),
                    })
                  }
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-300">目标切片高宽比</label>
                <input
                  type="number"
                  step="0.1"
                  min={0.6}
                  value={globalCfg.target_slice_aspect_ratio}
                  onChange={(e) =>
                    setGlobalCfg({
                      ...globalCfg,
                      target_slice_aspect_ratio: Number(e.target.value),
                    })
                  }
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-300">末段合并最小占比</label>
                <input
                  type="number"
                  step="0.05"
                  min={0.05}
                  max={0.95}
                  value={globalCfg.min_tail_slice_ratio}
                  onChange={(e) =>
                    setGlobalCfg({ ...globalCfg, min_tail_slice_ratio: Number(e.target.value) })
                  }
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-300">成图最小有效边长 (px)</label>
                <input
                  type="number"
                  min={16}
                  value={globalCfg.min_valid_image_dim}
                  onChange={(e) =>
                    setGlobalCfg({ ...globalCfg, min_valid_image_dim: Number(e.target.value) })
                  }
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                />
              </div>
            </div>

            <label className="flex items-center gap-2 pt-2 text-xs text-slate-300">
              <input
                type="checkbox"
                checked={globalCfg.dangerously_skip_permissions}
                onChange={(e) =>
                  setGlobalCfg({
                    ...globalCfg,
                    dangerously_skip_permissions: e.target.checked,
                  })
                }
              />
              启用 --dangerously-skip-permissions --sandbox
            </label>
          </form>
        )}
      </main>
    </div>
  );
};
