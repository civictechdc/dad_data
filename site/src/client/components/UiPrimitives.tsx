import React from 'react';
import { Link, useLocation } from 'react-router-dom';
import type { FindingCardSummary, PeerStatus, QuestionOverview, TopicCardData } from '../../server/types';
import { questionPath } from '../../server/topics';
import { checksWords, notListedWords } from '../../checks-words';
import { countyPath, statePath } from '../../places';
import { useArrowKeys } from '../arrow-keys';
import { PlaceText } from './PlaceText';

/** Anchor the screen-reader text to the link so it stays inside scrolling tables on phones. */
export function NewTabLink({ href, className, children }: { href: string; className: string; children: React.ReactNode }) {
  return (
    <a href={href} target="_blank" rel="noopener noreferrer" className={`relative ${className}`}>
      {children}{' '}
      <span aria-hidden="true">↗</span>
      <span className="sr-only"> (opens in new tab)</span>
    </a>
  );
}

export function Breadcrumb({
  parents = [],
  current,
  dark = false,
}: {
  parents?: readonly { to: string; label: string }[];
  current: string;
  dark?: boolean;
}) {
  return (
    <nav
      aria-label="Breadcrumb"
      className={`mb-4 flex flex-wrap items-center gap-x-2 text-[13px] font-mono-data ${dark ? 'text-[var(--on-night-muted)]' : 'text-[var(--ink-muted)]'}`}
    >
      {[{ to: '/', label: 'Home' }, ...parents].map(({ to, label }) => (
        <React.Fragment key={to}>
          <Link
            to={to}
            className={`inline-flex items-center min-h-[44px] min-w-[44px] ${dark ? 'text-[var(--on-night)] underline' : 'text-[var(--blue)] underline underline-offset-2'}`}
          >
            {label}
          </Link>
          <span aria-hidden="true">/</span>
        </React.Fragment>
      ))}
      <span aria-current="page">{current}</span>
    </nav>
  );
}

export function ShowNumbersToggle({
  open,
  onToggle,
  controlsId,
  dark = false,
}: {
  open: boolean;
  onToggle: () => void;
  controlsId?: string;
  dark?: boolean;
}) {
  return (
    <button
      type="button"
      onClick={onToggle}
      aria-expanded={open}
      aria-controls={controlsId}
      className={dark ? 'dd-btn dd-btn-dark-outline' : 'dd-btn dd-btn-secondary'}
    >
      <span
        aria-hidden="true"
        className="font-mono-data text-[13px] font-semibold px-1.5 py-0.5 rounded bg-[var(--paper-sunk)] text-[var(--ink)]"
      >
        #
      </span>
      <span>{open ? 'Hide the numbers' : 'Show the numbers'}</span>
    </button>
  );
}

export function ChecksAgree({
  finding,
  dark = false,
}: {
  finding: Pick<FindingCardSummary, 'kind' | 'checksAgree' | 'checksTotal' | 'checksNoData' | 'outsideAgree' | 'listed'>;
  dark?: boolean;
}) {
  const { checksAgree: agree, outsideAgree } = finding;
  if (finding.listed === false) {
    return (
      <span className={`font-mono-data text-[12px] ${dark ? 'text-[var(--on-night-muted)]' : 'text-[var(--ink-soft)]'}`}>
        {notListedWords(finding)}
      </span>
    );
  }
  // A check without data gets no dot: an empty one would read as a check that disagrees.
  const dots = Array.from({ length: finding.checksTotal - finding.checksNoData }, (_, i) => i < agree);
  return (
    <span className="inline-flex items-center gap-2 font-mono-data text-[12px]">
      <span className="inline-flex items-center gap-1" aria-hidden="true">
        {dots.map((filled, idx) => (
          <span
            key={idx}
            className="inline-block w-2 h-2 rounded-full"
            style={{
              backgroundColor: filled
                ? dark
                  ? 'var(--orange-on-night)'
                  : 'var(--orange)'
                : dark
                  ? 'var(--night-line)'
                  : 'var(--line-strong)',
            }}
          />
        ))}
      </span>
      <span className={dark ? 'text-[var(--on-night-muted)]' : 'text-[var(--ink-soft)]'}>
        {checksWords(finding)}{agree > 0 && outsideAgree === 0 ? ', all from one survey' : ''}
      </span>
    </span>
  );
}

export function StatusChip({
  status,
  label,
  dark = false,
}: {
  status: PeerStatus;
  label?: string;
  dark?: boolean;
}) {
  const text =
    label ||
    (status === 'higher'
      ? 'Higher than most'
      : status === 'lower'
        ? 'Lower than most'
        : status === 'not_reported'
          ? 'No number'
          : 'Typical');

  if (status === 'higher') {
    return (
      <span
        className="inline-flex items-center gap-1 whitespace-nowrap font-mono-data text-[12px] font-medium px-2 py-0.5 rounded"
        style={{
          backgroundColor: dark ? 'rgba(251, 146, 60, 0.16)' : 'var(--orange-soft)',
          color: dark ? 'var(--orange-on-night)' : 'var(--orange-deep)',
        }}
      >
        <span aria-hidden="true">↑</span>
        {text}
      </span>
    );
  }
  if (status === 'lower') {
    return (
      <span
        className="inline-flex items-center gap-1 whitespace-nowrap font-mono-data text-[12px] font-medium px-2 py-0.5 rounded"
        style={{
          backgroundColor: dark ? 'rgba(59, 130, 246, 0.18)' : 'var(--blue-soft)',
          color: dark ? '#93c5fd' : 'var(--blue-deep)',
        }}
      >
        <span aria-hidden="true">↓</span>
        {text}
      </span>
    );
  }
  if (status === 'not_reported') {
    return (
      <span
        className="inline-flex items-center font-mono-data text-[12px] font-medium px-2 py-0.5 rounded border border-dashed"
        style={{
          borderColor: dark ? 'var(--night-line)' : 'var(--ink-muted)',
          color: dark ? 'var(--on-night-muted)' : 'var(--ink-muted)',
        }}
      >
        {text}
      </span>
    );
  }
  return (
    <span
      className="inline-flex items-center font-mono-data text-[12px] font-medium px-2 py-0.5 rounded"
      style={{
        backgroundColor: dark ? 'var(--night-line)' : 'var(--neutral-tag)',
        color: dark ? 'var(--on-night)' : 'var(--ink-soft)',
      }}
    >
      {text}
    </span>
  );
}

export function FindingCard({
  finding,
  dark = false,
  showNumbers = false,
  onOpen,
}: {
  finding: FindingCardSummary;
  dark?: boolean;
  showNumbers?: boolean;
  onOpen?: () => void;
}) {
  return (
    <article
      className={`flex flex-col justify-between p-5 rounded-[6px] transition-colors ${
        dark
          ? 'bg-[var(--night-raised)] border border-[var(--night-line)] hover:border-[var(--orange-on-night)]'
          : 'bg-[var(--surface)] border border-[var(--line)] hover:border-[var(--ink-muted)]'
      }`}
    >
      <div>
        <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
          <span
            className="font-mono-data text-[12px] uppercase tracking-wider font-medium"
            style={{
              color:
                finding.kind === 'place'
                  ? dark
                    ? 'var(--orange-on-night)'
                    : 'var(--orange-deep)'
                  : dark
                    ? '#93c5fd'
                    : 'var(--blue-deep)',
            }}
          >
            {finding.kindLabel}
          </span>
          <span className={`font-mono-data text-[12px] ${dark ? 'text-[var(--on-night-muted)]' : 'text-[var(--ink-muted)]'}`}>
            {finding.stateAbbr ? (
              <Link
                to={finding.countyFips ? countyPath(finding.stateAbbr, finding.countyFips) : statePath(finding.stateAbbr)}
                className={`inline-flex items-center min-h-[24px] underline ${dark ? 'text-[var(--on-night)]' : 'text-[var(--blue)]'}`}
              >
                {finding.placeName}
              </Link>
            ) : (
              finding.placeName
            )}{' '}
            · {finding.year}
          </span>
        </div>

        <h3 className="font-serif text-[21px] leading-snug font-semibold m-0 mb-2">
          <Link
            to={`/findings/${finding.id}`}
            onClick={onOpen}
            className={`no-underline hover:underline ${dark ? 'text-[var(--on-night)]' : 'text-[var(--ink)]'}`}
          >
            {finding.title}
          </Link>
        </h3>

        <p className={`text-[15px] leading-relaxed m-0 mb-4 ${dark ? 'text-[var(--on-night-muted)]' : 'text-[var(--ink-soft)]'}`}>
          {finding.plainSentence}
        </p>

        {showNumbers && (
          <p
            className={`font-mono-data text-[12px] px-3 py-2 rounded mb-4 ${
              dark
                ? 'bg-[var(--night)] text-[var(--on-night)] border border-[var(--night-line)]'
                : 'bg-[var(--paper-sunk)] text-[var(--ink)] border border-[var(--line)]'
            }`}
          >
            {finding.technicalStat}
          </p>
        )}
      </div>

      <div className={`pt-3 border-t flex flex-wrap items-center justify-between gap-2 ${dark ? 'border-[var(--night-line)]' : 'border-[var(--line)]'}`}>
        <ChecksAgree finding={finding} dark={dark} />
        <Link
          to={`/findings/${finding.id}`}
          onClick={onOpen}
          className={`inline-flex items-center min-h-[44px] text-[14px] font-semibold no-underline hover:underline ${
            dark ? 'text-[var(--orange-on-night)]' : 'text-[var(--blue)]'
          }`}
        >
          <span aria-hidden="true">Read this finding →</span>
          <span className="sr-only">Read: {finding.title}</span>
        </Link>
      </div>
    </article>
  );
}

export function TopicCard({ topic, as: Heading = 'h3' }: { topic: TopicCardData; as?: 'h2' | 'h3' }) {
  return (
    <Link
      to={`/topics/${topic.slug}`}
      className="dd-card p-5 no-underline hover:border-[var(--ink)] transition-colors flex flex-col justify-between"
    >
      <div>
        <p className="font-mono-data text-[13px] text-[var(--ink-muted)] m-0 mb-2">{topic.name}</p>
        <Heading className="font-serif text-[22px] leading-snug font-semibold text-[var(--ink)] m-0 mb-2">
          {topic.title}
        </Heading>
        <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-3 leading-relaxed">{topic.shortDesc}</p>
        <p className="text-[14px] text-[var(--ink-muted)] m-0 mb-4">From {topic.sources}</p>
      </div>
      <p className="pt-3 border-t border-[var(--line)] m-0 font-mono-data text-[13px] font-semibold text-[var(--orange-deep)]">
        {topic.leadsLine}
      </p>
    </Link>
  );
}

export function QuestionCard({ question, as: Heading = 'h3' }: { question: QuestionOverview; as?: 'h2' | 'h3' }) {
  const n = question.findingCount;
  return (
    <Link
      to={questionPath(question.slug)}
      className="dd-card p-5 no-underline hover:border-[var(--ink)] transition-colors flex flex-col justify-between"
    >
      <div>
        <Heading className="font-serif text-[22px] leading-snug font-semibold text-[var(--ink)] m-0 mb-2">
          {question.title}
        </Heading>
        <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-4 leading-relaxed">{question.shortDesc}</p>
      </div>
      <div className="pt-3 border-t border-[var(--line)] flex flex-wrap items-center justify-between gap-2 font-mono-data text-[13px]">
        <span className="font-semibold text-[var(--orange-deep)]">{question.headlineStat}</span>
        <span className="text-[var(--ink-muted)]">
          {n === 0 ? 'No findings listed' : `${n} ${n === 1 ? 'finding' : 'findings'}`}
        </span>
      </div>
    </Link>
  );
}

export function UnknownsBox({
  items,
  explanations = [],
  heading = "What don't we know?",
  except,
  link,
}: {
  items: string[];
  explanations?: string[];
  heading?: string;
  /** The state the page is about, which needs no link. */
  except?: string | null;
  /** Where to find what the list says is missing here. */
  link?: { to: string; label: string };
}) {
  return (
    <section
      aria-label={heading}
      className="bg-[var(--paper-sunk)] border-l-4 border-[var(--ink)] rounded-r-[6px] p-5 sm:p-6"
    >
      <h2 className="font-serif text-[22px] font-semibold text-[var(--ink)] m-0 mb-3">
        {heading}
      </h2>
      <ul className="m-0 pl-5 space-y-2 text-[15px] text-[var(--ink-soft)]">
        {[...items, ...explanations].map((item, idx) => (
          <li key={idx} className="leading-relaxed">
            <PlaceText text={item} except={except} />
          </li>
        ))}
      </ul>
      {link && (
        <Link to={link.to} className="inline-flex items-center min-h-[44px] mt-1 text-[15px] font-semibold text-[var(--blue)] underline">
          {link.label}
        </Link>
      )}
    </section>
  );
}

export interface TabDefinition {
  id: string;
  label: string;
  count?: number;
}

export function AccessibleTabs({
  tabs,
  activeId,
  onChange,
  label,
}: {
  tabs: TabDefinition[];
  activeId: string;
  onChange: (id: string) => void;
  label: string;
}) {
  const arrowKeys = useArrowKeys(tabs.length, (i) => onChange(tabs[i]!.id));

  return (
    <div
      role="tablist"
      aria-label={label}
      // One row that scrolls sideways on a phone. Three rows that stay in view would cover a quarter of its screen.
      className="flex max-md:overflow-x-auto md:flex-wrap gap-1 border-b border-[var(--line)] bg-[var(--paper)] sticky top-[var(--header-height)] z-30 pt-2"
    >
      {tabs.map((tab, idx) => {
        const selected = tab.id === activeId;
        return (
          <button
            key={tab.id}
            {...arrowKeys(idx)}
            id={`tab-${tab.id}`}
            role="tab"
            type="button"
            aria-selected={selected}
            aria-controls={`panel-${tab.id}`}
            tabIndex={selected ? 0 : -1}
            onClick={() => onChange(tab.id)}
            className={`inline-flex items-center gap-2 min-h-[44px] px-4 max-md:px-3 max-md:shrink-0 max-md:whitespace-nowrap max-md:focus-visible:shadow-[inset_0_0_0_2px_var(--blue)] text-[15px] font-medium border-b-[3px] transition-colors cursor-pointer bg-transparent border-x-0 border-t-0 ${
              selected
                ? 'border-b-[var(--orange)] text-[var(--ink)] font-semibold'
                : 'border-b-transparent text-[var(--ink-soft)] hover:text-[var(--ink)]'
            }`}
          >
            <span>{tab.label}</span>
            {tab.count !== undefined && (
              <span className="font-mono-data text-[12px] px-1.5 py-0.5 rounded bg-[var(--paper-sunk)] text-[var(--ink-muted)]">
                {tab.count.toLocaleString('en-US')}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );
}

export function LoadingState({ message = 'Loading election records...' }: { message?: string }) {
  // As tall as the screen, so that the footer doesn't show first and then jump away.
  return (
    <div className="dd-container py-16 min-h-screen" role="status" aria-live="polite">
      <div className="dd-card p-8 max-w-xl">
        <p className="eyebrow m-0 mb-2">Loading</p>
        <p className="font-serif text-[22px] text-[var(--ink)] m-0 mb-2">{message}</p>
        <p className="text-[14px] text-[var(--ink-muted)] m-0">
          The first visit can take a few seconds while we read the public records.
        </p>
      </div>
    </div>
  );
}

/** Where an address leads nowhere. */
export function NotFound() {
  const { pathname } = useLocation();
  // Connecticut's eight old counties were real, and links to them are still around.
  const isOldCounty = /\/ct\/090(?:0[13579]|1[135])\/?$/i.test(pathname);
  return (
    <div className="dd-container py-16">
      <h1 className="font-serif text-[clamp(30px,4vw,42px)] font-semibold m-0 mb-3">
        {isOldCounty ? 'Connecticut’s records are now kept by planning region' : "We can't find that page"}
      </h1>
      <p className="text-[17px] text-[var(--ink-soft)] m-0 mb-6 max-w-[60ch]">
        {isOldCounty
          ? 'The Census Bureau replaced the state’s eight counties with nine planning regions in 2022, and we use those for every year.'
          : 'The address may have a typo, or the page may have moved.'}
      </p>
      <div className="flex flex-wrap gap-3">
        {isOldCounty && (
          <Link to="/places/ct" className="dd-btn dd-btn-primary">
            Find your planning region
          </Link>
        )}
        <Link to="/places" className={`dd-btn ${isOldCounty ? 'dd-btn-secondary' : 'dd-btn-primary'}`}>
          Find your county
        </Link>
        <Link to="/findings" className="dd-btn dd-btn-secondary">
          See all findings
        </Link>
        <Link to="/" className="dd-btn dd-btn-secondary">
          Go to the home page
        </Link>
      </div>
    </div>
  );
}

export function ErrorState({ message, onRetry }: { message: string; onRetry?: () => void }) {
  // Trying again can't bring back a page that isn't there.
  if (/not found$/i.test(message)) return <NotFound />;
  return (
    <div className="dd-container py-16" role="alert">
      <div className="dd-card p-8 max-w-xl border-l-4 border-l-[var(--orange)]">
        <p className="eyebrow m-0 mb-2 text-[var(--orange-deep)]">We couldn't load this page</p>
        <p className="text-[16px] text-[var(--ink)] m-0 mb-4">{message}</p>
        {onRetry && (
          <button type="button" onClick={onRetry} className="dd-btn dd-btn-primary">
            Try again
          </button>
        )}
      </div>
    </div>
  );
}
