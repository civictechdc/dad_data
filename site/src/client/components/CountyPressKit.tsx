/**
 * County Press Kit ("Verify & cite this data") modal/bottom-sheet drawer and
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
  PRESS_KIT_RANGE_LABEL,
  PRESS_KIT_RANGE_NOTE,
  PRESS_KIT_SOURCE_NOTE,
  type CountyPressKitInput,
  type GrantEntityLinks,
  type VendorLedgerEntry,
  type VendorPaymentInputRow,
} from '../../server/county-press-kit';
import { countyPath, statePath } from '../../places';
import { isWithinState } from '../../within-state';
import { useArrowKeys } from '../arrow-keys';
import { SortableTable } from './SortableTable';
import { useCopy } from '../use-copy';
import { useMobileTabs } from '../use-mobile-tabs';
import { RecordLink } from './RecordLink';
import { trackAction } from '../telemetry';
import { ERRATA_PATH, INTEGRITY_HEADING, NO_NOTICES } from '../../server/press-kit-integrity';
import wording from '../../../../wording.json' with { type: 'json' };

const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), summary, [tabindex]:not([tabindex="-1"])';

const COUNTY_PAYMENT_SCOPE = wording.mart_6_governance_finance_shocks.limitations.find((note) => note.includes('odd year'));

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

  const packet = useMemo(() => open ? buildCountyPressKit(input) : null, [open, input]);
  const markdown = useMemo(() => packet ? formatPressKitMarkdown(packet) : '', [packet]);
  const fileStem = `press-kit-${input.stateAbbr.toLowerCase()}-${input.countyFips}-${input.year}`;
  const itemId = `${input.stateAbbr.toLowerCase()}/${input.countyFips}`;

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
        onClick={() => {
          const next = !open;
          if (next) {
            trackAction({
              surface: 'county_press_kit',
              action_name: 'open_proof',
              item_id: itemId,
            });
          }
          setOpen(next);
        }}
        className="dd-btn dd-btn-secondary min-h-[44px]"
      >
        Verify &amp; cite this data
      </button>

      {packet && (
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
            className="w-full sm:max-w-3xl max-h-[88dvh] overflow-y-auto overscroll-contain bg-[var(--surface)] border-t-2 border-[var(--ink)] sm:border sm:border-[var(--line-strong)] rounded-t-[12px] sm:rounded-[8px] p-4 sm:p-6 space-y-4 text-left"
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

            <section aria-label={INTEGRITY_HEADING} className="space-y-2 text-[14px] wrap-anywhere">
              <h3 className="font-serif text-[18px] font-semibold m-0">{INTEGRITY_HEADING}</h3>
              {!packet.notices.length && !packet.errata.length && <p className="m-0">{NO_NOTICES}</p>}
              {packet.notices.map((notice) => (
                <div key={notice.label}>
                  <a href={notice.path} className="inline-flex items-center min-h-[44px] font-semibold underline text-[var(--blue)]">
                    {notice.label}
                  </a>
                  <ul className="m-0 pl-5 space-y-1">
                    {notice.details.map((detail, i) => <li key={i}>{detail}</li>)}
                  </ul>
                </div>
              ))}
              {packet.errata.map((e, i) => (
                <div key={i}>
                  <a href={ERRATA_PATH} className="inline-flex max-w-full items-center min-h-[44px] underline text-[var(--blue)]">
                    See the reporting error for {e.year} ({e.item})
                  </a>
                  <p className="m-0">{e.issue} ({e.basis || 'Basis unavailable'})</p>
                  <p className="m-0 text-[var(--ink-soft)]">Source: {e.source}</p>
                </div>
              ))}
            </section>

            <p className="m-0 text-[14px] text-[var(--ink-soft)]">{PRESS_KIT_SOURCE_NOTE}</p>
            {packet.measures.some((m) => m.formattedWilsonCI) && <p className="mt-2 mb-0 text-[14px] text-[var(--ink-soft)]">{PRESS_KIT_RANGE_NOTE}</p>}
            <div className="font-mono-data text-[12px] text-[var(--ink-soft)] break-all">
              {packet.activeReleaseId && (
                <div>
                  <strong className="text-[var(--ink)]">Release:</strong> {packet.activeReleaseId}
                </div>
              )}
              {packet.sourceDatasets.length > 0 && (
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
                onClick={() => {
                  trackAction({
                    surface: 'county_press_kit',
                    action_name: 'copy_citation',
                    item_id: itemId,
                  });
                  void copy(markdown);
                }}
                className="dd-btn dd-btn-primary min-h-[44px]"
              >
                {copyResult === 'copied' ? 'Copied citation packet' : 'Copy Markdown packet'}
              </button>
              <button
                type="button"
                onClick={() => {
                  trackAction({
                    surface: 'county_press_kit',
                    action_name: 'export_data',
                    item_id: itemId,
                    filters: 'format=md',
                  });
                  triggerDownload(`${fileStem}.md`, markdown, 'text/markdown;charset=utf-8');
                }}
                className="dd-btn dd-btn-secondary min-h-[44px]"
              >
                Download Markdown
              </button>
              <button
                type="button"
                onClick={() => {
                  trackAction({
                    surface: 'county_press_kit',
                    action_name: 'export_data',
                    item_id: itemId,
                    filters: 'format=csv',
                  });
                  triggerDownload(`${fileStem}.csv`, formatPressKitCsv(packet), 'text/csv;charset=utf-8');
                }}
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
                    <th scope="col">Count (out of total)</th>
                    <th scope="col">{PRESS_KIT_RANGE_LABEL}</th>
                    <th scope="col">Typical peer</th>
                    <th scope="col">Filing status</th>
                    <th scope="col">Source table and SHA-256</th>
                  </tr>
                </thead>
                <tbody>
                  {packet.measures.map((m) => (
                    <tr key={m.key}>
                      <th scope="row">{m.label}</th>
                      <td className="font-mono-data">{m.formattedValue}</td>
                      <td className="font-mono-data">{m.exactFraction}</td>
                      <td className="font-mono-data">{m.formattedWilsonCI ?? '—'}</td>
                      <td className="font-mono-data">
                        {m.formattedPeerMedian}
                        {isWithinState(m.key) && m.formattedPeerMedian !== 'Too few to compare' && (
                          <span className="block text-[11px] font-sans text-[var(--ink-muted)]">in state</span>
                        )}
                      </td>
                      <td>
                        {m.filingStatus}
                        {m.coverageNote && <p className="m-0 mt-1 whitespace-normal">{m.coverageNote}</p>}
                        {m.mailGapNote && <p className="m-0 mt-1 whitespace-normal">{m.mailGapNote}</p>}
                      </td>
                      <td className="font-mono-data text-[12px]">
                        {m.sourceTableAlias ?? 'Unavailable'}
                        <div className="break-all whitespace-normal min-w-44">{m.sourceTableSha256 ?? PRESS_KIT_FALLBACK_MANIFEST_NOTE}</div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {packet.wordingLimitations.length > 0 && (
              <div className="space-y-1.5 wrap-anywhere">
                <h3 className="font-serif text-[16px] font-semibold m-0">What don&apos;t we know?</h3>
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
              className="w-full font-mono-data text-[12px] p-2.5 rounded bg-[var(--paper)] border border-[var(--ink-muted)] text-[var(--ink-soft)]"
            />
          </section>
        </div>
      )}
    </div>
  );
}

const VENDOR_ROWS_AT_FIRST = 15;
const VALID_STATE_CODE_RE = /^[A-Z]{2}$/i;

/** Some records name their source only by a file's code, such as "sf_socrata_n9pm_xkyq". */
const portalName = (portal?: string | null) => (!portal ? 'Not recorded' : /_/.test(portal) ? 'Public spending record' : portal);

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
          // Second, so that a phone shows it without scrolling sideways.
          { label: 'Amount', value: (r) => r.amountUsd },
          { label: 'Payer', value: (r) => `${r.payer}, ${r.stateAbbr}` },
          { label: 'Year', value: (r) => r.year },
          { label: 'Source', value: (r) => portalName(r.sourcePortal) },
        ]}
        rows={[...rows]}
      >
        {(r, idx) => (
          <tr key={`${r.vendorName}-${r.payer}-${r.year}-${idx}`}>
            <th scope="row">
              {r.entityUrl ? <RecordLink href={r.entityUrl}>{r.vendorName}</RecordLink> : r.vendorName}
              {r.isLibertyVoteRebrand && (
                <div className="text-[12px] text-[var(--ink-muted)] font-normal">Dominion until October 2025</div>
              )}
            </th>
            <td className="font-mono-data font-semibold">{fmtUsd(r.amountUsd)}</td>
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
            <td>
              {r.sourcePortalUrl
                ? <RecordLink href={r.sourcePortalUrl}>{portalName(r.sourcePortal)}</RecordLink>
                : portalName(r.sourcePortal)}
            </td>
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
 * Archival vendor ledger.
 * Strictly separates money paid from contract limits (never summed),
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
  const isMobileTabs = useMobileTabs(639);
  const model = useMemo(() => buildVendorLedger(rows, portalCount), [rows, portalCount]);

  const tabIds: ReadonlyArray<{ id: 'cash' | 'ceiling'; label: string; controls: string }> = [
    { id: 'cash', label: model.cashLabel, controls: cashPanelId },
    { id: 'ceiling', label: 'Contract maximums', controls: ceilingPanelId },
  ];

  const arrowKeys = useArrowKeys(tabIds.length, (i) => setMobileTab(tabIds[i]!.id));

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
        <p className="text-[14px] text-[var(--ink-soft)] m-0 max-w-[75ch]">
          This ledger shows the year on each record. In the{' '}
          <Link to="/data/mart-6-governance-finance-shocks" className="text-[var(--blue)] underline">
            county totals
          </Link>, we group records by election cycle. {COUNTY_PAYMENT_SCOPE}
        </p>
      </header>

      {/* Mobile (<640px) keyboard-accessible separated tabs */}
      <div className="flex sm:hidden gap-2" role="tablist" aria-label="Vendor spending categories">
        {tabIds.map((t, idx) => {
          const selected = mobileTab === t.id;
          return (
            <button
              key={t.id}
              {...arrowKeys(idx)}
              id={`${uid}-tab-${t.id}`}
              type="button"
              role="tab"
              aria-selected={selected}
              aria-controls={t.controls}
              tabIndex={selected ? 0 : -1}
              onClick={() => setMobileTab(t.id)}
              className={`dd-btn flex-1 min-h-[44px] py-2 min-w-0 whitespace-normal text-[13px] ${selected ? 'dd-btn-primary' : 'dd-btn-secondary'}`}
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
          <div>
            <p className="eyebrow m-0 mb-0.5">From public checkbooks</p>
            <h3 id={cashHeadingId} className="font-serif text-[20px] font-semibold m-0">
              {model.actualPayments.label}
            </h3>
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
          <div>
            <p className="eyebrow m-0 mb-0.5">The most a contract allows</p>
            <h3 id={ceilingHeadingId} className="font-serif text-[20px] font-semibold m-0">
              {model.contractCeilings.label}
            </h3>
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
                  <RecordLink href={g.funderUrl}>{g.funderName}</RecordLink>
                ) : (
                  <span className="inline-flex items-center min-h-[44px]">{g.funderName}</span>
                )}
                <span aria-hidden="true">→</span>
                {g.recipientUrl ? (
                  <RecordLink href={g.recipientUrl}>{g.recipientName}</RecordLink>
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
          <h3 className="font-serif text-[18px] font-semibold m-0">Court cases about election funding</h3>
          <ul className="list-none m-0 p-0 divide-y divide-[var(--line)] text-[14px]">
            {courtCases.map((c, idx) => (
              <li key={`${c.title}-${idx}`} className="py-1 flex flex-wrap items-center justify-between gap-2">
                <RecordLink href={c.href}>{c.title}</RecordLink>
                <span className="text-[12px] text-[var(--ink-muted)]">{c.court}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}
