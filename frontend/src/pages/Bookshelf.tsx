import React, { useCallback, useEffect, useState } from 'react';
import { ComicSummary, fetchComics, getReadingProgress } from '../api/client';
import { ComicCard } from '../components/ComicCard';

interface BookshelfProps {
  onOpenReader: (slug: string, chapterCode: string, pageIndex?: number) => void;
  onOpenManage: () => void;
}

export const Bookshelf: React.FC<BookshelfProps> = ({ onOpenReader, onOpenManage }) => {
  const [comics, setComics] = useState<ComicSummary[]>([]);
  const [query, setQuery] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadList = useCallback(async (search: string) => {
    setLoading(true);
    setError(null);
    try {
      const data = await fetchComics(search);
      setComics(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : '加载书架失败');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      void loadList(query);
    }, 150);
    return () => window.clearTimeout(timer);
  }, [query, loadList]);

  const handleOpenComic = (comic: ComicSummary) => {
    const saved = getReadingProgress(comic.slug);
    if (saved) {
      onOpenReader(comic.slug, saved.chapterCode, saved.pageIndex);
      return;
    }
    const targetChapter = comic.first_chapter_code || 'ch_0001';
    onOpenReader(comic.slug, targetChapter);
  };

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <header className="sticky top-0 z-20 border-b border-slate-800 bg-slate-950/90 backdrop-blur-md">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-4 px-4 py-4 sm:px-6">
          <div>
            <h1 className="text-xl font-bold tracking-tight text-white">本地漫画彩译书架</h1>
            <p className="text-xs text-slate-400">
              自适应采集 · 全彩简体中文重绘 · 零抖动条漫阅读
            </p>
          </div>

          <div className="flex w-full items-center gap-2 sm:w-auto">
            <input
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="搜索漫画标题或目录..."
              className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-slate-100 placeholder-slate-500 focus:border-sky-500 focus:outline-none sm:w-64"
            />
            <button
              type="button"
              onClick={() => void loadList(query)}
              className="shrink-0 rounded-lg border border-slate-700 bg-slate-800 px-3.5 py-2 text-sm font-medium text-slate-200 hover:bg-slate-700"
            >
              刷新
            </button>
            <button
              type="button"
              onClick={onOpenManage}
              className="shrink-0 rounded-lg bg-sky-600 px-3.5 py-2 text-sm font-semibold text-white hover:bg-sky-500"
            >
              采集与管理
            </button>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-7xl px-4 py-6 sm:px-6">
        {error && (
          <div className="mb-6 rounded-xl border border-rose-500/40 bg-rose-950/40 p-4 text-sm text-rose-200">
            {error}
          </div>
        )}

        {loading ? (
          <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5">
            {Array.from({ length: 5 }).map((_, i) => (
              <div
                key={i}
                className="aspect-[3/4] animate-pulse rounded-xl border border-slate-800 bg-slate-900"
              />
            ))}
          </div>
        ) : comics.length === 0 ? (
          <div className="mx-auto mt-10 max-w-2xl rounded-2xl border border-slate-800 bg-slate-900/80 p-6 shadow-xl">
            <h2 className="text-lg font-semibold text-white">书库暂无漫画</h2>
            <p className="mt-2 text-sm text-slate-400">
              {query.trim()
                ? `未找到匹配 "${query}" 的漫画，请尝试清空搜索词。`
                : '使用下方 CLI 命令采集并彩译你的第一部本地漫画：'}
            </p>
            {!query.trim() && (
              <pre className="mt-4 overflow-x-auto rounded-xl bg-slate-950 p-4 text-xs leading-relaxed text-sky-300">
{`# 1. 检测环境
python -m backend.cli doctor

# 2. 调试站点选择器（不下载图片）
python -m backend.cli crawl --site sites/example_site.yaml --comic-url <漫画详情页URL> --dry-run

# 3. 一键采集、全彩简中重绘并启动阅读器
python -m backend.cli run-all --site sites/example_site.yaml --comic-url <漫画详情页URL> --limit 10`}
              </pre>
            )}
          </div>
        ) : (
          <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5">
            {comics.map((comic) => (
              <ComicCard key={comic.slug} comic={comic} onOpen={handleOpenComic} />
            ))}
          </div>
        )}
      </main>
    </div>
  );
};
