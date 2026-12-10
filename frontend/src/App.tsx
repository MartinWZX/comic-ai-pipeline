import React, { useCallback, useEffect, useState } from 'react';
import { Bookshelf } from './pages/Bookshelf';
import { Manage } from './pages/Manage';
import { Reader } from './pages/Reader';

type RouteState =
  | { view: 'bookshelf' }
  | { view: 'manage' }
  | { view: 'reader'; slug: string; chapterCode: string; initialPage?: number };

function parseLocation(): RouteState {
  const path = window.location.pathname;
  if (path === '/manage' || path === '/manage/') {
    return { view: 'manage' };
  }
  const match = path.match(/^\/comic\/([^/]+)\/chapter\/([^/]+)\/?$/);
  if (match) {
    const slug = decodeURIComponent(match[1]);
    const chapterCode = decodeURIComponent(match[2]);
    const hashMatch = window.location.hash.match(/^#page-(\d+)$/);
    const initialPage = hashMatch ? parseInt(hashMatch[1], 10) : undefined;
    return { view: 'reader', slug, chapterCode, initialPage };
  }
  return { view: 'bookshelf' };
}

export const App: React.FC = () => {
  const [route, setRoute] = useState<RouteState>(() => parseLocation());

  useEffect(() => {
    const onPopState = () => setRoute(parseLocation());
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, []);

  const navigateBookshelf = useCallback(() => {
    window.history.pushState({}, '', '/');
    setRoute({ view: 'bookshelf' });
  }, []);

  const navigateManage = useCallback(() => {
    window.history.pushState({}, '', '/manage');
    setRoute({ view: 'manage' });
  }, []);

  const navigateReader = useCallback((slug: string, chapterCode: string, pageIndex?: number) => {
    const hash = pageIndex && pageIndex > 1 ? `#page-${pageIndex}` : '';
    const url = `/comic/${encodeURIComponent(slug)}/chapter/${encodeURIComponent(chapterCode)}${hash}`;
    window.history.pushState({}, '', url);
    setRoute({ view: 'reader', slug, chapterCode, initialPage: pageIndex });
  }, []);

  if (route.view === 'manage') {
    return <Manage onBack={navigateBookshelf} />;
  }

  if (route.view === 'reader') {
    return (
      <Reader
        slug={route.slug}
        chapterCode={route.chapterCode}
        initialPage={route.initialPage}
        onBack={navigateBookshelf}
        onNavigateChapter={(nextCh) => navigateReader(route.slug, nextCh)}
      />
    );
  }

  return <Bookshelf onOpenReader={navigateReader} onOpenManage={navigateManage} />;
};

export default App;
