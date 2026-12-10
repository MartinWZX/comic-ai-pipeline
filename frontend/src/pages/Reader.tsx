import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  ChapterDetail,
  ComicDetail,
  PageData,
  fetchChapterDetail,
  fetchComicDetail,
  getReadingProgress,
  saveReadingProgress,
} from '../api/client';
import { ReaderTheme, ReaderToolbar, ReaderWidth } from '../components/ReaderToolbar';

interface ReaderProps {
  slug: string;
  chapterCode: string;
  initialPage?: number;
  onBack: () => void;
  onNavigateChapter: (chapterCode: string) => void;
}

const WIDTH_CLASS_MAP: Record<ReaderWidth, string> = {
  narrow: 'max-w-[640px]',
  medium: 'max-w-[840px]',
  wide: 'max-w-[1080px]',
};

export const Reader: React.FC<ReaderProps> = ({
  slug,
  chapterCode,
  initialPage,
  onBack,
  onNavigateChapter,
}) => {
  const [comic, setComic] = useState<ComicDetail | null>(null);
  const [chapter, setChapter] = useState<ChapterDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [toolbarVisible, setToolbarVisible] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [showOriginal, setShowOriginal] = useState(false);
  const [readerWidth, setReaderWidth] = useState<ReaderWidth>('medium');
  const [readerTheme, setReaderTheme] = useState<ReaderTheme>('dark');

  const [currentPage, setCurrentPage] = useState(1);
  const [failedPages, setFailedPages] = useState<Record<number, number>>({});
  const [retryCounts, setRetryCounts] = useState<Record<number, number>>({});

  const pageRefs = useRef<Map<number, HTMLDivElement>>(new Map());
  const currentPageRef = useRef(1);
  const restoredForChapterRef = useRef<string | null>(null);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError(null);
    setFailedPages({});
    setRetryCounts({});
    restoredForChapterRef.current = null;

    Promise.all([fetchComicDetail(slug), fetchChapterDetail(slug, chapterCode)])
      .then(([comicData, chapterData]) => {
        if (!active) return;
        setComic(comicData);
        setChapter(chapterData);
        setCurrentPage(1);
        currentPageRef.current = 1;
      })
      .catch((err) => {
        if (!active) return;
        setError(err instanceof Error ? err.message : '加载章节失败');
      })
      .finally(() => {
        if (active) setLoading(false);
      });

    return () => {
      active = false;
    };
  }, [slug, chapterCode]);

  // Restore saved page anchor on initial entry to this chapter, or scroll to top on chapter switch
  useEffect(() => {
    if (!chapter || chapter.pages.length === 0) return;
    if (restoredForChapterRef.current === chapter.chapter_code) return;
    restoredForChapterRef.current = chapter.chapter_code;

    const hashMatch = window.location.hash.match(/^#page-(\d+)$/);
    const hashPage = hashMatch ? parseInt(hashMatch[1], 10) : undefined;
    const saved = getReadingProgress(slug);
    const savedPage = saved && saved.chapterCode === chapter.chapter_code ? saved.pageIndex : undefined;

    const targetPage = hashPage ?? initialPage ?? savedPage;
    if (targetPage && targetPage > 1) {
      requestAnimationFrame(() => {
        const el = document.getElementById(`page-${targetPage}`);
        if (el) {
          el.scrollIntoView({ behavior: 'auto', block: 'start' });
          setCurrentPage(targetPage);
          currentPageRef.current = targetPage;
        }
      });
    } else {
      window.scrollTo({ top: 0, behavior: 'auto' });
    }
  }, [chapter, slug, initialPage]);

  // IntersectionObserver for live page indicator & localStorage persistence
  useEffect(() => {
    if (!chapter || chapter.pages.length === 0) return;

    const observer = new IntersectionObserver(
      (entries) => {
        let bestPage: number | null = null;
        let bestRatio = 0;
        for (const entry of entries) {
          if (entry.isIntersecting) {
            const idxStr = entry.target.getAttribute('data-page-index');
            const idx = idxStr ? parseInt(idxStr, 10) : NaN;
            if (!Number.isNaN(idx) && entry.intersectionRatio >= bestRatio) {
              bestRatio = entry.intersectionRatio;
              bestPage = idx;
            }
          }
        }
        if (bestPage !== null && bestPage !== currentPageRef.current) {
          currentPageRef.current = bestPage;
          setCurrentPage(bestPage);
          saveReadingProgress(slug, chapter.chapter_code, bestPage);
        }
      },
      {
        rootMargin: '-20% 0px -55% 0px',
        threshold: [0, 0.1, 0.25, 0.5, 0.75, 1],
      }
    );

    for (const el of pageRefs.current.values()) {
      observer.observe(el);
    }

    return () => observer.disconnect();
  }, [chapter, slug]);

  // Keep reading position stable when toggling Original / Colored version
  const handleToggleOriginal = useCallback(() => {
    const anchorPage = currentPageRef.current;
    const anchorEl = document.getElementById(`page-${anchorPage}`);
    const prevTop = anchorEl ? anchorEl.getBoundingClientRect().top : 0;

    setShowOriginal((prev) => !prev);

    requestAnimationFrame(() => {
      const updatedEl = document.getElementById(`page-${anchorPage}`);
      if (updatedEl) {
        const newTop = updatedEl.getBoundingClientRect().top;
        const delta = newTop - prevTop;
        if (Math.abs(delta) > 1) {
          window.scrollBy(0, delta);
        }
      }
    });
  }, []);

  const handleGoChapter = useCallback(
    (nextCode: string | null) => {
      if (!nextCode) return;
      setDrawerOpen(false);
      window.scrollTo({ top: 0, behavior: 'auto' });
      onNavigateChapter(nextCode);
    },
    [onNavigateChapter]
  );

  // Keyboard shortcuts: ArrowLeft, ArrowRight, O
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement) {
        return;
      }
      if (e.key === 'ArrowLeft' && chapter?.prev_chapter_code) {
        handleGoChapter(chapter.prev_chapter_code);
      } else if (e.key === 'ArrowRight' && chapter?.next_chapter_code) {
        handleGoChapter(chapter.next_chapter_code);
      } else if (e.key === 'o' || e.key === 'O') {
        handleToggleOriginal();
      } else if (e.key === 'Escape') {
        setDrawerOpen(false);
        setToolbarVisible(false);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [chapter, handleGoChapter, handleToggleOriginal]);

  const getImageSrc = (page: PageData): string => {
    const baseUrl = showOriginal ? page.raw_url : page.display_url;
    const retry = retryCounts[page.page_index] || 0;
    if (retry === 0) return baseUrl;
    const sep = baseUrl.includes('?') ? '&' : '?';
    return `${baseUrl}${sep}retry=${retry}`;
  };

  const handleRetryImage = (pageIndex: number, e: React.MouseEvent) => {
    e.stopPropagation();
    setFailedPages((prev) => {
      const next = { ...prev };
      delete next[pageIndex];
      return next;
    });
    setRetryCounts((prev) => ({
      ...prev,
      [pageIndex]: (prev[pageIndex] || 0) + 1,
    }));
  };

  const themeBg =
    readerTheme === 'dark' ? 'bg-[#111318] text-slate-100' : 'bg-[#f4ecd8] text-stone-900';

  return (
    <div
      className={`min-h-screen select-none transition-colors duration-200 ${themeBg}`}
      onClick={() => setToolbarVisible((v) => !v)}
    >
      <ReaderToolbar
        visible={toolbarVisible}
        comicTitle={chapter?.comic_title || comic?.title || slug}
        chapterTitle={chapter?.title || chapterCode}
        hasPrev={Boolean(chapter?.prev_chapter_code)}
        hasNext={Boolean(chapter?.next_chapter_code)}
        showOriginal={showOriginal}
        readerWidth={readerWidth}
        readerTheme={readerTheme}
        onBack={onBack}
        onToggleDrawer={() => setDrawerOpen((d) => !d)}
        onPrevChapter={() => handleGoChapter(chapter?.prev_chapter_code ?? null)}
        onNextChapter={() => handleGoChapter(chapter?.next_chapter_code ?? null)}
        onToggleOriginal={handleToggleOriginal}
        onChangeWidth={setReaderWidth}
        onChangeTheme={setReaderTheme}
      />

      {/* Chapter Drawer */}
      {drawerOpen && (
        <div
          className="fixed inset-0 z-40 flex justify-end bg-black/60 backdrop-blur-xs"
          onClick={(e) => {
            e.stopPropagation();
            setDrawerOpen(false);
          }}
        >
          <aside
            className="flex h-full w-80 max-w-[85vw] flex-col border-l border-slate-800 bg-slate-950 text-slate-100 shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between border-b border-slate-800 px-4 py-3">
              <h2 className="font-semibold">章节目录</h2>
              <button
                type="button"
                onClick={() => setDrawerOpen(false)}
                className="rounded px-2 py-1 text-xs text-slate-400 hover:bg-slate-800 hover:text-white"
              >
                关闭
              </button>
            </div>
            <div className="flex-1 overflow-y-auto p-2">
              {comic?.chapters.map((ch) => {
                const isCurrent = ch.chapter_code === chapterCode;
                return (
                  <button
                    key={ch.chapter_code}
                    type="button"
                    onClick={() => handleGoChapter(ch.chapter_code)}
                    className={`mb-1 flex w-full items-center justify-between rounded-lg px-3 py-2.5 text-left text-sm transition ${
                      isCurrent
                        ? 'bg-sky-600/20 font-semibold text-sky-300 ring-1 ring-sky-500/50'
                        : 'text-slate-300 hover:bg-slate-800'
                    }`}
                  >
                    <span className="truncate">{ch.title}</span>
                    <span className="ml-2 shrink-0 text-xs text-slate-400">
                      {ch.processed_pages}/{ch.total_pages}
                    </span>
                  </button>
                );
              })}
            </div>
          </aside>
        </div>
      )}

      {/* Main Webtoon Strip (0px gap, aspect-ratio reserved for zero CLS) */}
      <main className={`mx-auto w-full ${WIDTH_CLASS_MAP[readerWidth]}`}>
        {loading ? (
          <div className="flex min-h-screen items-center justify-center text-sm opacity-70">
            正在加载章节...
          </div>
        ) : error ? (
          <div className="flex min-h-screen flex-col items-center justify-center gap-4 px-4 text-center">
            <p className="text-rose-400">{error}</p>
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                onBack();
              }}
              className="rounded-lg bg-slate-800 px-4 py-2 text-sm text-white hover:bg-slate-700"
            >
              返回书架
            </button>
          </div>
        ) : chapter ? (
          <>
            <div className="flex flex-col gap-0">
              {chapter.pages.map((page) => {
                const aspectStyle: React.CSSProperties =
                  page.width && page.height
                    ? { aspectRatio: `${page.width} / ${page.height}` }
                    : { minHeight: '420px' };
                const isFailed = Boolean(failedPages[page.page_index]);

                return (
                  <div
                    key={page.page_index}
                    id={`page-${page.page_index}`}
                    data-page-index={page.page_index}
                    ref={(node) => {
                      if (node) {
                        pageRefs.current.set(page.page_index, node);
                      } else {
                        pageRefs.current.delete(page.page_index);
                      }
                    }}
                    style={aspectStyle}
                    className="relative w-full overflow-hidden bg-slate-900/40"
                  >
                    {isFailed ? (
                      <div className="flex h-full min-h-[280px] w-full flex-col items-center justify-center gap-3 border border-slate-800/60 bg-slate-900/80 p-6 text-slate-300">
                        <span className="text-sm">第 {page.page_index} 页图片加载失败</span>
                        <button
                          type="button"
                          onClick={(e) => handleRetryImage(page.page_index, e)}
                          className="rounded-lg bg-sky-600 px-4 py-1.5 text-xs font-medium text-white hover:bg-sky-500"
                        >
                          点击重试
                        </button>
                      </div>
                    ) : (
                      <img
                        src={getImageSrc(page)}
                        alt={`第 ${page.page_index} 页`}
                        loading="lazy"
                        decoding="async"
                        onError={() =>
                          setFailedPages((prev) => ({
                            ...prev,
                            [page.page_index]: (prev[page.page_index] || 0) + 1,
                          }))
                        }
                        className="block h-full w-full object-contain"
                      />
                    )}
                  </div>
                );
              })}
            </div>

            {/* Bottom Next Chapter Card */}
            <div
              className="px-4 py-12"
              onClick={(e) => e.stopPropagation()}
            >
              <div className="mx-auto max-w-md rounded-2xl border border-slate-700/60 bg-slate-900/90 p-6 text-center text-slate-100 shadow-lg">
                <p className="text-xs text-slate-400">本话已读完 · {chapter.title}</p>
                {chapter.next_chapter_code ? (
                  <button
                    type="button"
                    onClick={() => handleGoChapter(chapter.next_chapter_code)}
                    className="mt-4 w-full rounded-xl bg-sky-600 px-5 py-3 text-sm font-semibold text-white hover:bg-sky-500"
                  >
                    进入下一话 →
                  </button>
                ) : (
                  <button
                    type="button"
                    onClick={onBack}
                    className="mt-4 w-full rounded-xl bg-slate-800 px-5 py-3 text-sm font-semibold text-slate-200 hover:bg-slate-700"
                  >
                    已是最新话 · 返回书架
                  </button>
                )}
              </div>
            </div>
          </>
        ) : null}
      </main>

      {/* Bottom-right translucent page indicator badge */}
      {chapter && chapter.pages.length > 0 && (
        <div
          className="pointer-events-none fixed bottom-4 right-4 z-20 rounded-full bg-black/65 px-3 py-1 text-xs font-medium text-white backdrop-blur-sm"
          aria-live="polite"
        >
          {currentPage} / {chapter.pages.length}
        </div>
      )}
    </div>
  );
};
