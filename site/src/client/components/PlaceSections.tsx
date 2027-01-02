import { withArticle } from '../../place-name';
import React, { useState } from 'react';
import { Link } from 'react-router-dom';
import { JUDGMENT_NOTE } from '../../inconsistent';
import { joinWords } from '../../server/narrative';
import { TOPICS } from '../../server/topics';
import type { MeasureOption, StateDetailResponse, StateMeasureCompare } from '../../server/types';
import { formatCounts, formatWilsonCI, RANGE_NOTE } from '../../server/analytics';
import { formatPartialCoverageLabel, MeasureRangeBar } from './Charts';
import { LawListCredit } from './LawListCredit';
import { ShowData } from './ShowData';
import { NewTabLink, StatusChip } from './UiPrimitives';
import { MeasureLink, type MeasureView } from './PlaceText';
import { percent } from '../../percent';
import { safeHttpUrl } from '../../safe-url';

const FIRST_CHANGES = 6;
const FIRST_ERRORS = 5;

export const ELECTION_OFFICE_URL = 'https://www.usa.gov/state-election-office';

/** What a voter may want to do next, which this site can't do. */
export function VoterLinks() {
  return (
    <>
      <a href="https://www.usa.gov/confirm-voter-registration" className="dd-btn dd-btn-secondary">
        Check your registration
      </a>
      <a href={ELECTION_OFFICE_URL} className="dd-btn dd-btn-secondary">
        Find your election office
      </a>
    </>
  );
}

const CHANGE_KIND: Record<StateDetailResponse['changeLog'][number]['category'], { label: string; to: string }> = {
  law: { label: 'State rule', to: '/topics/laws' },
  eric: { label: 'Voter list sharing', to: '/topics/voter-rolls' },
  court: { label: 'Court case', to: '/topics/laws' },
};

function todayIso(): string {
  return new Date().toISOString().slice(0, 10);
}

/** True for a full date that has not arrived yet. */
export function isFutureDate(date: string): boolean {
  return /^\d{4}-\d{2}-\d{2}/.test(date) && date.slice(0, 10) > todayIso();
}

/** Says when the chosen measure has no data for the chosen year, and offers the nearest year that does. */
export function YearNotice({
  options,
  measureKey,
  year,
  onSwitch,
}: {
  options: MeasureOption[];
  measureKey: string;
  year: number;
  onSwitch: (year: number) => void;
}) {
  const option = options.find((o) => o.key === measureKey);
  if (!option || option.years.length === 0 || option.years.includes(year)) return null;
  const nearest = option.years.reduce((a, b) => (Math.abs(b - year) < Math.abs(a - year) ? b : a));
  const years = [...option.years].sort((a, b) => a - b);
  return (
    <div className="mb-4 bg-[var(--paper-sunk)] border border-[var(--line-strong)] rounded-[6px] p-3.5 flex flex-wrap items-center justify-between gap-3 text-[14px] text-[var(--ink-soft)]">
      <span>
        We don't have “{option.label}” for {year}. We have it for {joinWords(years.map(String))}.
      </span>
      <button type="button" onClick={() => onSwitch(nearest)} className="dd-btn dd-btn-secondary !py-1.5">
        Switch to {nearest}
      </button>
    </div>
  );
}

/** Unit-aware denominator label when an office reports active registered voters only (M6). */
function activeDenominatorLabel(unit: StateMeasureCompare['unit']): string {
  if (unit === 'dollars') return 'per active registered voter';
  // The number itself ends in "per 100,000".
  if (unit === 'per100k') return 'active voters';
  return 'of active registered voters';
}

/** One row per measure: plain sentence, where most places fall, and the value. */
export function MeasureList({
  measures,
  showNumbers,
  typicalLabel,
  view,
  hasCountyGrid,
  hasStateUnusualTotal,
}: {
  measures: StateMeasureCompare[];
  showNumbers: boolean;
  typicalLabel: string | ((measure: StateMeasureCompare) => string);
  /** Which places a measure's name leads to. */
  view: MeasureView;
  /** False for single-jurisdiction places like D.C. that do not render a county grid below. */
  hasCountyGrid?: boolean;
  /** True when a state renders both #unusual-state-numbers and #unusual-numbers below. */
  hasStateUnusualTotal?: boolean;
}) {
  const groups = TOPICS.map((t) => ({ topic: t, measures: measures.filter((m) => m.topicSlug === t.slug) })).filter(
    (g) => g.measures.length > 0,
  );
  return (
    <div className="dd-card divide-y divide-[var(--line)]">
      {groups.map((g) => (
        <section key={g.topic.slug} aria-label={g.topic.name} className="divide-y divide-[var(--line)]">
          <div className="px-4 sm:px-5 bg-[var(--paper-sunk)]">
            <Link
              to={`/topics/${g.topic.slug}`}
              className="inline-flex items-center min-h-[44px] font-mono-data text-[13px] font-semibold text-[var(--ink)] hover:underline"
            >
              {g.topic.name}
            </Link>
          </div>
          {g.measures.map((m) => (
        <div
          key={m.key}
          className="p-4 sm:p-5 grid grid-cols-1 md:grid-cols-[1.4fr_1fr_auto] gap-4 items-center"
        >
          <div>
            <div className="flex flex-wrap items-center gap-2 mb-1">
              <h3 className="font-semibold text-[15px] text-[var(--ink)] m-0">
                <MeasureLink measure={m.key} view={view}>{m.label}</MeasureLink>
              </h3>
              <StatusChip status={m.status} label={m.statusLabel} />
              {m.partialCoverage !== null && m.partialCoverage !== undefined && (
                <span
                  title={m.coverageNote ?? undefined}
                  className="inline-flex items-center font-mono-data text-[12px] font-medium px-2 py-0.5 rounded bg-[var(--paper-sunk)] text-[var(--orange-deep)] border border-[#f5b97d]"
                >
                  {formatPartialCoverageLabel(m.partialCoverage)}
                </span>
              )}
            </div>
            <p className="text-[14px] text-[var(--ink-soft)] m-0">
              {m.plainSentence.endsWith(' See why.') ? (
                <>
                  {m.plainSentence.slice(0, -' See why.'.length)}{' '}
                  <a
                    href={hasStateUnusualTotal && !m.stateSensitivityNote ? '#unusual-state-numbers' : '#unusual-numbers'}
                    className="text-[var(--blue)] underline"
                  >
                    See why.
                  </a>
                </>
              ) : (
                m.plainSentence
              )}
            </p>
            {view.level === 'state' && hasCountyGrid !== false && m.value === null && (m.missing === 'few_counties' || m.missing === 'few_towns' || m.missing === 'inconsistent') && (
              <p className="text-[13px] mt-1 mb-0">
                <a href="#county-grid-heading" className="text-[var(--blue)] underline">
                  {m.missing === 'few_towns' ? 'See town-by-town numbers below' : 'See county-by-county numbers below'}
                </a>
              </p>
            )}
            {m.spread && (
              <p className="text-[14px] text-[var(--ink-soft)] mt-1 mb-0">
                {m.spread.label}: <span className="font-mono-data">{m.spread.value}</span>
              </p>
            )}
            {showNumbers && (
              <p className="font-mono-data text-[12px] text-[var(--ink-muted)] mt-1 mb-0">
                {typeof typicalLabel === 'function' ? typicalLabel(m) : typicalLabel}: {m.formattedPeerMedian}
                {m.wilsonCI ? ` · likely range: ${formatWilsonCI(m.wilsonCI, m.unit)} (${RANGE_NOTE})` : ''}
                {m.numerator !== null && m.denominator !== null
                  ? ` · ${formatCounts(m.numerator, m.denominator, m.unit)}`
                  : ''}
                {m.countyRollupCompletenessTier === 'partial_dropped_mcds_material'
                  ? ' · missing whole towns'
                  : m.countyRollupCompletenessTier === 'partial_intra_county'
                    ? ` · ${m.partialAnswersExcluded ? 'some offices’ answers are missing or left out' : 'some offices left questions blank'}`
                    : ''}
              </p>
            )}
            {showNumbers && <ShowData lines={m.data} />}
          </div>
          <MeasureRangeBar
            value={m.value}
            peerMedian={m.peerMedian}
            peerP25={m.peerP25}
            peerP75={m.peerP75}
            status={m.status}
            partialCoverage={m.partialCoverage}
            coverageNote={m.coverageNote}
          />
          <div className={`font-mono-data font-semibold text-[var(--ink)] md:text-right min-w-[92px] md:max-w-[180px] ${m.value === null ? 'text-[14px]' : 'text-[18px]'}`}>
            {m.formattedValue}
            {m.activeOnly && m.value !== null && (
              <div className="text-[12px] font-normal text-[var(--ink-muted)]">
                {activeDenominatorLabel(m.unit)}
              </div>
            )}
            {m.partialCoverage !== null && m.partialCoverage !== undefined && (
              <div className="text-[12px] font-normal text-[var(--orange-deep)]">
                ~{Math.round(m.partialCoverage * 100)}% covered
              </div>
            )}
            {m.voterCoverage !== null && m.voterCoverage !== undefined && (m.partialCoverage === null || m.partialCoverage === undefined) && (
              <div className="text-[12px] font-normal text-[var(--ink-muted)]">
                Covers {percent(m.voterCoverage, 1)} of voters
              </div>
            )}
          </div>
        </div>
          ))}
        </section>
      ))}
      <p className="px-4 sm:px-5 py-3 m-0 text-[13px] text-[var(--ink-muted)]">
        {measures.some((m) => m.value !== null) && `Sources: ${[...new Set(measures.filter((m) => m.value !== null).map((m) => m.source))].join('; ')}. `}
        <Link to="/how-we-know#measures" className="text-[var(--blue)] underline">
          How each number is worked out
        </Link>
      </p>
    </div>
  );
}

/** The law or ruling behind a rule, linked where its address is safe. */
function LawLink({ law }: { law: { name: string; url: string } | undefined }) {
  const href = safeHttpUrl(law?.url);
  if (!law || (!href && !law.name)) return null;
  return (
    <div className="text-[13px] text-[var(--ink-soft)] break-words">
      {href ? <NewTabLink href={href} className="text-[var(--blue)] underline underline-offset-2">{law.name || href}</NewTabLink> : law.name}
    </div>
  );
}

export function RulesCard({
  stateName,
  rules,
  year,
}: {
  stateName: string;
  rules: StateDetailResponse['rules'];
  year: number;
}) {
  return (
    <section aria-labelledby="rules-heading" className="dd-card p-6">
      <h2 id="rules-heading" className="font-serif text-[24px] font-semibold m-0 mb-4">
        What were the rules in {year}?
      </h2>
      {rules.length === 0 ? (
        <p className="text-[14px] text-[var(--ink-soft)] m-0">We have no record of {stateName}'s voting rules for the {year} election.</p>
      ) : (
        <>
          <dl className="divide-y divide-[var(--line)] m-0">
            {rules.map((r) => (
              <div key={r.label} className="py-3 flex flex-col sm:flex-row sm:justify-between gap-1">
                <dt className="text-[14px] font-medium text-[var(--ink-soft)]">{r.label}</dt>
                <dd className="m-0 text-[14px] text-[var(--ink)] sm:text-right sm:max-w-[55%]">
                  {r.value}
                  <LawLink law={r.law} />
                  {r.since && <span className="block mt-1 font-medium text-[var(--orange-deep)]">{r.since}</span>}
                </dd>
              </div>
            ))}
          </dl>
          <p className="text-[13px] text-[var(--ink-muted)] mt-4 mb-0">
            {stateName} rules in effect for the {year} general election{rules.some((r) => r.since) ? ', and what has changed since' : ''}.{' '}
            {rules.some((r) => safeHttpUrl(r.law?.url)) && 'Each link goes to the law, order or court ruling behind the rule. '}
            Sources:{' '}
            {[...new Map(rules.map((r) => [r.source, r.table])).entries()].map(([source, table], i) => (
              <React.Fragment key={source}>
                {i > 0 && '; '}
                {table ? <Link to={`/data/${table}`} className="text-[var(--blue)] underline">{source}</Link> : source}
              </React.Fragment>
            ))}
            .{' '}
            <Link to="/topics/laws" className="text-[var(--blue)] underline">
              Rules and court cases in every state
            </Link>
            . For what counts in your case, such as a reason to vote by mail,{' '}
            <a href={ELECTION_OFFICE_URL} className="text-[var(--blue)] underline">
              ask your election office
            </a>
            .
          </p>
        </>
      )}
    </section>
  );
}

export function ChangesCard({
  stateName,
  changes,
  courtCaseTotal,
}: {
  stateName: string;
  changes: StateDetailResponse['changeLog'];
  courtCaseTotal: number;
}) {
  const [showAll, setShowAll] = useState(false);
  const cases = changes.filter((c) => c.category === 'court').length;
  return (
    <section aria-labelledby="changes-heading" className="dd-card p-6">
      <h2 id="changes-heading" className="font-serif text-[24px] font-semibold m-0 mb-4">
        Rule changes and court cases in {withArticle(stateName)}
      </h2>
      {changes.length === 0 ? (
        <p className="text-[14px] text-[var(--ink-soft)] m-0">
          We have no rule changes or court cases on record for {withArticle(stateName)}.
        </p>
      ) : (
        <ol className="list-none p-0 m-0 divide-y divide-[var(--line)]">
          {(showAll ? changes : changes.slice(0, FIRST_CHANGES)).map((ev, idx) => (
            <li key={idx} className="py-3">
              <div className="font-mono-data text-[12px] text-[var(--ink-muted)]">
                {isFutureDate(ev.date) ? `Takes effect ${ev.date}` : ev.date} ·{' '}
                <Link to={CHANGE_KIND[ev.category].to} className="text-[var(--blue)] underline underline-offset-2">
                  {ev.byCourt ? 'Court ruling' : CHANGE_KIND[ev.category].label}
                </Link>
              </div>
              <div className="font-medium text-[15px] text-[var(--ink)]">{ev.title}</div>
              {ev.detail && <div className="text-[13px] text-[var(--ink-soft)] break-words">{ev.detail}</div>}
              <LawLink law={ev.source} />
              {ev.ended && <div className="text-[13px] font-medium text-[var(--orange-deep)] mt-0.5">{ev.ended}.</div>}
            </li>
          ))}
        </ol>
      )}
      {changes.length > FIRST_CHANGES && (
        <button
          type="button"
          onClick={() => setShowAll((v) => !v)}
          aria-expanded={showAll}
          className="dd-btn dd-btn-secondary mt-3"
        >
          {showAll ? 'Show fewer' : `Show all ${changes.length}`}
        </button>
      )}
      {changes.some((c) => c.category === 'law') && <LawListCredit className="text-[13px] text-[var(--ink-muted)] mt-4 mb-0" />}
      {cases < courtCaseTotal && (
        <p className="text-[13px] text-[var(--ink-muted)] mt-4 mb-0">
          This list has every rule change on record, but only the {cases} newest of {courtCaseTotal.toLocaleString('en-US')} court cases.
          {/* The Federal Judicial Center's state is where the court sits, and suits against the federal government are filed in D.C. */}
          {stateName === 'District of Columbia' && ' Most of them name a federal agency or official, and many come from states and counties elsewhere. They were filed in D.C.’s federal court, but aren’t about D.C.’s own elections.'}
        </p>
      )}
    </section>
  );
}

export function KnownErrors({ place, errata }: { place: string; errata: StateDetailResponse['errata'] }) {
  const [showAll, setShowAll] = useState(false);
  if (errata.length === 0) return null;
  return (
    <section
      aria-labelledby="known-errors-heading"
      className="bg-[var(--paper-sunk)] border-l-4 border-[var(--orange)] p-5 rounded-r-[6px]"
    >
      <h2 id="known-errors-heading" className="font-serif text-[20px] font-semibold m-0 mb-2">
        Documented issues in the records for {withArticle(place)}
      </h2>
      <p className="mt-0 mb-3 text-[14px] text-[var(--ink-soft)]">
        {errata.some((e) => e.issue.includes(JUDGMENT_NOTE)) &&
          'Where it says “our judgment”, we can’t prove that the number is the wrong one. '}
        <Link to="/how-we-know#errata" className="text-[var(--blue)] underline">
          See every number behind this list
        </Link>
      </p>
      <ul className="m-0 pl-5 space-y-2 text-[14px] text-[var(--ink-soft)]">
        {(showAll ? errata : errata.slice(0, FIRST_ERRORS)).map((e, i) => (
          <li key={i}>
            <span className="font-mono-data text-[12px]">{e.year}</span> · {e.issue.replace(JUDGMENT_NOTE, '').trim()}
            {e.issue.includes(JUDGMENT_NOTE) && <em> Our judgment.</em>}
          </li>
        ))}
      </ul>
      {errata.length > FIRST_ERRORS && (
        <button
          type="button"
          onClick={() => setShowAll((v) => !v)}
          aria-expanded={showAll}
          className="dd-btn dd-btn-secondary mt-4"
        >
          {showAll ? 'Show fewer' : `Show all ${errata.length}`}
        </button>
      )}
    </section>
  );
}
