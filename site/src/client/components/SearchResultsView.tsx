import React, { useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { publicText, tableLabel } from '../../server/catalog';
import { LAYER_LABELS, safeQuestionPath, TOPICS, type LayerKey } from '../../server/topics';
import type { SearchResponse } from '../../server/types';
import {
  EAVS_EXACT_KEY_TABLES, EAVS_ROW_SEARCH_TABLES, MAX_PAGE,
  type DdkGraphNeighbor, type DdkGraphNeighborsResult, type DdkLiveSearchPayload,
  type DdkResolveResult, type DdkRowSearchResult, type DdkSearchRowHit,
} from '../../server/ddk-search-client';
import { api } from '../api';
import { extractVoteTargetId, trackAction, trackResultClick, type VoteResultKind } from '../telemetry';
import { fetchJson } from '../transport';
import { FindingCard } from './UiPrimitives';

function safeHttpUrl(raw: string | null | undefined): string | null {
  if (!raw) return null;
  try {
    const parsed = new URL(raw);
    if ((parsed.protocol !== 'https:' && parsed.protocol !== 'http:') || parsed.username || parsed.password) {
      return null;
    }
    return parsed.href;
  } catch {
    return null;
  }
}

/** Pure view of grouped search results, shared by SearchPage and SSR tests. */
export function SearchResultsView({
  data,
  searchId,
  searchLatencyMs,
}: {
  data: SearchResponse;
  searchId?: string;
  searchLatencyMs?: number;
}) {
  const shownAt = useMemo(() => (typeof performance !== 'undefined' ? performance.now() : 0), [data, searchId]);
  const emitClick = (result_kind: VoteResultKind, rank: number, item_id: string) => {
    const dwellMs =
      typeof performance !== 'undefined' && shownAt > 0
        ? Math.max(0, Math.round(performance.now() - shownAt))
        : searchLatencyMs;
    trackResultClick({
      surface: 'search',
      route_template: '/search',
      search_id: searchId,
      rank,
      result_kind,
      item_id,
      engine_path: result_kind === 'live_record' ? 'ddk-search' : 'static-index',
      latency_ms: dwellMs,
    });
  };
  const bestItemId = data.bestMatch ? extractVoteTargetId(data.bestMatch.to) : '';
  const ownVoteHref = safeHttpUrl(data.ownVote?.href);

  return (
    <>
      {data.spelling && (
        <div role="status" className="text-[16px] text-[var(--ink-soft)]">
          Showing results for <strong className="text-[var(--ink)]">{data.spelling.used}</strong>. Nothing here matched{' '}
          {data.spelling.wrong.map((w) => `“${w}”`).join(' or ')}.
        </div>
      )}

      {data.jargonNote && (
        <div className="bg-[var(--blue-soft)] border border-[#93c5fd] rounded-[6px] p-4 text-[14px] text-[var(--blue-deep)]">
          {data.jargonNote}
        </div>
      )}

      {data.ownVote && (
        <div className="dd-card px-4 py-2 text-[15px] text-[var(--ink-soft)]">
          This site has records of past elections. To register, find your polling place or check on your ballot, ask your election office.
          {ownVoteHref && (
            <>
              {' '}
              <a href={ownVoteHref} target="_blank" rel="noopener noreferrer" className="inline-flex items-center min-h-[44px] text-[var(--blue)] underline">
                {data.ownVote.label} ↗
              </a>
            </>
          )}
        </div>
      )}

      {data.bestMatch && (
        <section aria-label="Best match" className="night-band rounded-[8px] p-6">
          <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
            <span className="eyebrow text-[var(--orange-on-night)]">
              Best match · {data.bestMatch.kind}
            </span>
            {data.bestMatch.badge && (
              <span className="font-mono-data text-[12px] text-[var(--on-night-muted)]">
                {data.bestMatch.badge}
              </span>
            )}
          </div>
          <h2 className="font-serif text-[28px] font-semibold m-0 mb-2">
            <Link
              to={data.bestMatch.to}
              onClick={() => emitClick('best', 1, bestItemId)}
              className="text-[var(--on-night)] no-underline hover:underline"
            >
              {data.bestMatch.title}
            </Link>
          </h2>
          <p className="text-[15px] text-[var(--on-night-muted)] m-0 mb-4">
            {data.bestMatch.subtitle}
          </p>
          <Link
            to={data.bestMatch.to}
            onClick={() => emitClick('best', 1, bestItemId)}
            className="dd-btn dd-btn-dark-outline"
          >
            Open {data.bestMatch.title}
          </Link>
        </section>
      )}

      {data.query && data.totalCount === 0 && !(data.liveRows?.rows.length) && (
        <div className="dd-card p-6">
          <p className="m-0 text-[16px] text-[var(--ink-soft)]">
            Nothing matched “{data.query}”. Try a county or state name, a city's ZIP code, or one of the topics on this site:
          </p>
          <ul className="list-none m-0 mt-2 p-0 flex flex-wrap gap-x-5">
            {TOPICS.map((t) => (
              <li key={t.slug}>
                <Link to={`/topics/${t.slug}`} className="inline-flex items-center min-h-[44px] text-[15px] text-[var(--blue)] underline">
                  {t.name}
                </Link>
              </li>
            ))}
          </ul>
        </div>
      )}

      {data.liveRows && data.liveRows.rows.length > 0 && (
        <MatchingRecords key={data.query} query={data.query} initial={data.liveRows} onRowClick={emitClick} />
      )}

      {data.groups.places.length > 0 && (
        <section aria-labelledby="res-places">
          <h2 id="res-places" className="font-serif text-[24px] font-semibold m-0 mb-3">
            Places ({data.groups.places.length})
          </h2>
          {data.placesNote && <p className="text-[15px] text-[var(--ink-soft)] mt-0 mb-3">{data.placesNote}</p>}
          <div className="tile-grid-responsive">
            {data.groups.places.map((p, idx) => (
              <Link
                key={p.to}
                to={p.to}
                onClick={() => emitClick('place', idx + 1, extractVoteTargetId(p.to))}
                className="dd-card p-4 no-underline hover:border-[var(--ink)] transition-colors"
              >
                <div className="eyebrow mb-1">{p.badge}</div>
                <div className="font-serif text-[19px] font-semibold text-[var(--ink)]">{p.title}</div>
                <div className="text-[13px] text-[var(--ink-muted)] mt-1">{p.subtitle}</div>
              </Link>
            ))}
          </div>
        </section>
      )}

      {data.wordsNote && (
        <div className="dd-card p-4">
          <p className="m-0 text-[15px] text-[var(--ink-soft)]">{data.wordsNote}</p>
        </div>
      )}

      {(data.groups.answers ?? []).length > 0 && (
        <section aria-labelledby="res-answers">
          <h2 id="res-answers" className="font-serif text-[24px] font-semibold m-0 mb-3">
            On the site's pages ({(data.groups.answers ?? []).length})
          </h2>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            {(data.groups.answers ?? []).map((a, idx) => (
              <Link
                key={`${a.to} ${a.title}`}
                to={a.to}
                onClick={() => emitClick('answer', idx + 1, extractVoteTargetId(a.to))}
                className="dd-card p-4 no-underline hover:border-[var(--ink)] transition-colors"
              >
                <div className="eyebrow mb-1">{a.from}</div>
                <div className="font-serif text-[20px] font-semibold text-[var(--ink)] mb-1">{a.title}</div>
                {a.text && <p className="text-[14px] text-[var(--ink-soft)] m-0 line-clamp-2">{a.text}</p>}
              </Link>
            ))}
          </div>
        </section>
      )}

      {(data.groups.topics ?? []).length > 0 && (
        <section aria-labelledby="res-topics">
          <h2 id="res-topics" className="font-serif text-[24px] font-semibold m-0 mb-3">
            Topics ({(data.groups.topics ?? []).length})
          </h2>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            {(data.groups.topics ?? []).map((t, idx) => (
              <Link
                key={t.slug}
                to={t.to}
                onClick={() => emitClick('topic', idx + 1, t.slug)}
                className="dd-card p-4 no-underline hover:border-[var(--ink)] transition-colors"
              >
                <div className="eyebrow mb-1">{t.name}</div>
                <div className="font-serif text-[20px] font-semibold text-[var(--ink)] mb-1">
                  {t.title}
                </div>
                <p className="text-[14px] text-[var(--ink-soft)] m-0">{t.shortDesc}</p>
              </Link>
            ))}
          </div>
        </section>
      )}

      {data.groups.findings.length > 0 && (
        <section aria-labelledby="res-findings">
          <h2 id="res-findings" className="font-serif text-[24px] font-semibold m-0 mb-3">
            Findings ({data.groups.findings.length})
          </h2>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            {data.groups.findings.map((f, idx) => (
              <FindingCard key={f.id} finding={f} onOpen={() => emitClick('finding', idx + 1, f.id)} />
            ))}
          </div>
        </section>
      )}

      {(() => {
        const visibleQuestions = data.groups.questions.flatMap((q) => {
          const to = safeQuestionPath(q.slug);
          return to ? [{ q, to }] : [];
        });
        return visibleQuestions.length > 0 ? (
          <section aria-labelledby="res-questions">
            <h2 id="res-questions" className="font-serif text-[24px] font-semibold m-0 mb-3">
              Questions ({visibleQuestions.length})
            </h2>
            <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
              {visibleQuestions.map(({ q, to }, idx) => (
                <Link
                  key={q.slug}
                  to={to}
                  onClick={() => emitClick('question', idx + 1, q.slug)}
                  className="dd-card p-4 no-underline hover:border-[var(--ink)]"
                >
                  <div className="font-serif text-[20px] font-semibold text-[var(--ink)] mb-1">
                    {q.title}
                  </div>
                  <p className="text-[14px] text-[var(--ink-soft)] m-0">{q.shortDesc}</p>
                </Link>
              ))}
            </div>
          </section>
        ) : null;
      })()}

      {data.groups.measures.length > 0 && (
        <section aria-labelledby="res-measures">
          <h2 id="res-measures" className="font-serif text-[24px] font-semibold m-0 mb-3">
            Measures ({data.groups.measures.length})
          </h2>
          <div className="space-y-2.5">
            {data.groups.measures.map((m, idx) => (
              <Link
                key={m.key}
                to={m.to}
                onClick={() => emitClick('measure', idx + 1, m.key)}
                className="dd-card p-4 no-underline hover:border-[var(--ink)] flex flex-wrap justify-between gap-2"
              >
                <div>
                  <div className="font-semibold text-[15px] text-[var(--ink)]">{m.title}</div>
                  <div className="text-[13px] text-[var(--ink-soft)]">{m.subtitle}</div>
                </div>
                <span className="font-mono-data text-[12px] text-[var(--ink-muted)]">
                  {m.officialCode}
                </span>
              </Link>
            ))}
          </div>
        </section>
      )}

      {data.groups.datasets.length > 0 && (
        <section aria-labelledby="res-datasets">
          <h2 id="res-datasets" className="font-serif text-[24px] font-semibold m-0 mb-3">
            Data tables ({data.groups.datasets.length})
          </h2>
          <div className="space-y-2.5">
            {data.groups.datasets.map((d, idx) => (
              <Link
                key={d.alias}
                to={`/data/${d.alias}`}
                onClick={() => emitClick('dataset', idx + 1, d.alias)}
                className="dd-card p-4 no-underline hover:border-[var(--ink)] flex flex-col sm:flex-row sm:items-start justify-between gap-2"
              >
                <div className="min-w-0">
                  <div className="font-semibold text-[15px] text-[var(--blue)]">{d.title}</div>
                  {d.description && (
                    <div className="text-[13px] text-[var(--ink-soft)] mt-0.5 line-clamp-2">
                      {d.description}
                    </div>
                  )}
                </div>
                <div className="font-mono-data text-[12px] text-[var(--ink-muted)] shrink-0 sm:text-right">
                  <div className="text-[var(--ink-soft)]">
                    {LAYER_LABELS[d.layer as LayerKey]?.name ?? d.layer}
                  </div>
                  <div>{d.rows.toLocaleString('en-US')} rows</div>
                  <div className="break-all">{d.alias}</div>
                </div>
              </Link>
            ))}
          </div>
        </section>
      )}

    </>
  );
}

async function neighborLabel({ target, edgeState }: DdkGraphNeighbor): Promise<string> {
  const policy = EAVS_EXACT_KEY_TABLES[target.dataset];
  if (target.external || edgeState.conflict || edgeState.quarantined || !policy?.labelField || target.key.length !== 1) return '';
  const key = String(target.key[0]);
  const q = new URLSearchParams({ dataset: target.dataset, indexName: policy.indexNames[0]!, key, limit: '1' });
  const result = await fetchJson<DdkResolveResult>(`/api/ddk/resolve?${q}`).catch(() => null);
  const match = result?.matches[0];
  if (!result?.ok || result.more || result.matches.length !== 1 || !match || match.ambiguous ||
      match.matchedKey.length !== 1 || String(match.matchedKey[0]) !== key) return '';
  const label = match.payload[policy.labelField];
  return typeof label === 'string' ? publicText(label) : '';
}

function RelatedRecords({ row, names }: { row: DdkSearchRowHit; names: Map<string, string> }) {
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<DdkGraphNeighborsResult | null>(null);
  const [labels, setLabels] = useState<string[]>([]);
  const [failed, setFailed] = useState(false);

  async function load() {
    if (loading || result) return;
    setLoading(true);
    setFailed(false);
    const q = new URLSearchParams({ dataset: row.dataset, direction: 'both', currentOnly: 'true', limit: '5' });
    for (const part of row.key) q.append('key', String(part));
    try {
      const reply = await fetchJson<DdkGraphNeighborsResult>(`/api/ddk/graph?${q}`);
      if (!reply.ok) return setFailed(true);
      setResult(reply);
      setLabels(await Promise.all(reply.neighbors.map(neighborLabel)));
    } catch {
      setFailed(true);
    } finally {
      setLoading(false);
    }
  }

  return (
    <details
      onToggle={(e) => {
        if (e.currentTarget.open) {
          trackAction({
            surface: 'search',
            route_template: '/search',
            action_name: 'open_drawer',
            item_id: row.dataset,
          });
          void load();
        }
      }}
    >
      <summary className="cursor-pointer min-h-[44px] py-3 text-[14px] text-[var(--blue)]">Related records</summary>
      <div className="text-[14px]" role="status">
        {loading && !result && 'Looking for related records…'}
        {failed && 'Related records are unavailable. Close and reopen to try again.'}
        {result && result.neighbors.length === 0 && !result.degraded && 'No current links found.'}
        {result?.degraded && 'Some related records may be missing.'}
        {result?.more && ' Showing up to five current links.'}
      </div>
      {result && result.neighbors.length > 0 && (
        <ul className="m-0 pl-5 text-[14px]">
          {result.neighbors.map(({ target, edgeState }, i) => {
            const name = names.get(target.dataset);
            const local = name && !target.external && !edgeState.quarantined;
            return (
              <li key={i}>
                {edgeState.quarantined ? 'Link withheld for review' : (
                  <>
                    {labels[i] && <span>{labels[i]} · </span>}
                    {local ? (
                      <Link to={`/data/${encodeURIComponent(target.dataset)}`} className="inline-flex items-center min-h-[44px] min-w-11 max-w-full text-[var(--blue)] underline">
                        {name}
                      </Link>
                    ) : tableLabel(target.dataset)}
                    {target.external && ' (another catalog)'}
                    {edgeState.conflict && ' (conflicting records)'}
                  </>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </details>
  );
}

function MatchingRecords({
  query,
  initial,
  onRowClick,
}: {
  query: string;
  initial: DdkLiveSearchPayload;
  onRowClick: (kind: VoteResultKind, rank: number, itemId: string) => void;
}) {
  const [names, setNames] = useState(new Map<string, string>());
  const [dataset, setDataset] = useState('');
  const [page, setPage] = useState(1);
  const [records, setRecords] = useState(initial);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);

  // Use published names for every searchable table, even those with no hits on the first page.
  function loadNames() {
    if (names.size) return;
    api.getDataLibrary().then(
      ({ tables }) => setNames(new Map(tables.map((t) => [t.alias, publicText(t.name)]))),
      () => { /* The first page and filter still work without the library. */ },
    );
  }

  async function show(table: string, nextPage: number) {
    setFailed(false);
    setLoading(true);
    try {
      const q = new URLSearchParams({ q: query, page: String(nextPage) });
      if (table) q.set('dataset', table);
      const next = !table && nextPage === 1 ? initial : await fetchJson<DdkRowSearchResult>(`/api/ddk/search?${q}`);
      if ('ok' in next && !next.ok) return setFailed(true);
      setRecords(next);
      setPage(nextPage);
      setDataset(table);
    } catch {
      setFailed(true);
    } finally {
      setLoading(false);
    }
  }

  const pageSize = Math.max(initial.rows.length, 1);

  return (
    <details
      className="dd-card p-4 [overflow-wrap:anywhere]"
      onToggle={(e) => {
        if (e.currentTarget.open) {
          trackAction({
            surface: 'search',
            route_template: '/search',
            action_name: 'open_drawer',
            item_id: 'matching_records',
            result_count: records.rows.length,
          });
          loadNames();
        }
      }}
    >
      <summary className="cursor-pointer min-h-[44px] py-2 font-serif text-[22px] font-semibold">
        Matching records {page === 1 ? `(${records.rows.length}${records.more ? '+' : ''})` : `(page ${page})`}
      </summary>
      <label className="flex flex-wrap items-center gap-2 my-3 text-[15px] font-medium">
        Filter by table
        <select className="dd-input min-h-[44px] min-w-0 max-w-full" value={dataset} disabled={loading}
          onChange={(e) => {
            const nextTable = e.target.value;
            trackAction({
              surface: 'search',
              route_template: '/search',
              action_name: 'filter_change',
              item_id: nextTable || 'all',
              filters: `dataset=${nextTable || 'all'}`,
            });
            void show(nextTable, 1);
          }}>
          <option value="">All tables</option>
          {Object.keys(EAVS_ROW_SEARCH_TABLES).map((alias) => (
            <option key={alias} value={alias}>{names.get(alias) || tableLabel(alias)}</option>
          ))}
        </select>
      </label>
      <div role="status" className="text-[14px] text-[var(--ink-soft)]">
        {loading ? 'Loading records…' : failed ? 'Records could not be updated. The previous results are still here.' :
          records.rows.length === 0 ? 'No matching records on this page.' : `Page ${page}`}
        {records.degraded && ' Some records may be missing.'}
      </div>
      <ul className="list-none m-0 p-0 divide-y divide-[var(--line)]" aria-busy={loading}>
        {records.rows.map((row, idx) => {
          const safeLink = safeHttpUrl(row.link);
          const snippet = publicText(row.snippet).split('\n')
            .filter((line) => line !== row.title && !row.key.includes(line)).join(' ');
          const name = names.get(row.dataset) || tableLabel(row.dataset);
          const rank = (page - 1) * pageSize + idx + 1;
          return (
            <li key={JSON.stringify([row.dataset, row.key])} className="pt-3">
              <div className="text-[13px] text-[var(--ink-muted)]">
                {name}{row.date && ` · ${publicText(row.date)}`}
              </div>
              <Link to={`/data/${encodeURIComponent(row.dataset)}`}
                onClick={() => onRowClick('live_record', rank, row.dataset)}
                className="inline-flex items-center min-h-[44px] min-w-11 max-w-full font-semibold text-[16px] text-[var(--blue)] hover:underline">
                {publicText(row.title).replaceAll('_', ' ') || name}
              </Link>
              {snippet && <p className="m-0 text-[14px] text-[var(--ink-soft)] line-clamp-2">{snippet}</p>}
              <div className="flex flex-wrap gap-x-5 items-start">
                {safeLink && (
                  <a href={safeLink} target="_blank" rel="noopener noreferrer"
                    onClick={() => onRowClick('live_record', rank, row.dataset)}
                    className="inline-flex items-center min-h-[44px] text-[14px] text-[var(--blue)] underline">
                    Source record ↗
                  </a>
                )}
                <RelatedRecords row={row} names={names} />
              </div>
            </li>
          );
        })}
      </ul>
      {(page > 1 || records.more) && (
        <div className="flex flex-wrap gap-2 mt-3">
          <button type="button" className="dd-btn dd-btn-secondary min-h-[44px]" disabled={loading || page === 1}
            onClick={() => void show(dataset, page - 1)}>Previous</button>
          <button type="button" className="dd-btn dd-btn-secondary min-h-[44px]" disabled={loading || !records.more || page >= MAX_PAGE}
            onClick={() => void show(dataset, page + 1)}>Next</button>
        </div>
      )}
    </details>
  );
}
