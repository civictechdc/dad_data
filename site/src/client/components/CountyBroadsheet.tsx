/**
 * Two-part panel: how voting went in a place, and who represents it in Congress (dd-fiqc).
 * Desktop: 2-column broadsheet ("Run by your county & state" vs "Your federal representative in Congress").
 * Mobile (390px): sticky 2-tab switcher ("How voting went" | "In Congress") with WAI-ARIA keyboard
 * navigation, 44px touch targets, verified SpicyGov / Congress sister links, and Federation Footer.
 */
import React, { useId, useState } from 'react';
import { Link } from 'react-router-dom';
import { buildDistrictSisterLinks } from '../../server/county-press-kit';
import { STATE_NAME_BY_ABBR } from '../../places';
import { useArrowKeys } from '../arrow-keys';
import { useMobileTabs } from '../use-mobile-tabs';
import { RecordLink } from './RecordLink';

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
  readonly allCountiesHref?: string;
  readonly postal?: { zip: string; districts: readonly { stateAbbr: string; code: string }[] };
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
  allCountiesHref,
  postal,
  ballotSlot,
}: CountyBroadsheetProps) {
  const uid = useId();
  const sectionHeadingId = `${uid}-broadsheet-heading`;
  const ballotHeadingId = `${uid}-ballot-heading`;
  const congressHeadingId = `${uid}-congress-heading`;
  const ballotPanelId = `${uid}-ballot-panel`;
  const congressPanelId = `${uid}-congress-panel`;

  const [activeTab, setActiveTab] = useState<'ballot' | 'congress'>('ballot');
  const isMobileTabs = useMobileTabs(767);
  const districts = postal?.districts ?? [{ stateAbbr, code: districtCode }];
  const multiple = postal && districts.length > 1;
  const links = districts.flatMap((d) => {
    const record = buildDistrictSisterLinks(d.stateAbbr, d.code, congress);
    return record ? [{ ...record, state: STATE_NAME_BY_ABBR.get(d.stateAbbr) ?? d.stateAbbr }] : [];
  });
  const lawmakers = new Map(links.map((link) => [link.spicyGovCongressUrl, link.state]));

  const tabs: ReadonlyArray<{ id: 'ballot' | 'congress'; label: string; controls: string }> = [
    { id: 'ballot', label: postal ? 'Your mail' : 'How voting went', controls: ballotPanelId },
    { id: 'congress', label: 'In Congress', controls: congressPanelId },
  ];

  const arrowKeys = useArrowKeys(tabs.length, (i) => setActiveTab(tabs[i]!.id));

  return (
    <section
      aria-labelledby={sectionHeadingId}
      className="space-y-5 min-w-0"
      data-testid="county-broadsheet"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div>
          <h2 id={sectionHeadingId} className="font-serif text-[26px] font-semibold m-0">
            Local elections &amp; federal representation for {postal ? `ZIP ${postal.zip}` : districtName}
          </h2>
        </div>
        {(postal || (hasSplitCounties && localMetrics.length > 0)) && (
          <span className="inline-flex items-center font-mono-data text-[12px] font-medium px-2 py-0.5 rounded bg-[var(--paper-sunk)] text-[var(--ink-soft)] border border-[var(--line)]">
            {postal ? 'ZIP-level postal data' : 'Estimated district range'}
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
              {...arrowKeys(idx)}
              id={`${uid}-tab-${tab.id}`}
              type="button"
              role="tab"
              aria-selected={selected}
              aria-controls={tab.controls}
              tabIndex={selected ? 0 : -1}
              onClick={() => setActiveTab(tab.id)}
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
            <p className="eyebrow m-0 mb-1">{postal ? 'Your mail' : 'How voting went'} · {postal ? `ZIP ${postal.zip}` : `${year} election`}</p>
            <h3 id={ballotHeadingId} className="font-serif text-[21px] font-semibold m-0">
              {postal ? 'How the mail runs' : 'Run by your county & state'}
            </h3>
            <p className="text-[14px] text-[var(--ink-soft)] m-0 mt-1">
              {postal
                ? localMetrics.length
                  ? 'The Postal Service reports these figures by mail delivery area.'
                  : 'We have no postal figures for this ZIP code.'
                : localMetrics.length === 0
                  ? 'We have no numbers for this district alone. Each county below has its own.'
                : hasSplitCounties
                  ? 'Election offices report by county or town. Where one is split between districts, we show an estimated range.'
                  : `Local election offices in ${stateName} reported these numbers for ${year}.`}
            </p>
          </header>

          {localMetrics.length > 0 && (
            <dl className="m-0 divide-y divide-[var(--line)]">
              {localMetrics.map((m) => (
                <div key={m.key} className="py-2.5 flex flex-wrap items-baseline justify-between gap-2">
                  <dt className="text-[14px] text-[var(--ink-soft)]">
                    {m.label}
                    {!postal && m.isEstimatedRange && (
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
                        Typical district: {m.peerMedian}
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
              {allCountiesHref && counties.length > MAX_BROADSHEET_COUNTIES && (
                <p className="m-0 text-[13px] text-[var(--ink-muted)] flex flex-wrap items-center gap-x-2">
                  <span>
                    Showing {MAX_BROADSHEET_COUNTIES} of {counties.length.toLocaleString('en-US')} counties.
                  </span>
                  <a
                    href={allCountiesHref}
                    className="inline-flex items-center min-h-[44px] text-[var(--blue)] underline underline-offset-2"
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
            <p className="eyebrow m-0 mb-1">{congress}th Congress</p>
            <h3 id={congressHeadingId} className="font-serif text-[21px] font-semibold m-0">
              {multiple ? `Federal representatives covering parts of ZIP ${postal.zip}` : 'Your federal representative in Congress'}
            </h3>
            <p className="text-[14px] text-[var(--ink-soft)] m-0 mt-1">
              {multiple
                ? 'Your street address determines your district. Find lawmakers by state or open a district record below.'
                : representativeName
                  ? `${representativeName} represents ${districtName} in the ${congress}th Congress.`
                  : `Find the representative for ${districtName} and see their committees, bills and hearings.`}
            </p>
          </header>

          {usesLaterLines && (
            <p className="text-[13px] text-[var(--ink-soft)] bg-[var(--paper-sunk)] rounded p-3 m-0">
              These lines are from the {congress}th Congress. In {year}, parts of this area may have
              been in a neighboring district.
            </p>
          )}

          {links.length > 0 ? (
            <div className="flex flex-col sm:flex-row flex-wrap gap-2.5">
              {[...lawmakers].map(([href, state]) => (
                <RecordLink key={href} href={href} className="dd-btn dd-btn-primary min-h-[44px]">
                  Find {state} lawmakers
                </RecordLink>
              ))}
              {links.map((link) => (
                <RecordLink key={link.slug} href={link.spicyGovDistrictUrl} className="dd-btn dd-btn-secondary min-h-[44px]">
                  Open {link.slug} on SpicyGov
                </RecordLink>
              ))}
            </div>
          ) : (
            <p className="text-[14px] text-[var(--ink-muted)] m-0">
              District links are unavailable for this code.
            </p>
          )}
        </section>
      </div>

      {/* Shared Federation Footer (replaces 28px top bar to preserve 44px mobile ergonomics) */}
      {links[0] && (
        <footer
          aria-label="Federation sister sites"
          className="border-t border-[var(--line)] pt-3 flex flex-wrap items-center gap-x-5 gap-y-2 text-[13px] text-[var(--ink-muted)]"
        >
          <span className="font-mono-data text-[12px] uppercase tracking-wider text-[var(--ink-soft)]">
            More on SpicyGov, a sister site:
          </span>
          {links[0].federationFooterLinks.map((link) => (
            <RecordLink key={link.href} href={link.href}>{link.label}</RecordLink>
          ))}
        </footer>
      )}
    </section>
  );
}
