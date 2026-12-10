import React from 'react';
import { ComicSummary, getReadingProgress } from '../api/client';

interface ComicCardProps {
  comic: ComicSummary;
  onOpen: (comic: ComicSummary) => void;
}

export const ComicCard: React.FC<ComicCardProps> = ({ comic, onOpen }) => {
  const progress = getReadingProgress(comic.slug);
  const pct =
    comic.total_pages > 0
      ? Math.min(100, Math.round((comic.processed_pages / comic.total_pages) * 100))
      : 0;

  let badgeText = '待彩译';
  let badgeClass = 'bg-slate-700/90 text-slate-200';
  if (comic.total_pages > 0 && comic.processed_pages === comic.total_pages) {
    badgeText = '已全彩';
    badgeClass = 'bg-emerald-600/90 text-white';
  } else if (comic.paused_pages > 0) {
    badgeText = `配额暂停 ${comic.paused_pages}`;
    badgeClass = 'bg-amber-600/90 text-white';
  } else if (comic.blocked_pages > 0) {
    badgeText = `安全拦截 ${comic.blocked_pages}`;
    badgeClass = 'bg-rose-600/90 text-white';
  } else if (comic.processed_pages > 0) {
    badgeText = `彩译中 ${pct}%`;
    badgeClass = 'bg-sky-600/90 text-white';
  }

  return (
    <button
      type="button"
      onClick={() => onOpen(comic)}
      className="group flex flex-col overflow-hidden rounded-xl border border-slate-800 bg-slate-900/90 text-left shadow-lg transition hover:-translate-y-0.5 hover:border-sky-500/60 hover:shadow-sky-900/20 focus:outline-none focus:ring-2 focus:ring-sky-500"
    >
      <div className="relative aspect-[3/4] w-full overflow-hidden bg-slate-800">
        {comic.cover_url ? (
          <img
            src={comic.cover_url}
            alt={comic.title}
            loading="lazy"
            className="h-full w-full object-cover transition duration-300 group-hover:scale-105"
          />
        ) : (
          <div className="flex h-full w-full items-center justify-center text-sm text-slate-500">
            暂无封面
          </div>
        )}
        <span
          className={`absolute right-2 top-2 rounded-full px-2.5 py-0.5 text-xs font-medium shadow ${badgeClass}`}
        >
          {badgeText}
        </span>
        {progress && (
          <span className="absolute bottom-2 left-2 rounded bg-black/75 px-2 py-0.5 text-xs text-slate-200 backdrop-blur-sm">
            续读 {progress.chapterCode} · 第 {progress.pageIndex} 页
          </span>
        )}
      </div>

      <div className="flex flex-1 flex-col justify-between p-3">
        <h3 className="line-clamp-2 text-sm font-semibold text-slate-100 group-hover:text-sky-300">
          {comic.title}
        </h3>

        <div className="mt-3 space-y-1.5">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>共 {comic.total_chapters} 话</span>
            <span>
              {comic.processed_pages} / {comic.total_pages} 页
            </span>
          </div>
          <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
            <div
              className="h-full rounded-full bg-gradient-to-r from-sky-500 to-emerald-400 transition-all"
              style={{ width: `${pct}%` }}
            />
          </div>
        </div>
      </div>
    </button>
  );
};
