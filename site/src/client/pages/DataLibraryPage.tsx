import React, { useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { api } from '../api';
import type { DataLibraryResponse, TableSummary } from '../../server/types';
import { TableCards } from '../components/DataPanels';
import { ErrorState, LoadingState } from '../components/UiPrimitives';
import { CATALOG_PAGE_URL, usePageTitle } from '../site';
import { useLatest } from '../use-latest';

type SortMode = 'layer' | 'rows' | 'name';

function tableSearchText(t: TableSummary): string {
  return [
    t.name,
    t.alias,
    t.description,
    t.rowMeaning,
    t.geography,
    t.years,
    t.origin,
    ...t.publishers,
    ...t.warnings,
    ...t.topics.map((x) => x.name),
  ]
    .join(' ')
    .toLowerCase();
}

export function DataLibraryPage({ initialData = null }: { initialData?: DataLibraryResponse | null } = {}) {
  const [params, setParams] = useSearchParams();
  const [data, setData] = useState<DataLibraryResponse | null>(initialData);
  const [error, setError] = useState<string | null>(null);
  const latest = useLatest();
  usePageTitle('Data library');

  const load = () => {
    setError(null);
    latest(api.getDataLibrary(), setData, setError);
  };

  useEffect(() => {
    if (!initialData) load();
  }, [initialData]);

  if (error) return <ErrorState message={error} onRetry={load} />;
  if (!data) return <LoadingState message="Loading the data library..." />;

  const layer = params.get('layer') ?? '';
  const topic = params.get('topic') ?? '';
  const themeSlug = params.get('theme') ?? '';
  const sort = (params.get('sort') === 'rows' || params.get('sort') === 'name' ? params.get('sort') : 'layer') as SortMode;
  const text = params.get('q') ?? '';
  const update = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value && !(key === 'sort' && value === 'layer')) next.set(key, value);
    else next.delete(key);
    setParams(next, { replace: true });
  };

  const activeTheme = data.themes.find((t) => t.slug === themeSlug) ?? null;
  const themeAliases = activeTheme ? new Set(activeTheme.aliases) : null;
  const words = text.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const matched = data.tables.filter(
    (t) =>
      (!layer || t.layer === layer) &&
      (!topic || t.topics.some((x) => x.slug === topic)) &&
      (!themeAliases || themeAliases.has(t.alias)) &&
      words.every((w) => tableSearchText(t).includes(w)),
  );
  const visible =
    sort === 'rows'
      ? [...matched].sort((a, b) => b.rows - a.rows || a.name.localeCompare(b.name))
      : sort === 'name'
        ? [...matched].sort((a, b) => a.name.localeCompare(b.name))
        : matched;
  const filtered = Boolean(layer || topic || activeTheme || words.length);

  return (
    <div className="py-10 sm:py-12">
      <div className="dd-container space-y-8">
        <header className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <p className="eyebrow m-0 mb-2">Data library</p>
            <h1 className="font-serif text-[clamp(30px,4vw,42px)] font-semibold m-0">Want the data itself?</h1>
            <p className="text-[17px] text-[var(--ink-soft)] mt-2 mb-0 max-w-[68ch]">
              All {data.tables.length} tables behind this site, free to download. Each one lists its
              source, row count, caveats, and direct links to Parquet files and the DDK viewer.
            </p>
          </div>
          <div className="flex flex-wrap gap-2.5">
            <a href={CATALOG_PAGE_URL} target="_blank" rel="noopener noreferrer" className="dd-btn dd-btn-secondary">
              Open DDK catalog ↗
            </a>
            <Link to="/explore" className="dd-btn dd-btn-secondary">
              Chart and compare
            </Link>
          </div>
        </header>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-4" role="group" aria-label="Filter by how ready the table is">
          {data.layers.map((l) => {
            const active = layer === l.layer;
            return (
              <button
                key={l.layer}
                type="button"
                aria-pressed={active}
                onClick={() => update('layer', active ? '' : l.layer)}
                className={`dd-card p-5 text-left cursor-pointer transition-colors ${
                  active ? '!border-[var(--ink)] outline outline-2 outline-[var(--ink)]' : 'hover:border-[var(--ink)]'
                }`}
              >
                <span className="block font-mono-data text-[13px] text-[var(--ink-muted)]">{l.count} tables</span>
                <span className="block font-serif text-[21px] font-semibold text-[var(--ink)] my-1">{l.name}</span>
                <span className="block text-[15px] text-[var(--ink-soft)]">{l.plain}</span>
              </button>
            );
          })}
        </div>

        {data.themes.length > 0 && (
          <section aria-labelledby="themes-heading" className="space-y-3">
            <div>
              <h2 id="themes-heading" className="font-serif text-[22px] font-semibold m-0">
                Start with a collection
              </h2>
              <p className="text-[14px] text-[var(--ink-soft)] m-0 mt-1">
                Shortcuts to the most-asked-about court, postal, voter-list, machine, budget and reporting tables.
              </p>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3" role="group" aria-label="Filter by curated collection">
              {data.themes.map((theme) => {
                const active = activeTheme?.slug === theme.slug;
                return (
                  <button
                    key={theme.slug}
                    type="button"
                    aria-pressed={active}
                    onClick={() => update('theme', active ? '' : theme.slug)}
                    className={`dd-card p-4 text-left cursor-pointer transition-colors ${
                      active ? '!border-[var(--ink)] outline outline-2 outline-[var(--ink)]' : 'hover:border-[var(--ink)]'
                    }`}
                  >
                    <span className="block font-mono-data text-[12px] text-[var(--ink-muted)]">{theme.count} tables</span>
                    <span className="block font-serif text-[18px] font-semibold text-[var(--ink)] my-0.5">{theme.name}</span>
                    <span className="block text-[14px] text-[var(--ink-soft)]">{theme.description}</span>
                  </button>
                );
              })}
            </div>
          </section>
        )}

        <div className="flex flex-wrap items-end gap-4">
          <div>
            <label htmlFor="data-topic" className="block text-[14px] font-medium text-[var(--ink-soft)] mb-1">
              Topic
            </label>
            <select id="data-topic" value={topic} onChange={(e) => update('topic', e.target.value)} className="dd-select max-w-full">
              <option value="">Every topic</option>
              {data.topics.map((t) => (
                <option key={t.slug} value={t.slug}>
                  {t.name} ({t.count})
                </option>
              ))}
            </select>
          </div>
          <div>
            <label htmlFor="data-sort" className="block text-[14px] font-medium text-[var(--ink-soft)] mb-1">
              Sort
            </label>
            <select id="data-sort" value={sort} onChange={(e) => update('sort', e.target.value)} className="dd-select">
              <option value="layer">Ready-made first</option>
              <option value="rows">Most rows</option>
              <option value="name">Name (A–Z)</option>
            </select>
          </div>
          <div className="flex-1 min-w-[220px] max-w-md">
            <label htmlFor="data-text" className="block text-[14px] font-medium text-[var(--ink-soft)] mb-1">
              Word in name, description, source, or caveat
            </label>
            <input
              id="data-text"
              type="search"
              value={text}
              onChange={(e) => update('q', e.target.value)}
              placeholder="e.g. ERIC, Purcell, USPS, budget, audit"
              className="dd-input w-full"
            />
          </div>
          <p role="status" className="text-[15px] text-[var(--ink-soft)] m-0 pb-2.5">
            {visible.length} of {data.tables.length} tables
            {activeTheme && ` in “${activeTheme.name}”`}
            {filtered && (
              <button
                type="button"
                onClick={() => setParams({}, { replace: true })}
                className="ml-3 bg-transparent border-0 p-0 text-[var(--blue)] underline cursor-pointer"
              >
                Show all
              </button>
            )}
          </p>
        </div>

        {visible.length > 0 ? (
          <TableCards tables={visible} showTopics />
        ) : (
          <p className="dd-card p-6 text-[15px] text-[var(--ink-soft)] m-0">No table matches. Try fewer words or another topic.</p>
        )}

        <p className="font-mono-data text-[12px] text-[var(--ink-muted)] m-0 break-all">Release {data.releaseId}</p>
      </div>
    </div>
  );
}
