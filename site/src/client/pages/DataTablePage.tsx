import React, { useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { api } from '../api';
import { publicText, tableLabel } from '../../server/catalog';
import type { TableDetailResponse } from '../../server/types';
import { formatFileSize } from '../components/DataPanels';
import { ErrorState, LoadingState } from '../components/UiPrimitives';
import { SortableTable } from '../components/SortableTable';
import { cellText, readRows, readSample, toCsv, type Row, type SampleRows } from '../parquet';
import { usePageTitle } from '../site';
import { trackAction, trackOutboundClick } from '../telemetry';
import { useLatest } from '../use-latest';

const FIRST_FILES = 6;
const SAMPLE_ROWS = 5;
const FIRST_SOURCES = 5;
/** Files up to this size show some rows right away. Bigger ones wait for a click. */
const SMALL_FILE = 2_000_000;
/** The most that a browser turns into a CSV file without trouble, and that Excel opens. */
const CSV_LIMIT = { sizeBytes: 10_000_000, rows: 1_000_000 };

/** A note for analysts, with column names and codes set apart from the words. */
function TechnicalNote({ text }: { text: string }) {
  return text.split(/(`[^`]+`|(?:\b[\w.]*_[\w.*]*)(?:='[^']*')?)/).map((part, i) =>
    i % 2 ? (
      <code key={i} className="font-mono-data text-[13px] break-all">
        {part.replaceAll('`', '')}
      </code>
    ) : (
      part
    ),
  );
}

function SourceItems({ sources }: { sources: TableDetailResponse['sources'] }) {
  return (
    <ul className="list-none m-0 p-0 divide-y divide-[var(--line)]">
      {sources.map((s) => (
        <li key={s.name} className="py-3 first:pt-0">
          <p className="m-0 text-[16px] font-medium break-words">
            {s.url ? (
              <a href={s.url} className="text-[var(--blue)] underline">
                {s.name}
              </a>
            ) : (
              s.name
            )}
          </p>
          {s.license && (
            <p className="m-0 mt-1 text-[14px] text-[var(--ink-soft)] max-w-[72ch]">
              License:{' '}
              {s.license.url ? (
                <a href={s.license.url} className="text-[var(--blue)] underline">
                  {s.license.name}
                </a>
              ) : (
                s.license.name
              )}
            </p>
          )}
        </li>
      ))}
    </ul>
  );
}

function SourceList({ data }: { data: TableDetailResponse }) {
  // A fold that hides one or two sources saves nothing.
  const shown = data.sources.length > FIRST_SOURCES + 2 ? FIRST_SOURCES : data.sources.length;
  return (
    <section aria-labelledby="source-heading" className="dd-card p-5 sm:p-6">
      <h2 id="source-heading" className="font-serif text-[24px] font-semibold m-0 mb-3">
        Where did it come from?
      </h2>
      {data.sources.length > 0 ? (
        <>
          <SourceItems sources={data.sources.slice(0, shown)} />
          {data.sources.length > shown && (
            <details>
              <summary className="cursor-pointer text-[15px] font-medium text-[var(--blue)] py-2">
                {data.sources.length - shown} more sources and their licenses
              </summary>
              <SourceItems sources={data.sources.slice(shown)} />
            </details>
          )}
        </>
      ) : (
        <p className="text-[15px] text-[var(--ink-soft)] m-0">The catalog doesn't name the original publisher yet.</p>
      )}
      {!data.sources.some((s) => s.license) && (
        <p className="text-[14px] text-[var(--ink-soft)] mt-3 mb-0 max-w-[72ch]">
          {data.hasLicenseColumn
            ? 'A column in this table gives the license for each row. Check it before you republish.'
            : 'The catalog does not record a license for this table. Check with the publisher before you republish it.'}
        </p>
      )}
      {data.origin && (
        <p className="text-[15px] mt-4 mb-0">
          <span className="font-semibold">How it was made:</span> {data.origin}.
        </p>
      )}
      {data.madeFrom.length > 0 && (
        <div className="text-[15px] mt-4">
          <h3 className="text-[15px] font-semibold m-0 mb-1">Tables here that it uses</h3>
          <ul className="m-0 pl-5 list-disc sm:columns-2 gap-x-8">
            {data.madeFrom.map((t) => (
              <li key={t.alias} className="py-1 break-inside-avoid">
                <Link to={`/data/${t.alias}`} className="text-[var(--blue)] underline">
                  {t.name}
                </Link>
              </li>
            ))}
          </ul>
        </div>
      )}
      {data.citation && (
        <p className="text-[15px] mt-4 mb-0 max-w-[75ch] break-words">
          <span className="font-semibold">To cite it:</span> {data.citation}
        </p>
      )}
    </section>
  );
}

const JOIN_COUNTS: Record<string, string> = {
  many_to_one: 'Several rows here can match one row there.',
  one_to_many: 'One row here can match several rows there.',
  many_to_many: 'Several rows on each side can match.',
  one_to_one: 'Each row can match at most one row on the other side.',
};

function catalogLabel(id: string) {
  const name = id.split(':').filter((part) => !/^(urn|ddk|catalog)$/i.test(part)).at(-1);
  return name && publicText(name) ? `${tableLabel(name)} catalog` : 'Another catalog';
}

function JoinedTables({ joins }: Pick<TableDetailResponse, 'joins'>) {
  if (!joins?.length) return null;
  const first = 5;
  const list = (items: typeof joins) => (
    <ul className="list-none m-0 p-0 divide-y divide-[var(--line)] text-[15px] [overflow-wrap:anywhere]">
      {items.map((join, i) => (
        <li key={i} className="pb-3 max-w-[72ch]">
          {join.name ? (
            <Link to={`/data/${encodeURIComponent(join.alias)}`}
              className="inline-flex items-center min-h-[44px] min-w-11 max-w-full text-[var(--blue)] font-semibold underline">
              {publicText(join.name) || tableLabel(join.alias)}
            </Link>
          ) : (
            <p className="m-0 py-3 font-semibold">
              {join.alias && `${tableLabel(join.alias)} · `}
              {join.externalCatalog ? catalogLabel(join.externalCatalog) : 'Outside this release'}
            </p>
          )}
          {join.meaning && <p className="m-0 mb-1">{publicText(join.meaning)}</p>}
          <div className="text-[14px] text-[var(--ink-soft)]">
            {join.otherColumns.length ? (
              <>Match <code>{join.columns.join(', ')}</code> here with <code>{join.otherColumns.join(', ')}</code> there. </>
            ) : (
              <>This table uses <code>{join.columns.join(', ')}</code>. The other catalog does not list its columns. </>
            )}
            {Object.hasOwn(JOIN_COUNTS, join.cardinality) && JOIN_COUNTS[join.cardinality]}
            {join.condition && <> Only use rows here where <code>{join.condition}</code>.</>}
            {join.otherCondition && <> Only use rows there where <code>{join.otherCondition}</code>.</>}
          </div>
        </li>
      ))}
    </ul>
  );
  return (
    <section aria-labelledby="joins-heading" className="dd-card p-5 sm:p-6">
      <h2 id="joins-heading" className="font-serif text-[24px] font-semibold m-0 mb-2">
        Tables that join to this one
      </h2>
      {list(joins.slice(0, first))}
      {joins.length > first && (
        <details>
          <summary className="cursor-pointer min-h-[44px] py-3 text-[15px] font-medium text-[var(--blue)]">
            {joins.length - first} more ways to join tables
          </summary>
          {list(joins.slice(first))}
        </details>
      )}
    </section>
  );
}

function Warnings({ data }: { data: TableDetailResponse }) {
  const { warnings, technicalNotes } = data;
  if (warnings.length + technicalNotes.length === 0) return null;
  return (
    <section
      aria-labelledby="limits-heading"
      className="bg-[var(--paper-sunk)] border-l-4 border-[var(--ink)] rounded-r-[6px] p-5 sm:p-6"
    >
      <h2 id="limits-heading" className="font-serif text-[24px] font-semibold m-0 mb-3">
        What should I watch for?
      </h2>
      {warnings.length > 0 && (
        <ul className="m-0 pl-5 list-disc space-y-2 text-[16px] max-w-[72ch]">
          {warnings.map((w) => (
            <li key={w}>{w}</li>
          ))}
        </ul>
      )}
      {technicalNotes.length > 0 && (
        <details className={warnings.length > 0 ? 'mt-4' : undefined}>
          <summary className="cursor-pointer text-[15px] font-medium text-[var(--blue)] py-2">
            Technical notes for people who work with the file ({technicalNotes.length})
          </summary>
          <ul className="m-0 mt-2 pl-5 list-disc space-y-2 text-[14px] text-[var(--ink-soft)] max-w-[80ch] break-words">
            {technicalNotes.map((note) => (
              <li key={note}>
                <TechnicalNote text={note} />
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}

function safeHttpUrl(raw: string): string | null {
  const trimmed = raw.trim();
  if (!/^https?:\/\//i.test(trimmed)) return null;
  try {
    const parsed = new URL(trimmed);
    return parsed.protocol === 'https:' || parsed.protocol === 'http:' ? parsed.href : null;
  } catch {
    return null;
  }
}

function sourceLinkLabel(href: string): string {
  try {
    return new URL(href).hostname.replace(/^www\./i, '') || 'Primary source';
  } catch {
    return 'Primary source';
  }
}

function StackedSlots({
  raw,
  mode,
}: {
  raw: string;
  mode: 'column' | 'was' | 'value';
}) {
  if (mode === 'was' && raw === '(no row)') {
    return <span className="italic text-[var(--ink-soft)]">(missing row)</span>;
  }
  const parts = raw.split(';');
  return (
    <div className="space-y-0.5">
      {parts.map((part, i) => {
        if (mode === 'was' && part.startsWith('sha256:')) {
          return (
            <div key={i} title={part}>
              <span className="italic text-[var(--ink-soft)]">(verified prior value)</span>
            </div>
          );
        }
        return (
          <div key={i}>
            {part || <span className="italic text-[var(--ink-soft)]">blank</span>}
          </div>
        );
      })}
    </div>
  );
}

function TableCorrectionsSection({ info }: { info: TableDetailResponse['tableCorrections'] }) {
  if (!info || info.count === 0) return null;
  const siteOverlayCount = info.entries.filter((e) => e.scope === 'site_overlay').length;
  const buildAppliedCount = info.entries.filter((e) => e.scope === 'build_applied').length;
  const downstreamCount = info.entries.filter((e) => e.scope === 'applied_downstream').length;
  const hasMultipleScopes = info.scopes.length > 1;
  const appliedInAliases = info.appliedInAliases ?? [];
  const scopeBadge = (scope: 'site_overlay' | 'build_applied' | 'applied_downstream') =>
    scope === 'site_overlay'
      ? 'Applied on this site'
      : scope === 'build_applied'
        ? 'Baked into download'
        : 'Applied in derived table';
  return (
    <section
      aria-labelledby="table-corrections-heading"
      className="bg-[var(--paper-sunk)] border-l-4 border-[var(--orange-deep)] rounded-r-[6px] p-5 sm:p-6"
    >
      <h2 id="table-corrections-heading" className="font-serif text-[24px] font-semibold m-0 mb-2">
        Primary-source corrections ({info.count.toLocaleString('en-US')})
      </h2>
      {siteOverlayCount > 0 ? (
        <p className="text-[15px] text-[var(--ink)] m-0 mb-3 max-w-[78ch]">
          <strong>Important before downloading:</strong> vote.civictechdc.org applies{' '}
          {hasMultipleScopes
            ? `${siteOverlayCount.toLocaleString('en-US')} of these primary-source corrections`
            : siteOverlayCount === 1
              ? 'this primary-source correction'
              : 'these primary-source corrections'}{' '}
          when pages load, but the raw Parquet file, Excel CSV export, and row preview on this page show the published
          file <strong>before</strong> {siteOverlayCount === 1 ? 'that site correction is' : 'site corrections are'}{' '}
          applied.
          {buildAppliedCount > 0
            ? ` The other ${buildAppliedCount.toLocaleString('en-US')} entries marked “Baked into download” were already applied when the published table was built.`
            : ''}
        </p>
      ) : downstreamCount > 0 ? (
        <p className="text-[15px] text-[var(--ink)] m-0 mb-3 max-w-[78ch]">
          <strong>Important before downloading:</strong> this raw source file stays as originally published, so the
          Parquet file, Excel CSV export, and row preview on this page do <strong>not</strong> include these{' '}
          {downstreamCount === 1 ? 'correction' : 'corrections'}. They are baked into the derived answer table
          {appliedInAliases.length > 0 ? (
            <>
              {' '}
              (
              {appliedInAliases.map((alias, i) => (
                <React.Fragment key={alias}>
                  {i > 0 && ', '}
                  <Link to={`/data/${alias}`} className="text-[var(--blue)] underline font-semibold">
                    {alias}
                  </Link>
                </React.Fragment>
              ))}
              )
            </>
          ) : (
            ''
          )}{' '}
          used by site pages.
        </p>
      ) : (
        <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-3 max-w-[78ch]">
          {buildAppliedCount === 1 ? 'This correction was' : 'These corrections were'} applied when this published
          table was built from its source inputs, so the Parquet file, Excel CSV export, and row preview below already
          include {buildAppliedCount === 1 ? 'it' : 'them'}.
        </p>
      )}
      <details>
        <summary className="cursor-pointer text-[15px] font-medium text-[var(--blue)] py-2">
          Show {info.count.toLocaleString('en-US')} primary-source{' '}
          {info.count === 1 ? 'correction' : 'corrections'} and citations
        </summary>
        <div
          className="table-scroll mt-3"
          tabIndex={0}
          role="region"
          aria-label="Primary-source corrections for this table"
        >
          <SortableTable
            columns={[
              { label: 'Row', value: (e) => e.key },
              { label: 'Column', value: (e) => e.column },
              { label: 'Published value', value: (e) => e.was },
              { label: 'Corrected value', value: (e) => e.value },
              { label: 'Reason & source', value: (e) => e.reason },
            ]}
            rows={info.entries}
            firstRows={10}
          >
            {(e, idx) => {
              const href = safeHttpUrl(e.source);
              return (
                <tr key={`${e.scope}-${e.sourceTable ?? ''}-${e.key}-${e.column}-${idx}`}>
                  <td className="font-mono-data text-[12px] break-all max-w-[26ch]">
                    <div>{e.key}</div>
                    {e.sourceTable && e.scope === 'build_applied' && (
                      <div className="text-[11px] text-[var(--ink-muted)] mt-0.5">from {e.sourceTable}</div>
                    )}
                  </td>
                  <td className="font-mono-data text-[12px] break-all max-w-[22ch]">
                    <StackedSlots raw={e.column} mode="column" />
                  </td>
                  <td className="font-mono-data text-[12px] break-words max-w-[22ch]">
                    <StackedSlots raw={e.was} mode="was" />
                  </td>
                  <td className="font-mono-data text-[12px] break-words max-w-[22ch]">
                    <StackedSlots raw={e.value} mode="value" />
                  </td>
                  <td className="text-[13px] text-[var(--ink-soft)] max-w-[44ch]">
                    <span>{e.reason}</span>
                    {hasMultipleScopes && (
                      <span className="ml-1.5 inline-block font-mono-data text-[11px] text-[var(--ink-muted)]">
                        [{scopeBadge(e.scope)}]
                      </span>
                    )}
                    {href && (
                      <>
                        {' '}
                        <a
                          href={href}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="text-[var(--blue)] underline whitespace-nowrap"
                        >
                          {sourceLinkLabel(href)} ↗
                        </a>
                      </>
                    )}
                  </td>
                </tr>
              );
            }}
          </SortableTable>
        </div>
      </details>
    </section>
  );
}

type TableFile = TableDetailResponse['files'][number];

function SomeRows({ data, file, initialRows = null }: { data: TableDetailResponse; file: TableFile; initialRows?: SampleRows | null }) {
  const [sample, setSample] = useState<SampleRows | null>(initialRows);
  const [state, setState] = useState<'waiting' | 'loading' | 'failed'>('waiting');
  const latest = useLatest();
  const multiFile = data.files.length > 1;

  const load = () => {
    setState('loading');
    latest(readSample(file, SAMPLE_ROWS, { onlyFirst: multiFile }), setSample, () => setState('failed'));
  };
  useEffect(() => {
    setSample(null);
    setState('waiting');
    if (file.sizeBytes <= SMALL_FILE) load();
  }, [data.alias]);

  return (
    <section aria-labelledby="rows-heading">
      <h2 id="rows-heading" className="font-serif text-[24px] font-semibold m-0 mb-2">
        What does it look like?
      </h2>
      {sample ? (
        <>
          <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-3">
            {multiFile
              ? `The ${sample.end} ${sample.rows.length} of ${file.rows.toLocaleString('en-US')} rows in the first file (${data.rows.toLocaleString('en-US')} in the whole table).`
              : `The ${sample.end} ${sample.rows.length} of ${data.rows.toLocaleString('en-US')} rows.`}{' '}
            A dash means there is no value.
          </p>
          <div className="table-scroll" tabIndex={0} role="region" aria-label={`Some rows of ${data.name}`}>
            <SortableTable
              columns={data.columns.map((c) => ({
                label: c.name,
                value: (row: Row) => {
                  const v = row[c.name];
                  if (typeof v === 'number') return v;
                  if (typeof v === 'bigint') {
                    return v >= BigInt(Number.MIN_SAFE_INTEGER) && v <= BigInt(Number.MAX_SAFE_INTEGER)
                      ? Number(v)
                      : cellText(v);
                  }
                  return cellText(v) || null;
                },
              }))}
              rows={sample.rows}
            >
              {(row, i) => (
                <tr key={i}>
                  {data.columns.map((c) => {
                    const text = cellText(row[c.name]);
                    return (
                      <td key={c.name} className="font-mono-data text-[13px] whitespace-nowrap max-w-[280px] truncate" title={text}>
                        {text || '–'}
                      </td>
                    );
                  })}
                </tr>
              )}
            </SortableTable>
          </div>
        </>
      ) : state === 'loading' ? (
        <p role="status" className="text-[15px] text-[var(--ink-soft)] m-0">
          Loading some rows...
        </p>
      ) : (
        <>
          {state === 'failed' && (
            <p role="alert" className="text-[15px] m-0 mb-3">
              The rows didn't load.
            </p>
          )}
          <button type="button" onClick={load} className="dd-btn dd-btn-secondary">
            {state === 'failed' ? 'Try again' : `Show ${SAMPLE_ROWS} rows`}
          </button>
        </>
      )}
    </section>
  );
}

function CsvButton({ data, file }: { data: TableDetailResponse; file: TableFile }) {
  const [state, setState] = useState<'ready' | 'working' | 'failed'>('ready');
  const save = async () => {
    setState('working');
    try {
      const rows = await readRows(file);
      // The first character tells Excel that the text is UTF-8.
      const csv = new Blob(['\uFEFF', toCsv(data.columns.map((c) => c.name), rows)], { type: 'text/csv' });
      const link = document.createElement('a');
      link.href = URL.createObjectURL(csv);
      link.download = `${data.alias}.csv`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 60_000);
      trackAction({
        surface: 'data_table',
        route_template: '/data/:alias',
        action_name: 'export_csv',
        item_id: data.alias,
        status: 'ok',
        bytes: csv.size,
      });
      setState('ready');
    } catch {
      trackAction({
        surface: 'data_table',
        route_template: '/data/:alias',
        action_name: 'export_csv',
        item_id: data.alias,
        status: 'error',
      });
      setState('failed');
    }
  };
  return (
    <div className="mb-4">
      <button type="button" onClick={save} disabled={state === 'working'} className="dd-btn dd-btn-primary">
        {state === 'working' ? 'Making the file...' : 'Download for Excel (CSV)'}
      </button>
      <p role="status" className="text-[14px] text-[var(--ink-soft)] m-0 mt-2 max-w-[72ch]">
        {state === 'failed'
          ? "The file couldn't be made. Try again, or download the Parquet file below."
          : 'Excel drops the zeros at the start of codes. To keep them, import those columns as text.'}
      </p>
    </div>
  );
}

export function DataTablePage({
  initialData = null,
  initialRows = null,
}: {
  initialData?: TableDetailResponse | null;
  initialRows?: SampleRows | null;
} = {}) {
  const { alias = '' } = useParams();
  const [data, setData] = useState<TableDetailResponse | null>(initialData);
  const [error, setError] = useState<string | null>(null);
  const latest = useLatest();
  const [allFiles, setAllFiles] = useState(false);
  usePageTitle(data ? data.name : null);

  const load = () => {
    setError(null);
    setData(null);
    latest(api.getDataTable(alias), setData, setError);
  };

  useEffect(() => {
    load();
  }, [alias]);

  if (error) return <ErrorState message={error} onRetry={load} />;
  if (!data) return <LoadingState message="Loading this table..." />;

  const files = allFiles ? data.files : data.files.slice(0, FIRST_FILES);
  const firstFile = data.files[0];
  const csvFile = data.files.length === 1 && data.sizeBytes <= CSV_LIMIT.sizeBytes && data.rows <= CSV_LIMIT.rows ? firstFile : undefined;
  const described = data.columns.some((c) => c.description);

  return (
    <div className="py-10 sm:py-12">
      <div className="dd-container space-y-10">
        <header>
          <nav aria-label="Breadcrumb" className="text-[13px] font-mono-data text-[var(--ink-muted)] mb-4 flex flex-wrap gap-2">
            <Link to="/data" className="text-[var(--blue)] underline underline-offset-2">
              Data library
            </Link>
            <span aria-hidden="true">/</span>
            <span>{data.name}</span>
          </nav>
          <p className="eyebrow m-0 mb-2">
            <Link to={`/data?layer=${data.layer}`} className="text-inherit hover:underline">
              {data.layerName}
            </Link>
          </p>
          <h1 className="font-serif text-[clamp(28px,4vw,40px)] font-semibold leading-tight m-0 mb-3">{data.name}</h1>
          <p className="text-[17px] text-[var(--ink-soft)] m-0 max-w-[72ch] break-words">{data.description}</p>
          <dl className="flex flex-wrap gap-x-8 gap-y-3 mt-6 mb-0">
            {[
              ['Each row is', data.rowMeaning.replace(/\.$/, '')],
              ['Years', data.years],
              ['Places', data.geography],
              ['Size', `${data.rows.toLocaleString('en-US')} rows, ${data.columnCount} columns`],
              ['Name in code', data.alias],
            ]
              .filter(([, v]) => v)
              .map(([k, v]) => (
              <div key={k} className="max-w-[44ch]">
                <dt className="eyebrow">{k}</dt>
                <dd className="m-0 mt-0.5 text-[16px] font-semibold">{v}</dd>
              </div>
            ))}
          </dl>
          <p className="text-[15px] mt-5 mb-0">
            Used for:{' '}
            {data.topics.map((t, i) => (
              <React.Fragment key={t.slug}>
                {i > 0 && ', '}
                <Link
                  to={t.slug === 'places' ? '/data?topic=places' : `/topics/${t.slug}`}
                  className="text-[var(--blue)] underline"
                >
                  {t.name}
                </Link>
              </React.Fragment>
            ))}
          </p>
        </header>

        <SourceList data={data} />
        <Warnings data={data} />
        <TableCorrectionsSection info={data.tableCorrections} />
        <JoinedTables joins={data.joins} />
        {firstFile && <SomeRows data={data} file={firstFile} initialRows={initialRows} />}

        <section aria-labelledby="download-heading" className="dd-card p-5 sm:p-6">
          <h2 id="download-heading" className="font-serif text-[24px] font-semibold m-0 mb-2">
            How do I get it?
          </h2>
          <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-4 max-w-[72ch]">
            {data.files.length > 1 ? `This table comes in ${data.files.length} files. ` : ''}
            Files are in Parquet format, which R, Python, DuckDB and many data tools can open. Excel can't
            open it without an add-on.
          </p>
          <div className="flex flex-wrap gap-3 mb-4">
            <a
              href={data.ddkViewerUrl}
              target="_blank"
              rel="noopener noreferrer"
              onClick={() =>
                trackOutboundClick(data.ddkViewerUrl, 'data_table', {
                  route_template: '/data/:alias',
                  filters: `dataset=${data.alias}`,
                })
              }
              className="dd-btn dd-btn-secondary"
            >
              Open in DDK data viewer ↗
            </a>
          </div>
          {csvFile && <CsvButton data={data} file={csvFile} />}
          <ul className="list-none m-0 p-0 space-y-2">
            {files.map((f) => (
              <li key={f.url} className="flex flex-wrap items-center gap-x-4 gap-y-1">
                <a
                  href={f.url}
                  download
                  onClick={() =>
                    trackAction({
                      surface: 'data_table',
                      route_template: '/data/:alias',
                      action_name: 'export_data',
                      item_id: data.alias,
                      bytes: f.sizeBytes,
                      filters: 'format=parquet',
                    })
                  }
                  className="dd-btn dd-btn-secondary max-w-full"
                >
                  <span className="break-all text-left">Download {f.name}</span>
                </a>
                <span className="font-mono-data text-[13px] text-[var(--ink-muted)]">{formatFileSize(f.sizeBytes)}</span>
              </li>
            ))}
          </ul>
          {data.files.length > FIRST_FILES && (
            <button
              type="button"
              onClick={() => setAllFiles((v) => !v)}
              aria-expanded={allFiles}
              className="dd-btn dd-btn-secondary mt-3"
            >
              {allFiles ? 'Show fewer files' : `Show all ${data.files.length} files`}
            </button>
          )}
        </section>

        <section aria-labelledby="columns-heading">
          <h2 id="columns-heading" className="font-serif text-[24px] font-semibold m-0 mb-4">
            What are the columns?
          </h2>
          <div
            className="table-scroll max-h-[640px] overflow-y-auto max-sm:[&_:is(th,td):nth-child(n+2)]:hidden"
            tabIndex={0}
            role="region"
            aria-label={`Columns of ${data.name}`}
          >
            <SortableTable
              columns={[
                { label: 'Column', value: (col) => col.name },
                { label: 'Kind', value: (col) => col.type },
                ...(described ? [{ label: 'What it holds', value: (col: TableDetailResponse['columns'][number]) => col.description || null }] : []),
              ]}
              rows={data.columns}
            >
              {(c) => (
                <tr key={c.name}>
                  <td className="text-[13px]">
                    <span className="font-mono-data break-all">{c.name}</span>
                    {/* A phone has room for one column, so the rest goes under the name. */}
                    <span className="sm:hidden block mt-1 text-[14px] text-[var(--ink-soft)]"><TechnicalNote text={c.description || c.type} /></span>
                  </td>
                  <td className="text-[14px] text-[var(--ink-soft)]">{c.type}</td>
                  {described && <td className="text-[14px] text-[var(--ink-soft)]"><TechnicalNote text={c.description || 'No description yet'} /></td>}
                </tr>
              )}
            </SortableTable>
          </div>
        </section>
      </div>
    </div>
  );
}
