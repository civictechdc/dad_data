import { possibleExplanations, voteCountExplanation } from '../../server/epistemic-signals';
import { AuditabilityBackdrop } from '../components/AuditabilityBackdrop';
import { withArticle } from '../../place-name';
import { isWithinState } from '../../within-state';
import React, { useEffect, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { api } from '../api';
import type { StateDetailResponse } from '../../server/types';
import { ChangedBox, Count, InconsistentBox, UnusualBox } from '../components/Inconsistent';
import { ApiLink } from '../components/ApiLink';
import {
  ErrorState,
  FindingCard,
  LoadingState,
  NewTabLink,
  ShowNumbersToggle,
  StatusChip,
  UnknownsBox,
} from '../components/UiPrimitives';
import { CompanionDatasets } from '../components/DataPanels';
import { ChangesCard, KnownErrors, MeasureList, RulesCard, VoterLinks, YearNotice } from '../components/PlaceSections';
import { YearOptions } from '../components/YearOptions';
import { EAVS_SENTINEL_LABELS } from '../../server/analytics';
import { UNUSUAL } from '../../inconsistent';
import { SHOW_LIVE_WAIT_TIMES, TERRITORIES, TOPIC_BY_SLUG } from '../../server/topics';
import { usePageTitle } from '../site';
import { useLatest } from '../use-latest';
import { percent } from '../../percent';

const placeKind = (abbr: string) => (abbr === 'DC' ? 'Federal district' : TERRITORIES.includes(abbr) ? 'Territory' : 'State');

export function StatePage({ initialData = null }: { initialData?: StateDetailResponse | null } = {}) {
  const { state = '' } = useParams();
  const [searchParams, setSearchParams] = useSearchParams();
  const yearParam = Number(searchParams.get('year')) || undefined;
  const measureParam = searchParams.get('measure') || undefined;

  const [data, setData] = useState<StateDetailResponse | null>(initialData);
  const [error, setError] = useState<string | null>(null);
  const latest = useLatest();
  const [showNumbers, setShowNumbers] = useState(false);
  usePageTitle(data?.stateName ?? null);

  const load = () => {
    setError(null);
    latest(api.getStateDetail(state, yearParam, measureParam), setData, setError);
  };

  useEffect(() => {
    load();
  }, [state, yearParam, measureParam]);

  if (error) return <ErrorState message={error} onRetry={load} />;
  if (!data || data.stateAbbr.toLowerCase() !== state.toLowerCase()) return <LoadingState message={'Loading this state...'} />;

  const latestYear = Math.max(...data.availableYears);
  const hasGridNumbers = data.countyGrid.some((c) => c.status !== 'not_reported');
  // Alaska and Puerto Rico report as a whole, so no measure has numbers of their areas.
  const hasAnyGrid = hasGridNumbers || !data.noAreaNumbers;
  const areas = data.kpis.countyCount > 1 ? ` · ${data.kpis.countyCount} county areas` : '';
  const gridTopic = TOPIC_BY_SLUG[data.measureOptions.find((o) => o.key === data.measureKey)?.topicSlug ?? ''];

  const updateQuery = (next: { year?: number; measure?: string }) => {
    const sp = new URLSearchParams(searchParams);
    if (next.year) sp.set('year', String(next.year));
    if (next.measure) sp.set('measure', next.measure);
    setSearchParams(sp);
  };

  const activeMeasure = data.measures.find((measure) => measure.key === data.measureKey && measure.value !== null);
  const explanations = [...new Set([
    ...voteCountExplanation(data.auditability),
    ...(activeMeasure ? possibleExplanations(activeMeasure.key, undefined, activeMeasure.value) : []),
    ...(data.unusual?.explanations ?? []),
    ...(data.unusualTotal?.explanations ?? []),
  ])];

  return (
    <div>
      {/* State header */}
      <header className="border-b border-[var(--line)] py-10 sm:py-12">
        <div className="dd-container">
          <nav aria-label="Breadcrumb" className="text-[13px] font-mono-data text-[var(--ink-muted)] mb-4 flex gap-2">
            <Link to="/places" className="text-[var(--blue)] underline underline-offset-2">
              Places
            </Link>
            <span aria-hidden="true">/</span>
            <span>{data.stateName}</span>
          </nav>

          <div className="flex flex-wrap items-start justify-between gap-4 mb-5">
            <div>
              <p className="eyebrow m-0 mb-2">
                {placeKind(data.stateAbbr)}
                {areas}
                {data.isStatisticalCountyRollupState && ' (grouped from town reports)'} · {data.year}
              </p>
              <h1 className="font-serif text-[clamp(32px,4.5vw,46px)] font-semibold m-0 mb-3">
                {data.stateName}
              </h1>
              <p className="text-[17px] text-[var(--ink-soft)] m-0 max-w-[66ch]">
                {data.summarySentence}
              </p>
              {data.newestTurnout && (
                <>
                  <p className="text-[15px] text-[var(--ink-soft)] mt-3 mb-0 max-w-[66ch]">
                    {data.newestTurnout.text}
                  </p>
                  <p className="text-[15px] mt-1 mb-0 flex flex-wrap gap-x-4">
                    <Link to="/topics/votes#panel-newest-turnout-heading" className="inline-flex items-center min-h-[44px] text-[var(--blue)] underline underline-offset-2">
                      Every state
                    </Link>
                    <NewTabLink href={data.newestTurnout.source.href} className="inline-flex items-center min-h-[44px] text-[var(--blue)] underline underline-offset-2">
                      {data.newestTurnout.source.label}
                    </NewTabLink>
                  </p>
                </>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-3">
              <div>
                <label htmlFor="state-year-select" className="sr-only">
                  Election year
                </label>
                <select
                  id="state-year-select"
                  value={data.year}
                  onChange={(e) => updateQuery({ year: Number(e.target.value) })}
                  className="dd-select font-mono-data"
                >
                  <YearOptions years={data.availableYears} toCome={data.yearToCome} />
                </select>
              </div>
              <ShowNumbersToggle open={showNumbers} onToggle={() => setShowNumbers((v) => !v)} />
            </div>
          </div>

          <div className="grid grid-cols-2 lg:grid-cols-4 gap-3 pt-2">
            <div className="dd-card p-4">
              <div className="eyebrow">Reporting score</div>
              <div className="font-serif text-[28px] font-semibold text-[var(--ink)] mt-1">
                {data.kpis.reportingPct !== null ? percent(data.kpis.reportingPct) : 'Not scored'}
              </div>
              <div className="font-mono-data text-[12px] text-[var(--ink-muted)]">
                Share of the survey's main questions answered
              </div>
            </div>
            <div className="dd-card p-4">
              <div className="eyebrow">Registered voters</div>
              <div className="font-serif text-[28px] font-semibold text-[var(--ink)] mt-1">
                <Count>{data.kpis.shown.registered}</Count>
              </div>
              <div className="font-mono-data text-[12px] text-[var(--ink-muted)]">
                {data.kpis.shown.registered === EAVS_SENTINEL_LABELS.not_applicable
                  ? 'No voter registration in this state'
                  : data.kpis.shown.registered === EAVS_SENTINEL_LABELS.not_available
                    ? `Marked “not available” in ${data.year}`
                    : data.kpis.shown.activeOnly ?? `On the list in ${data.year}, with inactive voters where offices count them`}
              </div>
            </div>
            <div className="dd-card p-4">
              <div className="eyebrow">Ballots cast</div>
              <div className="font-serif text-[28px] font-semibold text-[var(--ink)] mt-1">
                <Count>{data.kpis.shown.ballots}</Count>
              </div>
              <div className="font-mono-data text-[12px] text-[var(--ink-muted)]">
                In the {data.year} election, by the federal survey
              </div>
            </div>
            <div className="dd-card p-4">
              <div className="eyebrow">County areas</div>
              <div className="font-serif text-[28px] font-semibold text-[var(--ink)] mt-1">
                {data.kpis.countyCount}
              </div>
            </div>
          </div>

          {data.inconsistent && <InconsistentBox data={data.inconsistent} year={data.year} stateName={data.stateName} />}
          {data.changed && <ChangedBox data={data.changed} year={data.year} />}

          {data.governanceBanner && (
            <div
              role="note"
              aria-label="How elections are administered"
              className="mt-5 bg-[var(--paper-sunk)] border-l-4 border-[var(--blue)] p-4 rounded-r-[6px] text-[14px] text-[var(--ink-soft)] flex flex-wrap items-center justify-between gap-3"
            >
              <p className="m-0 max-w-[74ch]">{data.governanceBanner}</p>
              {data.vcuAvailable && (
                <Link
                  to={`/explore?level=town&state=${data.stateAbbr}&year=${data.year}`}
                  className="dd-btn dd-btn-secondary !py-1.5 text-[13px] whitespace-nowrap"
                >
                  Explore cities and towns →
                </Link>
              )}
            </div>
          )}
        </div>
      </header>

      <div className="dd-container py-10 space-y-12">
        <section aria-labelledby="state-findings-heading">
          <h2 id="state-findings-heading" className="font-serif text-[28px] font-semibold m-0 mb-2">
            {data.year === latestYear ? `What stands out in ${withArticle(data.stateName)}?` : `What stood out in ${withArticle(data.stateName)} in ${latestYear}?`}
          </h2>
          {data.findingsNote && <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-2">{data.findingsNote}</p>}
          {data.findings.length > 0 ? (
            <>
              <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-5">
                {data.findings.length > 1 && 'Ranked by how many comparisons they stand out in. '}
                <Link to="/how-we-know" className="text-[var(--blue)] underline">
                  How this works
                </Link>
              </p>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
                {data.findings.map((f) => (
                  <FindingCard key={f.id} finding={f} showNumbers={showNumbers} />
                ))}
              </div>
            </>
          ) : (
            <p className="text-[15px] text-[var(--ink-soft)] m-0">
              We list a number only if it is unusual next to similar counties and also stands out in more than half of our other comparisons.
              {hasGridNumbers && data.countyGrid.length > 1 && ' You can still compare every county below.'}
            </p>
          )}
        </section>

        {/* How this state compares */}
        <section aria-labelledby="state-measures-heading">
          <h2 id="state-measures-heading" className="font-serif text-[28px] font-semibold m-0 mb-2">
            How does {withArticle(data.stateName)} compare in {data.year}?
          </h2>
          <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-5">
            The shaded bar is where the middle half of states fall. The line is the typical state.
            {data.measures.some((m) => isWithinState(m.key) && m.value !== null) &&
              ' Election spending is not compared across states.'}
          </p>
          <MeasureList
            measures={data.measures}
            showNumbers={showNumbers}
            typicalLabel="Typical state"
            view={{ level: 'state', year: data.year }}
            hasCountyGrid={data.countyGrid.length > 1}
            hasStateUnusualTotal={Boolean(data.unusualTotal && data.unusual)}
          />
          {data.unusualTotal && (
            <UnusualBox
              id={data.unusual ? 'unusual-state-numbers' : 'unusual-numbers'}
              data={data.unusualTotal}
              year={data.year}
              stateName={data.stateName}
            />
          )}
          {data.unusual && <UnusualBox id="unusual-numbers" data={data.unusual} year={data.year} stateName={data.stateName} />}
        </section>

        {/* County grid. A state with one county, such as D.C., has nothing to compare inside it. */}
        {data.countyGrid.length > 1 && <section aria-labelledby="county-grid-heading">
          <div className="flex flex-wrap items-end justify-between gap-4 mb-4">
            <div>
              <h2 id="county-grid-heading" className="font-serif text-[28px] font-semibold m-0">
                {data.isStatisticalCountyRollupState
                  ? `County areas in ${data.stateName} (grouped from town reports)`
                  : hasGridNumbers
                    ? 'Which counties stand out?'
                    : `The county areas of ${data.stateName}`}
              </h2>
              <p className="text-[15px] text-[var(--ink-soft)] mt-1 mb-0">
                {hasAnyGrid ? `Each square is a county. ${data.gridSentence}` : `The federal survey has no ${data.year} numbers for single areas here, only for ${withArticle(data.stateName)} as a whole. Each area still has a page.`}
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {data.vcuAvailable && (
                <Link
                  to={`/explore?level=town&state=${data.stateAbbr}&year=${data.year}`}
                  className="dd-btn dd-btn-secondary !py-1.5 text-[13px]"
                >
                  See every city and town →
                </Link>
              )}
              {hasAnyGrid && <label htmlFor="county-grid-measure" className="sr-only">
                Measure for the county squares
              </label>}
              {hasAnyGrid && <select
                id="county-grid-measure"
                value={data.measureKey}
                onChange={(e) => updateQuery({ measure: e.target.value })}
                className="dd-select"
              >
                {data.measureOptions.map((opt) => (
                  <option key={opt.key} value={opt.key}>
                    {opt.label}
                  </option>
                ))}
              </select>}
            </div>
          </div>

          <YearNotice
            options={data.measureOptions}
            measureKey={data.measureKey}
            year={data.year}
            onSwitch={(year) => updateQuery({ year })}
          />

          <div className="tile-grid-compact">
            {data.countyGrid.map((c) => {
              const isHigh = c.status === 'higher';
              const isLow = c.status === 'lower';
              const isMissing = c.status === 'not_reported';
              return (
                <Link
                  key={c.fips}
                  to={`/places/${data.stateAbbr.toLowerCase()}/${c.fips}?year=${data.year}`}
                  className="p-3 rounded-[5px] no-underline transition-colors flex flex-col justify-between min-h-[76px]"
                  style={{
                    backgroundColor: isHigh
                      ? 'var(--orange-soft)'
                      : isLow
                        ? 'var(--blue-soft)'
                        : isMissing
                          ? 'var(--paper)'
                          : 'var(--surface)',
                    border: isMissing
                      ? '1.5px dashed var(--ink-muted)'
                      : isHigh
                        ? '1px solid #f5b97d'
                        : isLow
                          ? '1px solid #93c5fd'
                          : '1px solid var(--line)',
                    color: 'var(--ink)',
                  }}
                >
                  <div className="flex items-start justify-between gap-1">
                    <span className="text-[14px] font-medium leading-tight">{c.countyName}</span>
                    {isHigh && (
                      <span
                        aria-label="Higher than most"
                        className="font-mono-data text-[13px] font-bold text-[var(--orange-deep)]"
                      >
                        ↑
                      </span>
                    )}
                    {isLow && (
                      <span
                        aria-label="Lower than most"
                        className="font-mono-data text-[13px] font-bold text-[var(--blue-deep)]"
                      >
                        ↓
                      </span>
                    )}
                  </div>
                  <div className="font-mono-data text-[13px] font-semibold mt-2 text-[var(--ink-soft)]">
                    {hasAnyGrid && c.formattedValue}
                    {c.usesUnusual && (
                      <span className="block text-[12px] font-normal text-[var(--ink-muted)]">
                        {UNUSUAL}
                      </span>
                    )}
                    {c.partialCoverage !== null && c.partialCoverage !== undefined && (
                      <span
                        title={c.coverageNote ?? undefined}
                        className="block text-[12px] font-normal text-[var(--orange-deep)]"
                      >
                        ~{Math.round(c.partialCoverage * 100)}% of voters
                      </span>
                    )}
                  </div>
                </Link>
              );
            })}
          </div>
          {hasAnyGrid && <ul className="list-none m-0 mt-4 p-0 flex flex-wrap gap-x-5 gap-y-2 text-[13px] text-[var(--ink-soft)]" aria-label="What the squares mean">
            <li>{isWithinState(data.measureKey) ? '↑ Higher than most in the state' : '↑ Higher than most similar counties'}</li>
            <li>No mark: typical</li>
            <li>{isWithinState(data.measureKey) ? '↓ Lower than most in the state' : '↓ Lower than most'}</li>
            <li>Dashed: no usable number</li>
          </ul>}

          {data.furthestCounties.length > 0 && (
            <div className="mt-8">
              <h3 className="font-serif text-[21px] font-semibold m-0 mb-3">
                {isWithinState(data.measureKey) ? 'Furthest from other counties in the state' : 'Furthest from similar counties'}
              </h3>
              <ol className="dd-card list-none m-0 p-0 divide-y divide-[var(--line)]">
                {data.furthestCounties.map((c) => (
                  <li key={c.fips} className="p-4 flex flex-wrap items-center gap-3">
                    <Link
                      to={`/places/${data.stateAbbr.toLowerCase()}/${c.fips}?year=${data.year}`}
                      className="font-medium text-[var(--blue)] hover:underline flex-1 min-w-[160px]"
                    >
                      {c.countyName}
                      {c.usesUnusual && <span className="block text-[12px] font-normal text-[var(--ink-soft)]">{UNUSUAL}</span>}
                    </Link>
                    <StatusChip status={c.status} label={c.statusLabel} />
                    <span className="font-mono-data text-[15px] font-semibold min-w-[80px] text-right">
                      {c.formattedValue}
                      {c.partialCoverage !== null && c.partialCoverage !== undefined && (
                        <span className="block text-[12px] font-normal text-[var(--orange-deep)]">
                          ~{Math.round(c.partialCoverage * 100)}% covered
                        </span>
                      )}
                    </span>
                  </li>
                ))}
              </ol>
              <p className="text-[14px] text-[var(--ink-soft)] mt-3 mb-0">
                Small counties can swing a lot from one odd year.{' '}
                <Link
                  to={`/explore?measure=${data.measureKey}&level=county&state=${data.stateAbbr}&year=${data.year}`}
                  className="text-[var(--blue)] underline"
                >
                  Chart and compare every county
                </Link>
              </p>
            </div>
          )}
        </section>}

        {data.districts.length > 0 && (
          <section id="districts" aria-labelledby="state-districts-heading">
            <h2 id="state-districts-heading" className="font-serif text-[28px] font-semibold m-0 mb-2">
              Which congressional district are you in?
            </h2>
            <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-4 max-w-[70ch]">
              {data.districts.length > 1 && 'Offices report by county, city or town, so where a district splits one we can only estimate, or have no number. '}Not sure which is yours?{' '}
              <a
                href="https://www.house.gov/representatives/find-your-representative"
                className="text-[var(--blue)] underline"
              >
                Look it up by ZIP code
              </a>
              .
            </p>
            <div className="flex flex-wrap gap-2">
              {data.districts.map((d) => (
                <Link
                  key={d.geoid}
                  to={`/places/${data.stateAbbr.toLowerCase()}/districts/${d.code}`}
                  aria-label={d.code === 'at-large' ? undefined : d.name}
                  className="dd-btn dd-btn-secondary !px-3 min-w-[48px]"
                >
                  {d.code === 'at-large' ? 'The whole state is one district' : d.code}
                </Link>
              ))}
            </div>
          </section>
        )}

        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6 items-start">
          <RulesCard stateName={data.stateName} rules={data.rules} year={data.year} />
          <ChangesCard stateName={data.stateName} changes={data.changeLog} courtCaseTotal={data.courtCaseTotal} />
        </div>

        <AuditabilityBackdrop data={data.auditability} year={data.year} />

        {explanations.length > 0 && <UnknownsBox items={[]} explanations={explanations} except={data.stateAbbr} />}

        <KnownErrors place={data.stateName} errata={data.errata} />

        <CompanionDatasets
          id="state-companion-tables"
          tables={data.companionTables}
          heading={`More tables covering ${data.stateName}`}
          intro="Published datasets that include this state, alongside the federal survey records above."
        />

        <section aria-labelledby="state-next-heading" className="border-t border-[var(--line)] pt-8">
          <h2 id="state-next-heading" className="font-serif text-[24px] font-semibold m-0 mb-4">Where next?</h2>
          <div className="flex flex-wrap gap-3">
            {SHOW_LIVE_WAIT_TIMES && (
              <Link to="/wait-times" className="dd-btn dd-btn-secondary">
                See live wait times
              </Link>
            )}
            {gridTopic && (
              <Link to={`/topics/${gridTopic.slug}`} className="dd-btn dd-btn-secondary">
                {gridTopic.title}
              </Link>
            )}
            <Link to={`/places/compare?p=${data.stateAbbr}&year=${data.year}`} className="dd-btn dd-btn-secondary">
              Compare {data.stateName} with other places
            </Link>
            <VoterLinks />
            <ApiLink
              to={`/api/explore/export.csv?measure=${data.measureKey}&level=county&state=${data.stateAbbr}&year=${data.year}`}
              className="dd-btn dd-btn-secondary"
            >
              Download {data.stateName}'s counties (CSV)
            </ApiLink>
          </div>
        </section>
      </div>
    </div>
  );
}
