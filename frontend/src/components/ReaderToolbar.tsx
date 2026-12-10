import React from 'react';

export type ReaderWidth = 'narrow' | 'medium' | 'wide';
export type ReaderTheme = 'dark' | 'eyecare';

interface ReaderToolbarProps {
  visible: boolean;
  comicTitle: string;
  chapterTitle: string;
  hasPrev: boolean;
  hasNext: boolean;
  showOriginal: boolean;
  readerWidth: ReaderWidth;
  readerTheme: ReaderTheme;
  onBack: () => void;
  onToggleDrawer: () => void;
  onPrevChapter: () => void;
  onNextChapter: () => void;
  onToggleOriginal: () => void;
  onChangeWidth: (width: ReaderWidth) => void;
  onChangeTheme: (theme: ReaderTheme) => void;
}

export const ReaderToolbar: React.FC<ReaderToolbarProps> = ({
  visible,
  comicTitle,
  chapterTitle,
  hasPrev,
  hasNext,
  showOriginal,
  readerWidth,
  readerTheme,
  onBack,
  onToggleDrawer,
  onPrevChapter,
  onNextChapter,
  onToggleOriginal,
  onChangeWidth,
  onChangeTheme,
}) => {
  return (
    <>
      {/* Top Bar */}
      <header
        className={`fixed inset-x-0 top-0 z-30 border-b border-white/10 bg-slate-950/90 px-4 py-3 text-slate-100 backdrop-blur-md transition-transform duration-200 ${
          visible ? 'translate-y-0' : '-translate-y-full pointer-events-none'
        }`}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="mx-auto flex max-w-5xl items-center justify-between gap-3">
          <div className="flex min-w-0 items-center gap-3">
            <button
              type="button"
              onClick={onBack}
              className="shrink-0 rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-sm font-medium text-slate-100 hover:bg-slate-700"
            >
              返回书架
            </button>
            <div className="min-w-0">
              <div className="truncate text-sm font-semibold">{comicTitle}</div>
              <div className="truncate text-xs text-slate-400">{chapterTitle}</div>
            </div>
          </div>

          <button
            type="button"
            onClick={onToggleDrawer}
            className="shrink-0 rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-sm text-slate-100 hover:bg-slate-700"
          >
            目录
          </button>
        </div>
      </header>

      {/* Bottom Bar */}
      <footer
        className={`fixed inset-x-0 bottom-0 z-30 border-t border-white/10 bg-slate-950/90 px-4 py-3 text-slate-100 backdrop-blur-md transition-transform duration-200 ${
          visible ? 'translate-y-0' : 'translate-y-full pointer-events-none'
        }`}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="mx-auto flex max-w-5xl flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={!hasPrev}
              onClick={onPrevChapter}
              className="rounded-lg bg-slate-800 px-3 py-1.5 text-xs font-medium hover:bg-slate-700 disabled:cursor-not-allowed disabled:opacity-40"
              title="快捷键: ←"
            >
              上一话
            </button>
            <button
              type="button"
              disabled={!hasNext}
              onClick={onNextChapter}
              className="rounded-lg bg-slate-800 px-3 py-1.5 text-xs font-medium hover:bg-slate-700 disabled:cursor-not-allowed disabled:opacity-40"
              title="快捷键: →"
            >
              下一话
            </button>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {/* Version Toggle */}
            <button
              type="button"
              onClick={onToggleOriginal}
              className={`rounded-lg px-3 py-1.5 text-xs font-medium transition ${
                showOriginal
                  ? 'bg-amber-600 text-white hover:bg-amber-500'
                  : 'bg-sky-600 text-white hover:bg-sky-500'
              }`}
              title="快捷键: O"
            >
              {showOriginal ? '当前: 原图版 (O)' : '当前: 彩译版 (O)'}
            </button>

            {/* Width Switcher */}
            <div className="flex overflow-hidden rounded-lg border border-slate-700 text-xs">
              {(
                [
                  ['narrow', '窄'],
                  ['medium', '中'],
                  ['wide', '宽'],
                ] as const
              ).map(([w, label]) => (
                <button
                  key={w}
                  type="button"
                  onClick={() => onChangeWidth(w)}
                  className={`px-2.5 py-1.5 ${
                    readerWidth === w
                      ? 'bg-sky-600 text-white'
                      : 'bg-slate-800 text-slate-300 hover:bg-slate-700'
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>

            {/* Theme Switcher */}
            <div className="flex overflow-hidden rounded-lg border border-slate-700 text-xs">
              <button
                type="button"
                onClick={() => onChangeTheme('dark')}
                className={`px-2.5 py-1.5 ${
                  readerTheme === 'dark'
                    ? 'bg-sky-600 text-white'
                    : 'bg-slate-800 text-slate-300 hover:bg-slate-700'
                }`}
              >
                深色
              </button>
              <button
                type="button"
                onClick={() => onChangeTheme('eyecare')}
                className={`px-2.5 py-1.5 ${
                  readerTheme === 'eyecare'
                    ? 'bg-sky-600 text-white'
                    : 'bg-slate-800 text-slate-300 hover:bg-slate-700'
                }`}
              >
                护眼
              </button>
            </div>
          </div>
        </div>
      </footer>
    </>
  );
};
