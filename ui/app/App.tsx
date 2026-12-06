import React from 'react';
import { DownloadDashboard } from '../src/components/DownloadDashboard';
import { SearchPanel } from '../src/components/SearchPanel';
import { HttpTransport } from '../src/transport/http-transport';
import { MockTransport } from './mock-transport';
import '../src/styles/components.css';

// Use ?mock=1 in URL to use MockTransport (local dev without server)
// Otherwise connects to the bookget server (same origin in production, or via Vite proxy in dev)
const useMock = new URLSearchParams(location.search).has('mock');
const transport = useMock ? new MockTransport() : new HttpTransport('');

export const App: React.FC = () => {
  // Ask the server where it will actually write files. Showing the literal
  // "./downloads" left users unable to find their downloads, because it
  // resolves against the server process's working directory (for a
  // double-clicked exe that's wherever Explorer started it).
  const [outputDir, setOutputDir] = React.useState<string | null>(null);
  const [tab, setTab] = React.useState<'download' | 'search'>('download');
  const [presetUrl, setPresetUrl] = React.useState<{ url: string; key: number } | undefined>();

  const pickFromSearch = React.useCallback((url: string) => {
    setPresetUrl({ url, key: Date.now() });
    setTab('download');
  }, []);

  React.useEffect(() => {
    if (useMock) {
      setOutputDir('./downloads');
      return;
    }
    let cancelled = false;
    fetch('/api/config')
      .then((r) => (r.ok ? r.json() : null))
      .then((cfg) => {
        if (!cancelled && cfg?.defaultOutputDir) setOutputDir(cfg.defaultOutputDir);
      })
      .catch(() => {
        /* fall back below */
      });
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <div style={{
      minHeight: '100vh',
      background: 'var(--bdm-bg)',
      color: 'var(--bdm-text)',
      fontFamily: 'var(--bdm-font-family)',
    }}>
      {/* Header */}
      <div style={{
        padding: '12px 24px',
        borderBottom: '1px solid var(--bdm-card-border)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
      }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <span style={{ fontSize: 20 }}>📚</span>
          <span style={{ fontSize: 16, fontWeight: 600 }}>Bookget</span>
          <span style={{ fontSize: 12, color: 'var(--bdm-text-dim)', marginLeft: 4 }}>古籍资源下载</span>
        </div>
        <div style={{ fontSize: 12, color: 'var(--bdm-text-dim)' }}>
          {useMock ? '🟡 Mock 模式' : '🟢 已连接 bookget server'}
        </div>
      </div>

      {/* Main content */}
      <div style={{ maxWidth: 900, margin: '0 auto', padding: '24px 16px' }}>
        <div style={{ display: 'flex', gap: 8, marginBottom: 12 }}>
          <button className={`bdm-btn${tab === 'download' ? '' : ' secondary'}`}
            onClick={() => setTab('download')}>下载</button>
          <button className={`bdm-btn${tab === 'search' ? '' : ' secondary'}`}
            onClick={() => setTab('search')} disabled={useMock}
            title={useMock ? 'Mock 模式下不可用' : undefined}>搜索书目</button>
        </div>
        {/* Keep both mounted so switching tabs keeps their state. */}
        <div style={{ display: tab === 'search' ? 'block' : 'none' }}>
          {!useMock && <SearchPanel onPick={pickFromSearch} />}
        </div>
        <div style={{ display: tab === 'download' ? 'block' : 'none' }}>
          {outputDir === null ? (
            <div style={{ fontSize: 13, color: 'var(--bdm-text-dim)' }}>加载中…</div>
          ) : (
            <DownloadDashboard
              transport={transport}
              showUrlInput={true}
              defaultOutputDir={outputDir}
              presetUrl={presetUrl}
            />
          )}
        </div>
      </div>
    </div>
  );
};
