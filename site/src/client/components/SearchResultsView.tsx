import React from 'react';
import { Link } from 'react-router-dom';
import { LAYER_LABELS, safeQuestionPath, type LayerKey } from '../../server/topics';
import type { SearchResponse } from '../../server/types';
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
export function SearchResultsView({ data }: { data: SearchResponse }) {
  return (
    <>
      {data.jargonNote && (
        <div className="bg-[var(--blue-soft)] border border-[#93c5fd] rounded-[6px] p-4 text-[14px] text-[var(--blue-deep)]">
          {data.jargonNote}
        </div>
      )}

      {data.bestMatch && (
        <section aria-label="Best match" className="night-band rounded-[8px] p-6">
          <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
            <span className="eyebrow text-[var(--orange-on-night)]">
              Best match · {data.bestMatch.kind}
            </span>
            <span className="font-mono-data text-[12px] text-[var(--on-night-muted)]">
              {data.bestMatch.badge}
            </span>
          </div>
          <h2 className="font-serif text-[28px] font-semibold m-0 mb-2">
            <Link to={data.bestMatch.to} className="text-[var(--on-night)] no-underline hover:underline">
              {data.bestMatch.title}
            </Link>
          </h2>
          <p className="text-[15px] text-[var(--on-night-muted)] m-0 mb-4">
            {data.bestMatch.subtitle}
          </p>
          <Link to={data.bestMatch.to} className="dd-btn dd-btn-dark-outline">
            Open {data.bestMatch.title}
          </Link>
        </section>
      )}

      {data.query && data.totalCount === 0 && !(data.liveRows?.rows.length) && (
        <div className="dd-card p-6">
          <p className="m-0 text-[16px] text-[var(--ink-soft)]">
            Nothing matched “{data.query}”. Try a county or state name, or one word such as{' '}
            <em>mail</em> or <em>removed</em>.
          </p>
        </div>
      )}

      {data.groups.places.length > 0 && (
        <section aria-labelledby="res-places">
          <h2 id="res-places" className="font-serif text-[24px] font-semibold m-0 mb-3">
            Places ({data.groups.places.length})
          </h2>
          <div className="tile-grid-responsive">
            {data.groups.places.map((p) => (
              <Link
                key={p.to}
                to={p.to}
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

      {(data.groups.topics ?? []).length > 0 && (
        <section aria-labelledby="res-topics">
          <h2 id="res-topics" className="font-serif text-[24px] font-semibold m-0 mb-3">
            Topics ({(data.groups.topics ?? []).length})
          </h2>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            {(data.groups.topics ?? []).map((t) => (
              <Link
                key={t.slug}
                to={t.to}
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
            {data.groups.findings.map((f) => (
              <FindingCard key={f.id} finding={f} />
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
              {visibleQuestions.map(({ q, to }) => (
                <Link
                  key={q.slug}
                  to={to}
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
            {data.groups.measures.map((m) => (
              <Link
                key={m.key}
                to={m.to}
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
            {data.groups.datasets.map((d) => (
              <Link
                key={d.alias}
                to={`/data/${d.alias}`}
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

      {data.liveRows && data.liveRows.rows.length > 0 && (
        <section aria-labelledby="res-live-rows">
          <h2 id="res-live-rows" className="font-serif text-[24px] font-semibold m-0 mb-3">
            Matching records ({data.liveRows.rows.length})
          </h2>
          <div className="space-y-2.5">
            {data.liveRows.rows.map((row) => {
              const safeLink = safeHttpUrl(row.link);
              return (
                <div
                  key={JSON.stringify([row.dataset, row.key])}
                  className="dd-card p-4 flex flex-col sm:flex-row sm:items-start justify-between gap-2"
                >
                  <div className="min-w-0">
                    <Link
                      to={`/data/${encodeURIComponent(row.dataset)}`}
                      className="font-semibold text-[15px] text-[var(--blue)] no-underline hover:underline"
                    >
                      {row.title}
                    </Link>
                    {row.snippet && (
                      <div className="text-[13px] text-[var(--ink-soft)] mt-0.5 line-clamp-2">
                        {row.snippet}
                      </div>
                    )}
                    {safeLink && (
                      <a
                        href={safeLink}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-block text-[12px] text-[var(--blue)] mt-1 underline"
                      >
                        Source record
                      </a>
                    )}
                  </div>
                  <div className="font-mono-data text-[12px] text-[var(--ink-muted)] shrink-0 sm:text-right">
                    <div className="text-[var(--ink-soft)]">{row.dataset}</div>
                    {row.date && <div>{row.date}</div>}
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      )}
    </>
  );
}
