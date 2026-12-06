import React, { useCallback, useEffect, useState } from 'react';

/** One row of /api/sites (AdapterRegistry.list_adapters()). */
interface SiteRow {
  id: string;
  name: string;
  search?: boolean;
  match?: boolean;
}

interface SearchHit {
  title: string;
  url: string;
  snippet?: string;
  is_disambiguation?: boolean;
  versions?: SearchHit[];
}

interface MatchHit {
  id: string;
  name: string;
  url: string;
  type: string;
  details?: string;
}

export interface SearchPanelProps {
  /** Server origin; '' means same origin (default). */
  baseUrl?: string;
  /** Called when the user picks a result to download. */
  onPick: (url: string) => void;
}

type Mode = 'search' | 'match';

const inputStyle: React.CSSProperties = {
  padding: '6px 10px',
  background: 'var(--bdm-bg)',
  color: 'var(--bdm-text)',
  border: '1px solid var(--bdm-card-border)',
  borderRadius: 'var(--bdm-border-radius)',
  fontSize: 'var(--bdm-font-size)',
  fontFamily: 'var(--bdm-font-family)',
};

const dim: React.CSSProperties = {
  fontSize: 'var(--bdm-font-size-sm)',
  color: 'var(--bdm-text-dim)',
};

/**
 * Search a site's catalog (`bookget search`) or match an exact title +
 * authors (`bookget match`), then hand a result URL to the download form.
 * Talks to /api/sites, /api/search and /api/match directly, so it works
 * only against the bookget HTTP server, not inside the VS Code webview.
 */
export const SearchPanel: React.FC<SearchPanelProps> = ({ baseUrl = '', onPick }) => {
  const [sites, setSites] = useState<SiteRow[]>([]);
  const [mode, setMode] = useState<Mode>('search');
  const [site, setSite] = useState('');
  const [query, setQuery] = useState('');
  const [authors, setAuthors] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [searchHits, setSearchHits] = useState<SearchHit[] | null>(null);
  const [matchHits, setMatchHits] = useState<MatchHit[] | null>(null);

  useEffect(() => {
    let cancelled = false;
    fetch(`${baseUrl}/api/sites`)
      .then((r) => (r.ok ? r.json() : []))
      .then((rows: SiteRow[]) => {
        if (!cancelled) setSites(rows.filter((s) => s.search || s.match));
      })
      .catch(() => { /* leave empty; the select shows a hint */ });
    return () => { cancelled = true; };
  }, [baseUrl]);

  const available = sites.filter((s) => (mode === 'search' ? s.search : s.match));

  // Keep the selected site valid when switching modes.
  useEffect(() => {
    if (available.length && !available.some((s) => s.id === site)) {
      setSite(available[0].id);
    }
  }, [available, site]);

  const run = useCallback(async () => {
    if (!site || !query.trim()) return;
    setLoading(true);
    setError(null);
    setSearchHits(null);
    setMatchHits(null);
    try {
      const params = new URLSearchParams({ site });
      let path: string;
      if (mode === 'search') {
        params.set('q', query.trim());
        params.set('limit', '20');
        path = '/api/search';
      } else {
        params.set('title', query.trim());
        if (authors.trim()) params.set('authors', authors.trim());
        path = '/api/match';
      }
      const r = await fetch(`${baseUrl}${path}?${params.toString()}`);
      const data = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
      if (mode === 'search') setSearchHits(data.results ?? []);
      else setMatchHits(data.results ?? []);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [baseUrl, site, query, authors, mode]);

  const renderHit = (hit: SearchHit, depth = 0): React.ReactNode => (
    <div key={`${hit.url}-${depth}`} style={{ marginLeft: depth * 16, padding: '6px 0',
      borderBottom: depth === 0 ? '1px solid var(--bdm-card-border)' : undefined }}>
      <div style={{ display: 'flex', gap: 8, alignItems: 'baseline' }}>
        <span style={{ flex: 1 }}>{hit.title}</span>
        {hit.url && !hit.is_disambiguation && (
          <button className="bdm-btn secondary" onClick={() => onPick(hit.url)}>下载这本</button>
        )}
      </div>
      {hit.snippet && <div style={dim}>{hit.snippet}</div>}
      {hit.url && <div style={{ ...dim, wordBreak: 'break-all' }}>{hit.url}</div>}
      {hit.versions?.map((v) => renderHit(v, depth + 1))}
    </div>
  );

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8, padding: 8 }}>
      <div style={{ display: 'flex', gap: 8 }}>
        <button className={`bdm-btn${mode === 'search' ? '' : ' secondary'}`}
          onClick={() => setMode('search')}>关键词搜索</button>
        <button className={`bdm-btn${mode === 'match' ? '' : ' secondary'}`}
          onClick={() => setMode('match')}>书名 + 作者匹配</button>
      </div>

      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
        <select value={site} onChange={(e) => setSite(e.target.value)} style={inputStyle}>
          {available.length === 0 && <option value="">（无可用站点）</option>}
          {available.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
        </select>
        <input type="text" value={query} onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter') run(); }}
          placeholder={mode === 'search' ? '关键词，如 周易' : '书名，如 周易'}
          style={{ ...inputStyle, flex: 1, minWidth: 160 }} />
        {mode === 'match' && (
          <input type="text" value={authors} onChange={(e) => setAuthors(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter') run(); }}
            placeholder="作者（可选，多个用逗号分隔）"
            style={{ ...inputStyle, width: 200 }} />
        )}
        <button className="bdm-btn" onClick={run} disabled={loading || !site || !query.trim()}>
          {loading ? '查询中...' : mode === 'search' ? '搜索' : '匹配'}
        </button>
      </div>

      {site === 'shidianguji' && (
        <div style={dim}>识典古籍的搜索要启动浏览器，可能需要十几秒。</div>
      )}
      {error && <div style={{ ...dim, color: 'var(--bdm-error)' }}>{error}</div>}

      {searchHits && (searchHits.length === 0
        ? <div style={dim}>没有结果。</div>
        : <div>{searchHits.map((h) => renderHit(h))}</div>)}

      {matchHits && (matchHits.length === 0
        ? <div style={dim}>没有匹配的书目。</div>
        : <div>{matchHits.map((m) => (
            <div key={`${m.id}-${m.url}`} style={{ padding: '6px 0',
              borderBottom: '1px solid var(--bdm-card-border)' }}>
              <div style={{ display: 'flex', gap: 8, alignItems: 'baseline' }}>
                <span style={{ flex: 1 }}>{m.name}</span>
                <span style={dim}>{m.type}</span>
                <button className="bdm-btn secondary" onClick={() => onPick(m.url)}>下载这本</button>
              </div>
              {m.details && <div style={dim}>{m.details}</div>}
              <div style={{ ...dim, wordBreak: 'break-all' }}>{m.url}</div>
            </div>
          ))}</div>)}
    </div>
  );
};
