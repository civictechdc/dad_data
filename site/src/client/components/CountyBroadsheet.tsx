/**
 * Split "My County, My Ballot, My Congress" Broadsheet component (dd-fiqc).
 * Desktop: 2-column broadsheet ("Run by your county & state" vs "Your federal representative in Congress").
 * Mobile (390px): sticky 2-tab switcher ("My Ballot" | "My Congress") with WAI-ARIA keyboard
 * navigation, 44px touch targets, verified SpicyGov / Congress sister links, and Federation Footer.
 */
import React, { useEffect, useId, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { buildDistrictSisterLinks } from '../../server/county-press-kit';

const MAX_BROADSHEET_COUNTIES = 6;

export interface BroadsheetMetricItem {
  readonly key: string;
  readonly label: string;
  readonly formattedValue: string;
  readonly formattedRange?: string | null;
  readonly peerMedian?: string | null;
  readonly isEstimatedRange?: boolean;
}

export interface BroadsheetCountyLink {
  readonly fips: string;
  readonly name: string;
  readonly stateAbbr: string;
  readonly detail?: string;
}

export interface CountyBroadsheetProps {
  readonly stateAbbr: string;
  readonly stateName: string;
  readonly districtCode: string;
  readonly districtName: string;
  readonly congress: number;
  readonly year: number;
  readonly hasSplitCounties: boolean;
  readonly usesLaterLines?: boolean;
  readonly representativeName?: string | null;
  readonly localMetrics: readonly BroadsheetMetricItem[];
  readonly counties?: readonly BroadsheetCountyLink[];
  readonly ballotSlot?: React.ReactNode;
}

export function CountyBroadsheet({
  stateAbbr,
  stateName,
  districtCode,
  districtName,
  congress,
  year,
  hasSplitCounties,
  usesLaterLines = false,
  representativeName = null,
  localMetrics,
  counties = [],
  ballotSlot,
}: CountyBroadsheetProps) {
  const uid = useId();
  const sectionHeadingId = `${uid}-broadsheet-heading`;
  const ballotHeadingId = `${uid}-ballot-heading`;
  const congressHeadingId = `${uid}-congress-heading`;
  const ballotPanelId = `${uid}-ballot-panel`;
  const congressPanelId = `${uid}-congress-panel`;

  const [activeTab, setActiveTab] = useState<'ballot' | 'congress'>('ballot');
  const [isMobileTabs, setIsMobileTabs] = useState(true);
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([]);

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return;
    const mq = window.matchMedia('(max-width: 767px)');
    const update = () => setIsMobileTabs(mq.matches);
    update();
    mq.addEventListener('change', update);
    return () => mq.removeEventListener('change', update);
  }, []);

  const sisterLinks = useMemo(
    () => buildDistrictSisterLinks(stateAbbr, districtCode, congress),
    [stateAbbr, districtCode, congress],
  );

  const tabs: ReadonlyArray<{ id: 'ballot' | 'congress'; label: string; controls: string }> = [
    { id: 'ballot', label: 'My Ballot', controls: ballotPanelId },
    { id: 'congress', label: 'My Congress', controls: congressPanelId },
  ];

  const handleTabKeyDown = (e: React.KeyboardEvent, idx: number) => {
    let next = idx;
    if (e.key === 'ArrowRight') next = (idx + 1) % tabs.length;
    else if (e.key === 'ArrowLeft') next = (idx - 1 + tabs.length) % tabs.length;
    else if (e.key === 'Home') next = 0;
    else if (e.key === 'End') next = tabs.length - 1;
    else return;
    e.preventDefault();
    const target = tabs[next];
    if (target) {
      setActiveTab(target.id);
      tabRefs.current[next]?.focus();
    }
  };

  return (
    <section
      aria-labelledby={sectionHeadingId}
      className="space-y-5 min-w-0"
      data-testid="county-broadsheet"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div>
          <p className="eyebrow m-0 mb-1">My County · My Ballot · My Congress</p>
          <h2 id={sectionHeadingId} className="font-serif text-[26px] font-semibold m-0">
            Local elections &amp; federal representation for {districtName}
          </h2>
        </div>
        {hasSplitCounties && (
          <span className="inline-flex items-center font-mono-data text-[12px] font-medium px-2 py-0.5 rounded bg-[var(--paper-sunk)] text-[var(--ink-soft)] border border-[var(--line)]">
            Estimated district range
          </span>
        )}
      </div>

      {/* Mobile sticky 2-tab bar (<768px, WAI-ARIA keyboard support, 44px touch targets, 390px safe) */}
      <div
        role="tablist"
        aria-label="Local ballot and Congress views"
        className="flex md:hidden sticky top-[var(--header-height)] z-20 bg-[var(--paper)] border-b border-[var(--line)] gap-1 pt-1"
      >
        {tabs.map((tab, idx) => {
          const selected = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              ref={(el) => {
                tabRefs.current[idx] = el;
              }}
              id={`${uid}-tab-${tab.id}`}
              type="button"
              role="tab"
              aria-selected={selected}
              aria-controls={tab.controls}
              tabIndex={selected ? 0 : -1}
              onClick={() => setActiveTab(tab.id)}
              onKeyDown={(e) => handleTabKeyDown(e, idx)}
              className={`flex-1 min-h-[44px] px-3 text-[15px] font-medium border-b-[3px] bg-transparent border-x-0 border-t-0 cursor-pointer ${
                selected
                  ? tab.id === 'ballot'
                    ? 'border-b-[var(--orange)] text-[var(--ink)] font-semibold'
                    : 'border-b-[var(--blue)] text-[var(--ink)] font-semibold'
                  : 'border-b-transparent text-[var(--ink-soft)]'
              }`}
            >
              {tab.label}
            </button>
          );
        })}
      </div>

      {/* 2-Column Desktop Broadsheet / Tabbed Mobile Panels (labeled by always-visible headings) */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-5 items-start min-w-0">
        <section
          id={ballotPanelId}
          role={isMobileTabs ? 'tabpanel' : undefined}
          tabIndex={isMobileTabs ? 0 : undefined}
          aria-labelledby={ballotHeadingId}
          className={`dd-card p-4 sm:p-5 space-y-4 min-w-0 ${activeTab === 'ballot' ? 'block' : 'hidden md:block'}`}
        >
          <header className="border-b border-[var(--line)] pb-3">
            <p className="eyebrow m-0 mb-1">My Ballot · {year} election</p>
            <h3 id={ballotHeadingId} className="font-serif text-[21px] font-semibold m-0">
              Run by your county &amp; state
            </h3>
            <p className="text-[14px] text-[var(--ink-soft)] m-0 mt-1">
              {hasSplitCounties
                ? 'Local election offices report by county or town, so split boundaries show an estimated district range.'
                : `Local administration metrics filed for ${stateName} offices in ${year}.`}
            </p>
          </header>

          {localMetrics.length > 0 && (
            <dl className="m-0 divide-y divide-[var(--line)]">
              {localMetrics.map((m) => (
                <div key={m.key} className="py-2.5 flex flex-wrap items-baseline justify-between gap-2">
                  <dt className="text-[14px] text-[var(--ink-soft)]">
                    {m.label}
                    {m.isEstimatedRange && (
                      <span className="ml-1.5 text-[12px] font-mono-data text-[var(--ink-muted)]">
                        (Estimated district range)
                      </span>
                    )}
                  </dt>
                  <dd className="m-0 font-mono-data text-[15px] font-semibold text-[var(--ink)] text-right">
                    <div>{m.formattedValue}</div>
                    {m.formattedRange && (
                      <div className="text-[12px] font-normal text-[var(--ink-muted)]">
                        {m.formattedRange}
                      </div>
                    )}
                    {m.peerMedian && (
                      <div className="text-[12px] font-normal text-[var(--ink-muted)]">
                        Typical: {m.peerMedian}
                      </div>
                    )}
                  </dd>
                </div>
              ))}
            </dl>
          )}

          {counties.length > 0 && (
            <div className="pt-2 border-t border-[var(--line)] space-y-1">
              <p className="eyebrow m-0">Local election offices here</p>
              <ul className="list-none m-0 p-0 divide-y divide-[var(--line)] text-[14px]">
                {counties.slice(0, MAX_BROADSHEET_COUNTIES).map((c) => (
                  <li key={c.fips} className="flex flex-wrap items-center justify-between gap-2">
                    <Link
                      to={`/places/${c.stateAbbr.toLowerCase()}/${c.fips}?year=${year}`}
                      className="inline-flex items-center min-h-[44px] text-[var(--blue)] hover:underline font-medium"
                    >
                      {c.name}, {c.stateAbbr}
                    </Link>
                    {c.detail && (
                      <span className="font-mono-data text-[12px] text-[var(--ink-muted)]">{c.detail}</span>
                    )}
                  </li>
                ))}
              </ul>
              {counties.length > MAX_BROADSHEET_COUNTIES && (
                <p className="m-0 text-[13px] text-[var(--ink-muted)] flex flex-wrap items-center gap-x-2">
                  <span>
                    Showing {MAX_BROADSHEET_COUNTIES} of {counties.length.toLocaleString('en-US')} counties.
                  </span>
                  <a
                    href="#district-counties-heading"
                    className="inline-flex items-center min-h-[44px] text-[var(--blue)] hover:underline"
                  >
                    See all {counties.length.toLocaleString('en-US')} counties below
                  </a>
                </p>
              )}
            </div>
          )}

          {ballotSlot && <div className="pt-3 border-t border-[var(--line)]">{ballotSlot}</div>}
        </section>

        <section
          id={congressPanelId}
          role={isMobileTabs ? 'tabpanel' : undefined}
          tabIndex={isMobileTabs ? 0 : undefined}
          aria-labelledby={congressHeadingId}
          className={`dd-card p-4 sm:p-5 space-y-4 min-w-0 ${activeTab === 'congress' ? 'block' : 'hidden md:block'}`}
        >
          <header className="border-b border-[var(--line)] pb-3">
            <p className="eyebrow m-0 mb-1">My Congress · {congress}th Congress</p>
            <h3 id={congressHeadingId} className="font-serif text-[21px] font-semibold m-0">
              Your federal representative in Congress
            </h3>
            <p className="text-[14px] text-[var(--ink-soft)] m-0 mt-1">
              {representativeName
                ? `${representativeName} represents ${districtName} in the ${congress}th Congress.`
                : `Inspect the sitting Representative, committee assignments, bills, and voting-rights hearings for ${districtName}.`}
            </p>
          </header>

          {usesLaterLines && (
            <p className="text-[13px] text-[var(--ink-soft)] bg-[var(--paper-sunk)] rounded p-3 m-0">
              These lines are from the {congress}th Congress. In {year}, parts of this area may have
              been in a neighboring district.
            </p>
          )}

          {sisterLinks ? (
            <div className="space-y-3">
              <div className="flex flex-col sm:flex-row flex-wrap gap-2.5">
                <a
                  href={sisterLinks.spicyGovCongressUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="dd-btn dd-btn-primary min-h-[44px]"
                >
                  Representative, committees &amp; bills ↗
                </a>
                <a
                  href={sisterLinks.spicyGovDistrictUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="dd-btn dd-btn-secondary min-h-[44px]"
                >
                  Open {sisterLinks.slug} on SpicyGov ↗
                </a>
              </div>

              <div className="pt-3 border-t border-[var(--line)] space-y-1">
                <p className="eyebrow m-0">Next questions across the public record</p>
                <ul className="list-none m-0 p-0 divide-y divide-[var(--line)] text-[14px]">
                  {sisterLinks.nextQuestions.map((q) => (
                    <li key={q.href}>
                      <a
                        href={q.href}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center min-h-[44px] text-[var(--blue)] hover:underline"
                      >
                        {q.label} ↗
                      </a>
                    </li>
                  ))}
                </ul>
              </div>
            </div>
          ) : (
            <p className="text-[14px] text-[var(--ink-muted)] m-0">
              District links are unavailable for this code.
            </p>
          )}
        </section>
      </div>

      {/* Shared Federation Footer (replaces 28px top bar to preserve 44px mobile ergonomics) */}
      {sisterLinks && (
        <footer
          aria-label="Federation sister sites"
          className="border-t border-[var(--line)] pt-3 flex flex-wrap items-center gap-x-5 gap-y-2 text-[13px] text-[var(--ink-muted)]"
        >
          <span className="font-mono-data text-[12px] uppercase tracking-wider text-[var(--ink-soft)]">
            Across the SpicyGov network:
          </span>
          {sisterLinks.federationFooterLinks.map((link) => (
            <a
              key={link.href}
              href={link.href}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center min-h-[44px] text-[var(--blue)] hover:underline"
            >
              {link.label} ↗
            </a>
          ))}
        </footer>
      )}
    </section>
  );
}
