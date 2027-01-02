import React, { useState } from 'react';
import { Link } from 'react-router-dom';
import { PlaceText } from './PlaceText';
import { SortableTable } from './SortableTable';
import { TrendChart } from './TrendChart';
import { NewTabLink } from './UiPrimitives';
import type { SortValue } from '../sort';
import type { DataPanel, TableSummary } from '../../server/types';

function PanelBars({ bars }: { bars: NonNullable<DataPanel['bars']> }) {
  const longest = Math.max(...bars.map((b) => b.value), 0);
  return (
    <ul className="list-none m-0 p-0 space-y-3">
      {bars.map((b) => (
        <li key={b.label}>
          <div className="flex justify-between items-baseline gap-3 text-[15px] mb-1">
            {b.to ? (
              <Link to={b.to} className="font-medium text-[var(--blue)] hover:underline">
                {b.label}
              </Link>
            ) : (
              <span className="font-medium text-[var(--ink)]">{b.label}</span>
            )}
            <span className="font-mono-data text-[14px] text-[var(--ink-soft)] shrink-0">{b.formatted}</span>
          </div>
          <div className="h-2.5 rounded bg-[var(--paper-sunk)] overflow-hidden" aria-hidden="true">
            <div
              className="h-full rounded bg-[var(--ink)]"
              style={{ width: `${longest > 0 ? Math.max(1, (b.value / longest) * 100) : 0}%` }}
            />
          </div>
        </li>
      ))}
    </ul>
  );
}

type PanelRow = NonNullable<DataPanel['table']>['rows'][number];

function cellValue(cell: PanelRow[number]): SortValue {
  if (cell.missing) return null;
  return cell.sort === undefined ? cell.text : cell.sort;
}

/** A date stays on one line. A sentence gets room, or on a phone its column would be one word wide and a screen tall. */
const cellClass = (text: string) => (/^\d{4}-\d{2}-\d{2}$/.test(text) ? 'whitespace-nowrap' : text.length > 100 ? 'min-w-[34ch]' : undefined);

const CellText = ({ cell }: { cell: PanelRow[number] }) =>
  cell.href ? <NewTabLink href={cell.href} className="text-[var(--blue)] underline">{cell.text}</NewTabLink> : cell.text;

function PanelTable({ table, label }: { table: NonNullable<DataPanel['table']>; label: string }) {
  return (
    <div className="table-scroll" tabIndex={0} role="region" aria-label={label}>
      <SortableTable
        columns={table.columns.map((label, j) => ({
          label,
          value: (row: PanelRow) => cellValue(row[j]!),
        }))}
        rows={table.rows}
        firstRows={table.firstRows}
      >
        {(row, i) => (
          <tr key={i}>
            {row.map((cell, j) => (
              <td key={j} className={cellClass(cell.text)}>
                {cell.to ? (
                  <Link to={cell.to} className="font-medium text-[var(--blue)] hover:underline">
                    {cell.text}
                  </Link>
                ) : (
                  <CellText cell={cell} />
                )}
              </td>
            ))}
          </tr>
        )}
      </SortableTable>
    </div>
  );
}

/** Lines over the years. With several ways to count, buttons switch between them on the same axes. */
function PanelTrend({ views, heading, showNumbers }: { views: NonNullable<DataPanel['trend']>; heading: string; showNumbers: boolean }) {
  const [picked, setPicked] = useState(0);
  const view = views[picked]!;
  const years = [...new Set(views.flatMap((v) => v.lines.flatMap((l) => l.points.map((p) => p.year))))].sort((a, b) => a - b);
  return (
    <div>
      {views.length > 1 && (
        <div className="flex flex-wrap gap-2 mb-3" role="group" aria-label="Ways to count">
          {views.map((v, i) => (
            <button key={v.label} type="button" aria-pressed={i === picked} onClick={() => setPicked(i)} className={`dd-btn ${i === picked ? 'dd-btn-primary' : 'dd-btn-secondary'}`}>
              {v.label}
            </button>
          ))}
        </div>
      )}
      <p className="text-[14px] text-[var(--ink-soft)] m-0 mb-4 max-w-[75ch]">{view.text}</p>
      <TrendChart lines={view.lines} reference={view.reference} years={years} label={`${heading} ${view.label}`} showTable={showNumbers} />
      {view.note && <p className="text-[14px] text-[var(--ink)] mt-3 mb-0 max-w-[75ch]">{view.note}</p>}
      {view.ranked && view.ranked.bars.length > 0 && (
        <div className="mt-6 max-w-[640px]">
          <h3 className="text-[16px] font-semibold m-0 mb-3">{view.ranked.heading}</h3>
          <PanelBars bars={view.ranked.bars} />
        </div>
      )}
    </div>
  );
}

const isWide = (p: DataPanel) => Boolean(p.table || p.trend);
/** Bars come first, two to a row, then the tables and charts that take the full width. */
const inReadingOrder = (panels: DataPanel[]) => [...panels.filter((p) => !isWide(p)), ...panels.filter(isWide)];

/** From this many panels on, a page lists its questions first, so nobody has to scroll through all of them to find one. */
const MIN_PANELS_TO_LIST = 5;

/** Links to the panels below. Each group is in the order its panels have on the page. */
export function PanelQuestions({ groups }: { groups: DataPanel[][] }) {
  const panels = groups.flatMap(inReadingOrder);
  if (panels.length < MIN_PANELS_TO_LIST) return null;
  return (
    <nav aria-labelledby="panel-questions-heading">
      <h2 id="panel-questions-heading" className="font-serif text-[26px] font-semibold m-0 mb-2">
        What else can you find here?
      </h2>
      <ul className="list-none m-0 p-0 md:columns-2 gap-x-10">
        {panels.map((p) => (
          <li key={p.id} className="break-inside-avoid">
            <a href={`#panel-${p.id}-heading`} className="inline-flex items-center min-h-[44px] py-1.5 text-[15px] text-[var(--blue)] underline">
              {p.heading}
            </a>
          </li>
        ))}
      </ul>
    </nav>
  );
}

/** A topic's extra looks at the data. Bars sit two to a row. Tables and charts over the years take the full width. */
export function DataPanels({ panels, showNumbers = false }: { panels: DataPanel[]; showNumbers?: boolean }) {
  if (panels.length === 0) return null;
  const pairs = panels.filter((p) => !isWide(p));
  return (
    <div className="grid grid-cols-1 lg:grid-cols-2 gap-6 items-start">
      {inReadingOrder(panels).map((p) => {
        // A lone bar panel would leave a hole beside it.
        const alone = pairs.length % 2 === 1 && pairs[pairs.length - 1] === p;
        return (
          <section
            key={p.id}
            aria-labelledby={`panel-${p.id}-heading`}
            className={`dd-card p-5 sm:p-6 min-w-0 ${isWide(p) || alone ? 'lg:col-span-2' : ''}`}
          >
            <p className="eyebrow m-0 mb-1">{p.eyebrow}</p>
            <h2 id={`panel-${p.id}-heading`} className="font-serif text-[22px] font-semibold m-0 mb-1.5">
              {p.heading}
            </h2>
            <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-4 max-w-[70ch]">
              <PlaceText text={p.text} />
            </p>
            {p.trend && <PanelTrend views={p.trend} heading={p.heading} showNumbers={showNumbers} />}
            {p.bars && <PanelBars bars={p.bars} />}
            {p.table && <div className={p.bars || p.trend ? 'mt-6' : undefined}><PanelTable table={p.table} label={p.heading} /></div>}
            {p.note && <p className="text-[14px] text-[var(--ink-soft)] mt-4 mb-0 max-w-[75ch]"><PlaceText text={p.note} /></p>}
            {p.link && (
              <Link
                to={p.link.to}
                className="inline-flex items-center min-h-[44px] mt-1 text-[15px] font-semibold text-[var(--blue)] underline"
              >
                {p.link.label}
              </Link>
            )}
            {p.source && (
              <p className="text-[14px] mt-1 mb-0">
                <NewTabLink href={p.source.href} className="inline-flex items-center min-h-[44px] text-[var(--blue)] underline">{p.source.label}</NewTabLink>
              </p>
            )}
          </section>
        );
      })}
    </div>
  );
}

/** Formats byte counts compactly for table downloads. */
export function formatFileSize(bytes: number): string {
  if (bytes >= 1_000_000) return `${(bytes / 1_000_000).toFixed(1)} MB`;
  if (bytes <= 0) return '—';
  return `${Math.max(1, Math.round(bytes / 1000))} KB`;
}

const PRIVACY_WARNING = /under 11|fewer than 11|1 to 10|hidden|hides (?:its )?small groups|suppressed|protects? (?:privacy|voters)|for privacy|Confidential/i;
const CRITICAL_WARNING =
  /BISG|BIRDiE|never add|cybersecurity score|website security|not enacted law|court context only|not (?:statistical-)?model|Don't compare 2024|guessed from names|D\.C\. isn't included|territories (?:aren't|are not) (?:included|covered)|not U\.S\. territories|delegate districts in the territories/i;

/** Keeps up to 3 unique caveats, guaranteeing privacy/suppression notices first, then critical methodology/geography notices. */
function cardWarnings(warnings: string[]): { shown: string[]; more: number } {
  const unique = [...new Set(warnings)];
  if (unique.length === 0) return { shown: [], more: 0 };
  const privacy = unique.filter((w) => PRIVACY_WARNING.test(w));
  const critical = unique.filter((w) => !PRIVACY_WARNING.test(w) && CRITICAL_WARNING.test(w));
  let shown: string[];
  if (privacy.length >= 3) {
    shown = privacy.slice(0, 3);
  } else {
    shown = [unique[0]!];
    for (const tier of [privacy, critical]) {
      for (const w of tier) {
        if (shown.length === 3) break;
        if (!shown.includes(w)) shown.push(w);
      }
      if (shown.length === 3) break;
    }
  }
  return { shown, more: Math.max(0, unique.length - shown.length) };
}

function TableActionLinks({ table }: { table: TableSummary }) {
  const size = formatFileSize(table.sizeBytes);
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 mt-2.5 text-[13px]">
      <Link to={`/data/${table.alias}`} className="font-medium text-[var(--blue)] hover:underline">
        Table details
      </Link>
      <NewTabLink href={table.ddkViewerUrl} className="text-[var(--blue)] hover:underline">
        View in DDK
      </NewTabLink>
      {table.parquetUrl ? (
        <a href={table.parquetUrl} download className="text-[var(--blue)] hover:underline">
          Parquet ({size})
        </a>
      ) : table.fileCount > 1 ? (
        <Link to={`/data/${table.alias}#download-heading`} className="text-[var(--blue)] hover:underline">
          {table.fileCount} files ({size})
        </Link>
      ) : null}
    </div>
  );
}

/** Catalog tables, each linking to its own page, DDK viewer, and Parquet download. */
export function TableCards({ tables, showTopics = false }: { tables: TableSummary[]; showTopics?: boolean }) {
  return (
    <ul className="dd-card list-none m-0 p-0 divide-y divide-[var(--line)]">
      {tables.map((t) => {
        const { shown, more } = cardWarnings(t.warnings);
        const contextParts = [t.years, t.geography].filter(Boolean);
        return (
          <li key={t.alias} data-table-card={t.alias} className="p-4 sm:p-5 flex flex-col md:flex-row md:items-start justify-between gap-x-6 gap-y-2">
            <div className="min-w-0 flex-1">
              <Link
                to={`/data/${t.alias}`}
                className="text-[17px] font-semibold text-[var(--blue)] hover:underline break-words"
              >
                {t.name}
              </Link>
              <p className="text-[15px] text-[var(--ink-soft)] m-0 mt-1 max-w-[75ch] line-clamp-3 break-words">{t.description}</p>
              {(contextParts.length > 0 || t.publishers.length > 0 || t.origin) && (
                <p className="text-[13px] text-[var(--ink-soft)] m-0 mt-1.5 break-words">
                  {[
                    ...contextParts,
                    t.publishers.length > 0
                      ? `From ${t.publishers.slice(0, 2).join(' and ')}${t.publishers.length > 2 ? `, and ${t.publishers.length - 2} more` : ''}`
                      : '',
                    t.origin,
                  ]
                    .filter(Boolean)
                    .join(' · ')}
                </p>
              )}
              {shown.length > 0 && (
                <p className="text-[13px] text-[var(--ink-muted)] m-0 mt-1.5 max-w-[75ch] break-words">
                  <span className="font-semibold text-[var(--ink-soft)]">Watch for:</span>{' '}
                  {shown.join(' ')}
                  {more > 0 && (
                    <>
                      {' '}
                      <Link to={`/data/${t.alias}#limits-heading`} className="text-[var(--blue)] underline underline-offset-2 whitespace-nowrap">
                        +{more} more note{more === 1 ? '' : 's'}
                      </Link>
                    </>
                  )}
                </p>
              )}
              <TableActionLinks table={t} />
              {showTopics && (
                <p className="text-[13px] text-[var(--ink-muted)] m-0 mt-1.5">
                  {t.topics.map((x, i) => (
                    <React.Fragment key={x.slug}>
                      {i > 0 && ' · '}
                      <Link to={x.slug === 'places' ? '/data?topic=places' : `/topics/${x.slug}`} className="text-[var(--blue)] underline underline-offset-2">
                        {x.name}
                      </Link>
                    </React.Fragment>
                  ))}
                </p>
              )}
            </div>
            <div className="font-mono-data text-[13px] text-[var(--ink-muted)] shrink-0 md:text-right">
              <div className="text-[var(--ink-soft)]">{t.layerName}</div>
              <div>{t.rows.toLocaleString('en-US')} rows</div>
              <div>
                {t.columnCount} cols{t.sizeBytes > 0 ? ` · ${formatFileSize(t.sizeBytes)}` : ''}
              </div>
              <div className="break-all">{t.alias}</div>
            </div>
          </li>
        );
      })}
    </ul>
  );
}

/** Compact contextual links to companion datasets surfaced on topic, place, and wait-time pages. */
export function CompanionDatasets({
  tables,
  heading = 'Related datasets',
  intro,
  id = 'companion-datasets',
}: {
  tables: TableSummary[];
  heading?: string;
  intro?: string;
  id?: string;
}) {
  if (tables.length === 0) return null;
  return (
    <section id={id} aria-labelledby={`${id}-heading`} className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 id={`${id}-heading`} className="font-serif text-[26px] font-semibold m-0">
            {heading}
          </h2>
          {intro && <p className="text-[15px] text-[var(--ink-soft)] m-0 mt-1 max-w-[70ch]">{intro}</p>}
        </div>
        <Link to="/data" className="text-[14px] font-medium text-[var(--blue)] underline whitespace-nowrap">
          Browse the full data library
        </Link>
      </div>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        {tables.map((t) => {
          const { shown, more } = cardWarnings(t.warnings);
          return (
            <article key={t.alias} className="dd-card p-4 sm:p-5 flex flex-col justify-between gap-2 min-w-0">
              <div className="min-w-0">
                <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1 mb-1">
                  <Link
                    to={`/data/${t.alias}`}
                    className="text-[16px] font-semibold text-[var(--blue)] hover:underline break-words"
                  >
                    {t.name}
                  </Link>
                  <span className="font-mono-data text-[12px] text-[var(--ink-muted)] shrink-0">
                    {t.rows.toLocaleString('en-US')} rows · {t.layerName}
                  </span>
                </div>
                {(t.years || t.geography) && (
                  <p className="font-mono-data text-[12px] text-[var(--ink-muted)] m-0 mb-1.5 break-words">
                    {[t.years, t.geography].filter(Boolean).join(' · ')}
                  </p>
                )}
                <p className="text-[14px] text-[var(--ink-soft)] m-0 line-clamp-2 break-words">{t.description}</p>
                {shown.length > 0 && (
                  <p className="text-[13px] text-[var(--ink-muted)] m-0 mt-1.5 break-words">
                    <span className="font-semibold text-[var(--ink-soft)]">Watch for:</span> {shown.join(' ')}
                    {more > 0 && (
                      <>
                        {' '}
                        <Link to={`/data/${t.alias}#limits-heading`} className="text-[var(--blue)] underline underline-offset-2 whitespace-nowrap">
                          +{more} more note{more === 1 ? '' : 's'}
                        </Link>
                      </>
                    )}
                  </p>
                )}
              </div>
              <TableActionLinks table={t} />
            </article>
          );
        })}
      </div>
    </section>
  );
}
