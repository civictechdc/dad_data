/**
 * County Press Kit ("Verify & cite this data") modal/bottom-sheet drawer and 15-portal
 * Cash-vs-Ceiling archival Vendor Ledger components (dd-fiqc).
 * Accessible dialog semantics (Escape dismiss, backdrop, focus restoration), useId() scoping,
 * WAI-ARIA keyboard tablists, and 44px mobile touch targets.
 */
import React, { useEffect, useId, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  buildCountyPressKit,
  buildVendorLedger,
  formatPressKitCsv,
  formatPressKitMarkdown,
  PRESS_KIT_FALLBACK_MANIFEST_NOTE,
  type CountyPressKitInput,
  type GrantEntityLinks,
  type VendorLedgerEntry,
  type VendorPaymentInputRow,
} from '../../server/county-press-kit';
import { countyPath, statePath } from '../../places';
import { SortableTable } from './SortableTable';
import { useCopy } from '../use-copy';

const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), summary, [tabindex]:not([tabindex="-1"])';

function useIsMobileTabViewport(maxWidthPx: number): boolean {
  const [isMobile, setIsMobile] = useState(true);
  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return;
    const mq = window.matchMedia(`(max-width: ${maxWidthPx}px)`);
    const update = () => setIsMobile(mq.matches);
    update();
    mq.addEventListener('change', update);
    return () => mq.removeEventListener('change', update);
  }, [maxWidthPx]);
  return isMobile;
}

const fmtUsd = (amount: number): string =>
  new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency: 'USD',
    maximumFractionDigits: 0,
  }).format(amount);

function triggerDownload(filename: string, content: string, mimeType: string) {
  if (typeof document === 'undefined' || typeof URL === 'undefined') return;
  const blob = new Blob([content], { type: mimeType });
  const href = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = href;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(href);
}

export interface CountyPressKitDrawerProps {
  readonly input: CountyPressKitInput;
  readonly defaultOpen?: boolean;
}

/**
 * 1-click "Verify & cite this data" trigger + accessible dialog overlay (full-width bottom sheet
 * on 390px mobile, centered modal on desktop — never distorts header flex toolbars).
 */
export function CountyPressKitDrawer({ input, defaultOpen = false }: CountyPressKitDrawerProps) {
  const uid = useId();
  const dialogId = `${uid}-press-kit-dialog`;
  const titleId = `${uid}-press-kit-title`;
  const textareaId = `${uid}-press-kit-md`;

  const [open, setOpen] = useState(defaultOpen);
  const wasOpenRef = useRef(defaultOpen);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const dialogRef = useRef<HTMLElement | null>(null);
  const closeBtnRef = useRef<HTMLButtonElement | null>(null);
  const previewBoxRef = useRef<HTMLTextAreaElement | null>(null);
  const { result: copyResult, copy } = useCopy(previewBoxRef);

  const packet = useMemo(() => buildCountyPressKit(input), [input]);
  const markdown = useMemo(() => formatPressKitMarkdown(packet), [packet]);
  const csv = useMemo(() => formatPressKitCsv(packet), [packet]);
  const fileStem = `press-kit-${packet.stateAbbr.toLowerCase()}-${packet.countyFips}-${packet.year}`;

  const closeDialog = () => setOpen(false);

  useEffect(() => {
    const wasOpen = wasOpenRef.current;
    wasOpenRef.current = open;
    if (typeof window === 'undefined') return;
    if (open && !wasOpen) closeBtnRef.current?.focus();
    else if (!open && wasOpen) triggerRef.current?.focus();
  }, [open]);

  useEffect(() => {
    if (!open || typeof window === 'undefined') return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        closeDialog();
        return;
      }
      if (e.key !== 'Tab' || !dialogRef.current) return;
      const focusable = Array.from(
        dialogRef.current.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
      ).filter((el) => el.offsetParent !== null);
      if (focusable.length === 0) return;
      const first = focusable[0]!;
      const last = focusable[focusable.length - 1]!;
      const active = document.activeElement as HTMLElement | null;
      if (e.shiftKey && (active === first || !dialogRef.current.contains(active))) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && (active === last || !dialogRef.current.contains(active))) {
        e.preventDefault();
        first.focus();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open]);

  return (
    <div className="inline-block" data-testid="county-press-kit">
      <button
        ref={triggerRef}
        type="button"
        aria-expanded={open}
        aria-haspopup="dialog"
        aria-controls={dialogId}
        onClick={() => setOpen((prev) => !prev)}
        className="dd-btn dd-btn-secondary min-h-[44px]"
      >
        Verify &amp; cite this data
      </button>

      {open && (
        <div
          className="fixed inset-0 z-50 flex items-end sm:items-center justify-center bg-black/45 p-0 sm:p-4"
          onClick={(e) => {
            if (e.target === e.currentTarget) closeDialog();
          }}
        >
          <section
            ref={dialogRef}
            id={dialogId}
            role="dialog"
            aria-modal="true"
            aria-labelledby={titleId}
            className="w-full sm:max-w-3xl max-h-[88dvh] overflow-y-auto overscroll-contain bg-[var(--surface)] border-t-2 border-[var(--ink)] sm:border sm:border-[var(--line-strong)] rounded-t-[12px] sm:rounded-[8px] p-4 sm:p-6 shadow-2xl space-y-4 text-left"
          >
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="min-w-0">
                <p className="eyebrow m-0 mb-1">County Press Kit · Verification Receipt</p>
                <h2 id={titleId} className="font-serif text-[21px] font-semibold m-0">
                  {packet.title}
                </h2>
                <p className="text-[13px] text-[var(--ink-soft)] m-0 mt-1">{packet.peerSummary}</p>
              </div>
              <button
                ref={closeBtnRef}
                type="button"
                onClick={closeDialog}
                className="dd-btn dd-btn-secondary min-h-[44px] !px-3"
              >
                Close
              </button>
            </div>

            <div className="p-3 rounded bg-[var(--paper)] border border-[var(--line)] font-mono-data text-[12px] text-[var(--ink-soft)] break-all space-y-1">
              <div>
                <strong className="text-[var(--ink)]">Dataset:</strong> {packet.datasetAlias}
              </div>
              <div>
                <strong className="text-[var(--ink)]">SHA-256:</strong> {packet.datasetSha256}
              </div>
              {packet.activeReleaseId && (
                <div>
                  <strong className="text-[var(--ink)]">Release:</strong> {packet.activeReleaseId}
                </div>
              )}
              {packet.sourceDatasets.length > 1 && (
                <details className="pt-1">
                  <summary className="cursor-pointer text-[var(--ink)] font-medium min-h-[44px] py-3 leading-5">
                    All {packet.sourceDatasets.length} source table digests
                  </summary>
                  <ul className="m-0 mt-1 pl-4 space-y-0.5">
                    {packet.sourceDatasets.map((d) => (
                      <li key={d.alias}>
                        {d.alias}: {d.sha256 ?? PRESS_KIT_FALLBACK_MANIFEST_NOTE}
                      </li>
                    ))}
                  </ul>
                </details>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={() => void copy(markdown)}
                className="dd-btn dd-btn-primary min-h-[44px]"
              >
                {copyResult === 'copied' ? 'Copied citation packet' : 'Copy Markdown packet'}
              </button>
              <button
                type="button"
                onClick={() => triggerDownload(`${fileStem}.md`, markdown, 'text/markdown;charset=utf-8')}
                className="dd-btn dd-btn-secondary min-h-[44px]"
              >
                Download Markdown
              </button>
              <button
                type="button"
                onClick={() => triggerDownload(`${fileStem}.csv`, csv, 'text/csv;charset=utf-8')}
                className="dd-btn dd-btn-secondary min-h-[44px]"
              >
                Download CSV
              </button>
              {copyResult === 'failed' && (
                <span role="status" className="text-[13px] text-[var(--orange-deep)]">
                  Copy blocked by browser — packet text is selected below.
                </span>
              )}
            </div>

            <div className="table-scroll" tabIndex={0} role="region" aria-label="Press kit measure receipts">
              <table className="dd-table">
                <caption className="sr-only">
                  Press kit measure receipts for {packet.countyName}, {packet.stateAbbr} ({packet.year})
                </caption>
                <thead>
                  <tr>
                    <th scope="col">Measure</th>
                    <th scope="col">Value</th>
                    <th scope="col">Exact (k / n)</th>
                    <th scope="col">95% Wilson CI</th>
                    <th scope="col">Peer median</th>
                  </tr>
                </thead>
                <tbody>
                  {packet.measures.map((m) => (
                    <tr key={m.key}>
                      <th scope="row">{m.label}</th>
                      <td className="font-mono-data">{m.formattedValue}</td>
                      <td className="font-mono-data">{m.exactFraction}</td>
                      <td className="font-mono-data">{m.formattedWilsonCI ?? '—'}</td>
                      <td className="font-mono-data">{m.formattedPeerMedian}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {packet.errata.length > 0 && (
              <div className="space-y-1.5">
                <h3 className="font-serif text-[16px] font-semibold m-0">
                  Known filing errata ({packet.errata.length})
                </h3>
                <ul className="m-0 pl-5 space-y-1 text-[13px] text-[var(--ink-soft)]">
                  {packet.errata.map((e, i) => (
                    <li key={`${e.year}-${e.item}-${i}`}>
                      <strong>
                        {e.year} ({e.item}):
                      </strong>{' '}
                      {e.issue} ({e.source})
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {packet.wordingLimitations.length > 0 && (
              <div className="space-y-1.5">
                <h3 className="font-serif text-[16px] font-semibold m-0">Caveats &amp; limitations</h3>
                <ul className="m-0 pl-5 space-y-1 text-[13px] text-[var(--ink-soft)]">
                  {packet.wordingLimitations.map((note, idx) => (
                    <li key={idx}>{note}</li>
                  ))}
                </ul>
              </div>
            )}

            <label htmlFor={textareaId} className="sr-only">
              Markdown press kit preview
            </label>
            <textarea
              id={textareaId}
              ref={previewBoxRef}
              readOnly
              rows={5}
              value={markdown}
              className="w-full font-mono-data text-[12px] p-2.5 rounded bg-[var(--paper)] border border-[var(--line)] text-[var(--ink-soft)]"
            />
          </section>
        </div>
      )}
    </div>
  );
}

const VENDOR_ROWS_AT_FIRST = 15;
const VALID_STATE_CODE_RE = /^[A-Z]{2}$/i;

function VendorRowsTable({
  rows,
  caption,
}: {
  readonly rows: readonly VendorLedgerEntry[];
  readonly caption: string;
}) {
  if (rows.length === 0) {
    return (
      <p className="text-[14px] text-[var(--ink-muted)] m-0">
        No records in this category for the current selection.
      </p>
    );
  }
  return (
    <div className="table-scroll" tabIndex={0} role="region" aria-label={caption}>
      <SortableTable
        caption={caption}
        firstRows={VENDOR_ROWS_AT_FIRST}
        initialSort={{ key: 'Amount', dir: 'desc' }}
        columns={[
          { label: 'Vendor', value: (r) => r.vendorName },
          { label: 'Payer', value: (r) => `${r.payer}, ${r.stateAbbr}` },
          { label: 'Year', value: (r) => r.year },
          { label: 'Amount', value: (r) => r.amountUsd },
        ]}
        rows={[...rows]}
      >
        {(r, idx) => (
          <tr key={`${r.vendorName}-${r.payer}-${r.year}-${idx}`}>
            <th scope="row">
              {r.entityUrl ? (
                <a
                  href={r.entityUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center min-h-[44px] min-w-[44px] py-1 text-[var(--blue)] hover:underline"
                >
                  {r.vendorName} ↗
                </a>
              ) : (
                r.vendorName
              )}
            </th>
            <td>
              {VALID_STATE_CODE_RE.test(r.stateAbbr) ? (
                <Link
                  to={r.countyFips ? countyPath(r.stateAbbr, r.countyFips) : statePath(r.stateAbbr)}
                  className="inline-flex items-center min-h-[44px] min-w-[44px] text-[var(--blue)] hover:underline"
                >
                  {r.payer}, {r.stateAbbr}
                </Link>
              ) : (
                `${r.payer}, ${r.stateAbbr}`
              )}
            </td>
            <td className="font-mono-data">{r.year}</td>
            <td className="font-mono-data font-semibold">{fmtUsd(r.amountUsd)}</td>
          </tr>
        )}
      </SortableTable>
    </div>
  );
}

export interface VendorLedgerProps {
  readonly rows: readonly VendorPaymentInputRow[];
  readonly portalCount?: number;
  readonly grantLinks?: readonly GrantEntityLinks[];
  readonly courtCases?: readonly { readonly title: string; readonly court: string; readonly href: string }[];
}

/**
 * 15-portal archival Cash-vs-Ceiling vendor ledger.
 * Strictly separates Actual payments made from Maximum contract value (never summed),
 * with keyboard-accessible mobile tabs (<640px) and inline ↗ entity links.
 */
export function VendorLedger({ rows, portalCount, grantLinks = [], courtCases = [] }: VendorLedgerProps) {
  const uid = useId();
  const headingId = `${uid}-vendor-heading`;
  const cashHeadingId = `${uid}-cash-heading`;
  const ceilingHeadingId = `${uid}-ceiling-heading`;
  const cashPanelId = `${uid}-cash-panel`;
  const ceilingPanelId = `${uid}-ceiling-panel`;

  const [mobileTab, setMobileTab] = useState<'cash' | 'ceiling'>('cash');
  const isMobileTabs = useIsMobileTabViewport(639);
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const model = useMemo(() => buildVendorLedger(rows, portalCount), [rows, portalCount]);

  const tabIds: ReadonlyArray<{ id: 'cash' | 'ceiling'; label: string; controls: string }> = [
    { id: 'cash', label: model.cashLabel, controls: cashPanelId },
    { id: 'ceiling', label: 'Contract maximums', controls: ceilingPanelId },
  ];

  const handleTabKeyDown = (e: React.KeyboardEvent, idx: number) => {
    let next = idx;
    if (e.key === 'ArrowRight') next = (idx + 1) % tabIds.length;
    else if (e.key === 'ArrowLeft') next = (idx - 1 + tabIds.length) % tabIds.length;
    else if (e.key === 'Home') next = 0;
    else if (e.key === 'End') next = tabIds.length - 1;
    else return;
    e.preventDefault();
    const target = tabIds[next];
    if (target) {
      setMobileTab(target.id);
      tabRefs.current[next]?.focus();
    }
  };

  return (
    <section
      aria-labelledby={headingId}
      className="space-y-5 min-w-0"
      data-testid="vendor-ledger"
    >
      <header className="space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="inline-flex items-center font-mono-data text-[12px] font-medium px-2 py-0.5 rounded bg-[var(--orange-soft)] text-[var(--orange-deep)]">
            {model.exceptionPill}
          </span>
          <span className="text-[14px] text-[var(--ink-soft)]">{model.scopeSentence}</span>
        </div>
        <h2 id={headingId} className="font-serif text-[26px] font-semibold m-0">
          Election vendor payments vs. contract maximums
        </h2>
        <p
          data-lead-insight="vendor-ledger"
          className="text-[15px] text-[var(--ink)] bg-[var(--paper-sunk)] border-l-4 border-[var(--ink)] rounded-r-[6px] p-3.5 m-0 max-w-[75ch]"
        >
          {model.neverSumNotice}
        </p>
      </header>

      {/* Mobile (<640px) keyboard-accessible separated tabs */}
      <div className="flex sm:hidden gap-2" role="tablist" aria-label="Vendor spending categories">
        {tabIds.map((t, idx) => {
          const selected = mobileTab === t.id;
          return (
            <button
              key={t.id}
              ref={(el) => {
                tabRefs.current[idx] = el;
              }}
              id={`${uid}-tab-${t.id}`}
              type="button"
              role="tab"
              aria-selected={selected}
              aria-controls={t.controls}
              tabIndex={selected ? 0 : -1}
              onClick={() => setMobileTab(t.id)}
              onKeyDown={(e) => handleTabKeyDown(e, idx)}
              className={`dd-btn flex-1 min-h-[44px] text-[13px] ${selected ? 'dd-btn-primary' : 'dd-btn-secondary'}`}
            >
              {t.label}
            </button>
          );
        })}
      </div>

      {/* Strictly separated Actual Payments vs Contract Ceilings sections */}
      <div className="space-y-5">
        <section
          id={cashPanelId}
          role={isMobileTabs ? 'tabpanel' : undefined}
          tabIndex={isMobileTabs ? 0 : undefined}
          aria-labelledby={cashHeadingId}
          className={`dd-card p-4 sm:p-5 space-y-3 border-l-4 border-l-[var(--blue)] ${mobileTab === 'cash' ? 'block' : 'hidden sm:block'}`}
          data-testid="vendor-cash-panel"
        >
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <div>
              <p className="eyebrow m-0 mb-0.5">Actual checkbook outlays</p>
              <h3 id={cashHeadingId} className="font-serif text-[20px] font-semibold m-0">
                {model.actualPayments.label}
              </h3>
            </div>
            <div className="font-mono-data text-[20px] font-semibold text-[var(--ink)]">
              {fmtUsd(model.actualPayments.totalUsd)}
            </div>
          </div>
          <VendorRowsTable rows={model.actualPayments.rows} caption={model.actualPayments.label} />
        </section>

        <section
          id={ceilingPanelId}
          role={isMobileTabs ? 'tabpanel' : undefined}
          tabIndex={isMobileTabs ? 0 : undefined}
          aria-labelledby={ceilingHeadingId}
          className={`dd-card p-4 sm:p-5 space-y-3 border-l-4 border-l-[var(--orange)] ${mobileTab === 'ceiling' ? 'block' : 'hidden sm:block'}`}
          data-testid="vendor-ceiling-panel"
        >
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <div>
              <p className="eyebrow m-0 mb-0.5">Upper contract limits — never added to payments</p>
              <h3 id={ceilingHeadingId} className="font-serif text-[20px] font-semibold m-0">
                {model.contractCeilings.label}
              </h3>
            </div>
            <div className="font-mono-data text-[20px] font-semibold text-[var(--orange-deep)]">
              {fmtUsd(model.contractCeilings.totalUsd)}
            </div>
          </div>
          <VendorRowsTable
            rows={model.contractCeilings.rows}
            caption={model.contractCeilings.label}
          />
        </section>
      </div>

      {(model.rebrandFootnote || model.chicagoBoardFootnote) && (
        <div className="text-[13px] text-[var(--ink-muted)] space-y-1">
          {model.rebrandFootnote && <p className="m-0">{model.rebrandFootnote}</p>}
          {model.chicagoBoardFootnote && <p className="m-0">{model.chicagoBoardFootnote}</p>}
        </div>
      )}

      {grantLinks.length > 0 && (
        <div className="dd-card p-4 sm:p-5 space-y-2">
          <h3 className="font-serif text-[18px] font-semibold m-0">
            Related nonprofit election grants (IRS 990)
          </h3>
          <ul className="list-none m-0 p-0 divide-y divide-[var(--line)] text-[14px]">
            {grantLinks.map((g, idx) => (
              <li key={`${g.funderName}-${g.recipientName}-${idx}`} className="py-1 flex flex-wrap items-center gap-x-2 gap-y-1">
                {g.funderUrl ? (
                  <a href={g.funderUrl} target="_blank" rel="noopener noreferrer" className="inline-flex items-center min-h-[44px] min-w-[44px] text-[var(--blue)] hover:underline">
                    {g.funderName} ↗
                  </a>
                ) : (
                  <span className="inline-flex items-center min-h-[44px]">{g.funderName}</span>
                )}
                <span aria-hidden="true">→</span>
                {g.recipientUrl ? (
                  <a href={g.recipientUrl} target="_blank" rel="noopener noreferrer" className="inline-flex items-center min-h-[44px] min-w-[44px] text-[var(--blue)] hover:underline">
                    {g.recipientName} ↗
                  </a>
                ) : (
                  <span className="inline-flex items-center min-h-[44px]">{g.recipientName}</span>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      {courtCases.length > 0 && (
        <div className="dd-card p-4 sm:p-5 space-y-2">
          <h3 className="font-serif text-[18px] font-semibold m-0">Related voting-rights court cases</h3>
          <ul className="list-none m-0 p-0 divide-y divide-[var(--line)] text-[14px]">
            {courtCases.map((c, idx) => (
              <li key={`${c.title}-${idx}`} className="py-1 flex flex-wrap items-center justify-between gap-2">
                <a href={c.href} target="_blank" rel="noopener noreferrer" className="inline-flex items-center min-h-[44px] text-[var(--blue)] hover:underline font-medium">
                  {c.title} ↗
                </a>
                <span className="text-[12px] text-[var(--ink-muted)]">{c.court}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}
