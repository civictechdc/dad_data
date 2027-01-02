import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { UNUSUAL } from '../../inconsistent';
import { countOf } from '../../server/narrative';
import { api, type WaitTimesPayload } from '../api';
import { CompanionDatasets } from '../components/DataPanels';
import { Breadcrumb, ErrorState, LoadingState, NewTabLink, ShowNumbersToggle, UnknownsBox } from '../components/UiPrimitives';
import { SortableTable } from '../components/SortableTable';
import { usePageTitle } from '../site';
import { useLatest } from '../use-latest';
import { percent } from '../../percent';

const ELECTION_OFFICE_URL = 'https://www.usa.gov/state-election-office';
const PLACE_LINK = 'inline-flex items-center min-h-[44px] min-w-[44px] text-[var(--blue)] hover:underline';
/** The rest of the list opens from a button, so that the typical wait stays the first thing said. */
const LONGEST_AT_FIRST = 3;
const n = (v: number) => v.toLocaleString('en-US');
const shareLabel = (share: number) => percent(share, 1);

type Feed = WaitTimesPayload['feeds'][number];
const electionDayDashboard = (feed: Feed) =>
  feed.adapter === 'tenex_mapbox_html' && feed.pollSchedule === 'disabled_off_cycle';

function portalLabel(feed: Feed, active: boolean): string {
  if (!active) {
    return electionDayDashboard(feed) ? 'Open county dashboard (Election Day only)' : 'Open county election portal';
  }
  return feed.adapter === 'tenex_mapbox_html' || feed.portalUrl?.includes('locator.')
    ? 'Open county live map'
    : 'Open county portal';
}

export function WaitTimesPage({
  initialData = null,
}: {
  initialData?: WaitTimesPayload | null;
} = {}) {
  const [data, setData] = useState<WaitTimesPayload | null>(initialData);
  const [error, setError] = useState<string | null>(null);
  const latest = useLatest();
  const [query, setQuery] = useState('');
  const [allLongest, setAllLongest] = useState(false);
  usePageTitle('Live wait times');

  const load = () => {
    setError(null);
    latest(api.getWaitTimes(), setData, setError);
  };

  useEffect(() => {
    if (!initialData) load();
  }, [initialData]);

  if (error) return <ErrorState message={error} onRetry={load} />;
  if (!data) return <LoadingState message="Loading wait times..." />;

  const past = data.pastWaits;
  const dashboardCount = data.feeds.filter(electionDayDashboard).length;
  const countyCount = new Set(data.feeds.map((f) => f.countyFips || f.feedId)).size;
  const stateCount = new Set(data.feeds.map((f) => f.stateAbbr)).size;
  const q = query.trim().toLowerCase();
  const visibleFeeds = data.feeds.filter((f) =>
    `${f.displayName} ${f.countyName} ${f.stateName} ${f.stateAbbr} ${f.pollScheduleLabel} ${f.waitMeasurementLabel}`
      .toLowerCase()
      .includes(q),
  );

  const pastWaits = (
        <section aria-labelledby="past-heading">
          <h2 id="past-heading" className="font-serif text-[26px] font-semibold m-0 mb-2">
            Where did people wait longest in {past.year}?
          </h2>
          <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-5 max-w-[72ch]">
            {past.typicalMinutes !== null &&
              `In the typical state, people who voted in person waited about ${Math.round(past.typicalMinutes)} minutes on average. `}
            These counties had the longest averages among the {n(past.countiesWithOwn)} where at least{' '}
            {past.minAnswers} in-person voters answered a national survey. An average from so few can be off by several minutes.
          </p>

          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
            {(allLongest ? past.longestCounties : past.longestCounties.slice(0, LONGEST_AT_FIRST)).map((c) => (
              <Link
                key={c.fips}
                to={`/places/${c.stateAbbr.toLowerCase()}/${c.fips}?year=${past.year}`}
                className="dd-card p-4 no-underline hover:border-[var(--ink)] transition-colors flex flex-col justify-between"
              >
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <h3 className="font-serif text-[19px] font-semibold text-[var(--ink)] m-0">
                      {c.countyName}, {c.stateAbbr}
                    </h3>
                    <p className="text-[13px] text-[var(--ink-muted)] m-0 mt-1">{c.source}</p>
                  </div>
                  <span className="font-mono-data text-[20px] font-semibold text-[var(--orange-deep)] whitespace-nowrap">
                    {Math.round(c.minutes)} min
                  </span>
                </div>
                {c.over30Share !== null && (
                  <p className="text-[13px] text-[var(--ink-soft)] m-0 mt-3 pt-2 border-t border-[var(--line)]">
                    {percent(c.over30Share)} waited more than 30 minutes
                  </p>
                )}
              </Link>
            ))}
          </div>
          {past.longestCounties.length > LONGEST_AT_FIRST && (
            <button type="button" onClick={() => setAllLongest((v) => !v)} aria-expanded={allLongest} className="dd-btn dd-btn-secondary mt-4 min-h-[44px]">
              {allLongest ? `Show only ${LONGEST_AT_FIRST}` : `Show all ${n(past.longestCounties.length)}`}
            </button>
          )}
        </section>
  );

  return (
    <div>
      <section className="border-b border-[var(--line)] py-10 sm:py-12">
        <div className="dd-container">
          <Breadcrumb parents={[{ to: '/places', label: 'Places' }]} current="Live wait times" />
          <p
            className="inline-flex items-center gap-2 px-3 py-1.5 rounded m-0 mb-4 font-mono-data text-[12px] font-medium"
            style={{
              backgroundColor: data.activeElection ? 'var(--live-soft)' : 'var(--paper-sunk)',
              color: data.activeElection ? 'var(--live-ink)' : 'var(--ink-soft)',
            }}
          >
            <span
              className="w-2.5 h-2.5 rounded-full inline-block"
              style={{ backgroundColor: data.activeElection ? 'var(--live)' : 'var(--ink-muted)' }}
              aria-hidden="true"
            />
            {data.activeElection
              ? `Election today · ${data.activeWindow?.notes || data.activeWindow?.election_id}`
              : 'We are not following an election right now'}
          </p>
          <h1 className="font-serif text-[clamp(30px,4.5vw,44px)] font-semibold m-0 mb-3">
            {data.activeElection ? 'How long are the lines right now?' : 'Where can I see live wait times?'}
          </h1>
          <p className="text-[17px] text-[var(--ink-soft)] m-0 max-w-[66ch]">
            Some counties post how long people are waiting at each polling place. We link to{' '}
            {data.feeds.length} public maps and pages from {countyCount} counties in {stateCount} states, and say when each one
            updates and how it reports wait times.
            {dashboardCount > 0 && (
              <> These include {countOf(dashboardCount, 'county dashboard')} built on Tenex ElectionLink.
                They show wait times only on Election Day.</>
            )}
          </p>
        </div>
      </section>

      <div className="dd-container py-10 space-y-12">
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
          <section aria-labelledby="now-heading" className="dd-card p-6">
            <h2 id="now-heading" className="font-serif text-[24px] font-semibold m-0 mb-2">
              {data.activeElection
                ? 'Open your county live map below.'
                : 'Voting today? Check your county portal.'}
            </h2>
            <p className="text-[16px] text-[var(--ink-soft)] m-0">
              {data.activeElection
                ? 'Find your county below and open its live map for the newest polling-place times.'
                : `Some counties also post wait times during early voting. Between elections, see county portals, ${past.year} survey averages and past Election Day check-ins below.`}
            </p>
          </section>
          <section aria-labelledby="where-heading" className="night-band rounded-[6px] p-6">
            <h2 id="where-heading" className="font-serif text-[24px] font-semibold m-0 mb-2">
              Where do I vote?
            </h2>
            <p className="text-[16px] text-[var(--on-night-muted)] m-0 mb-4">
              We are not the official source. Your election office has your polling place, its hours
              and any last-minute changes.
            </p>
            <a href={ELECTION_OFFICE_URL} className="dd-btn dd-btn-dark-outline">
              Find your election office
            </a>
          </section>
        </div>

        {!data.activeElection && pastWaits}

        <section aria-labelledby="feeds-heading">
          <div className="flex flex-wrap items-end justify-between gap-4 mb-4">
            <div>
              <h2 id="feeds-heading" className="font-serif text-[26px] font-semibold m-0">
                Which counties post wait times?
              </h2>
              <p className="text-[15px] text-[var(--ink-soft)] mt-1 mb-0">
                Each feed&apos;s update schedule, how it measures waits, its direct county portal link,
                and how long people waited on average in {past.year}.
              </p>
            </div>
            <div className="w-full sm:w-72">
              <label htmlFor="wait-search" className="sr-only">
                Filter counties that post wait times
              </label>
              <input
                id="wait-search"
                aria-describedby="wait-matches"
                type="search"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="County, state, or schedule"
                className="dd-input w-full"
              />
              <p id="wait-matches" className="mt-1 mb-0 text-[13px] text-[var(--ink-muted)]" aria-live="polite" aria-atomic="true">
                {visibleFeeds.length} of {data.feeds.length} feeds
              </p>
            </div>
          </div>

          <div className="table-scroll" tabIndex={0} role="region" aria-label="Counties that post wait times">
            <SortableTable
              caption="County wait times, update schedules and election portals"
              columns={[
                { label: 'County', value: (f) => f.displayName },
                // Second, so that a phone shows the link without scrolling sideways.
                { label: data.activeElection ? 'Live map' : 'County map or portal', value: (f) => (f.portalUrl ? 1 : 0) },
                { label: 'State', value: (f) => f.stateName },
                { label: 'When it updates', value: (f) => f.pollScheduleLabel },
                { label: 'How waits are reported', value: (f) => f.waitMeasurementLabel },
                { key: 'wait', label: `Average wait in ${past.year}`, value: (f) => f.waitMinutes },
                { label: 'Waited over 30 minutes', value: (f) => f.over30Share },
                { label: 'Where that comes from', value: (f) => f.waitSource },
              ]}
              rows={visibleFeeds}
              empty={<>No county on this list matches “{query}”.</>}
            >
              {(f) => (
                <tr key={f.feedId}>
                  <td>
                    {f.countyFips ? (
                      <Link
                        to={`/places/${f.stateAbbr.toLowerCase()}/${f.countyFips}`}
                        className={`${PLACE_LINK} font-medium`}
                      >
                        {f.displayName}
                      </Link>
                    ) : (
                      <span className="font-medium">{f.displayName}</span>
                    )}
                  </td>
                  <td className="min-w-[130px]">
                    {f.portalUrl ? (
                      <NewTabLink
                        href={f.portalUrl}
                        className="inline-flex items-center gap-1 min-h-[44px] text-[13px] font-medium text-[var(--blue)] hover:underline"
                      >
                        {portalLabel(f, data.activeElection)}
                      </NewTabLink>
                    ) : (
                      <span className="text-[13px] text-[var(--ink-muted)]">Not listed</span>
                    )}
                  </td>
                  <td>
                    <Link to={`/places/${f.stateAbbr.toLowerCase()}`} className={PLACE_LINK}>
                      {f.stateName}
                    </Link>
                  </td>
                  <td className="text-[13px] text-[var(--ink-soft)] whitespace-nowrap">
                    {f.pollScheduleLabel}
                  </td>
                  <td className="text-[13px] text-[var(--ink-soft)] whitespace-nowrap">
                    {f.waitMeasurementLabel}
                  </td>
                  <td className="font-mono-data font-semibold">
                    {f.waitMinutes !== null ? `${f.waitMinutes.toFixed(1)} min` : 'No average'}
                    {f.waitOfState && <span className="block font-normal text-[12px] text-[var(--ink-soft)]">all of {f.waitOfState}</span>}
                  </td>
                  <td className="font-mono-data">
                    {f.over30Share !== null ? percent(f.over30Share) : 'No average'}
                    {f.waitOfState && f.over30Share !== null && (
                      <span className="block font-normal text-[12px] text-[var(--ink-soft)]">all of {f.waitOfState}</span>
                    )}
                  </td>
                  <td className="text-[13px] text-[var(--ink-soft)]">{f.waitSource}</td>
                </tr>
              )}
            </SortableTable>
          </div>
        </section>

        {data.activeElection && pastWaits}

        <HourlyCheckins hourly={data.historicalHourlyContext} />

        <CompanionDatasets
          id="wait-companion-tables"
          tables={data.companionTables}
          heading="Wait-time and check-in tables to download"
          intro="Source tables behind these wait times, plus historical 2016 polling-place estimates and hourly check-in feeds."
        />

        <UnknownsBox
          items={[
            "This page links to each county's own wait-time map or election portal—it does not mirror each polling place's live times directly yet.",
            "Posted times are the county's own estimate, often from poll workers. Some feeds report exact minutes while others report broad time ranges (such as >60 min).",
            "Most counties don't post times. If yours isn't listed, it doesn't mean there were no lines.",
            `The ${past.year} figures count only people who voted in person, as direct weighted averages from a national survey of about 200 voters per state. We count each time range as 0, 5, 20, 45 or 75 minutes. The averages can be off by several minutes.`,
            `Where fewer than ${past.minAnswers} in-person voters in a county answered, we show the average for the whole state. If fewer answered in the state too, we show none.`,
          ]}
        />
      </div>
    </div>
  );
}

function HourlyCheckins({ hourly }: { hourly: WaitTimesPayload['historicalHourlyContext'] }) {
  const [showNumbers, setShowNumbers] = useState(false);
  const day = hourly.electionDates[0];
  const date = day && new Date(day).toLocaleDateString('en-US', { dateStyle: 'long', timeZone: 'UTC' });
  const peakShare = hourly.peakShare;
  const hours = hourly.hours.map((h, order) => ({ ...h, order, percent: shareLabel(h.share) }));
  const hasHours = hourly.available && date && peakShare !== null && peakShare > 0 && hours.length > 0;
  const zeroReports = (hourly.zeroReportedCounties ?? []).map(({ countyName, state, rowCount }) =>
    `${countyName}${state ? `, ${state}` : ''} (${countOf(rowCount, 'row')})`,
  );

  return (
    <section
      aria-labelledby="hourly-context-heading"
      className="dd-card p-5 sm:p-6 space-y-4 min-w-0"
      data-testid="tenex-hourly-context"
    >
      <div>
        <p className="eyebrow m-0 mb-1">Historical Election Day check-ins</p>
        <h2 id="hourly-context-heading" className="font-serif text-[24px] font-semibold m-0">
          When did the most people check in to vote?
        </h2>
      </div>
      {hasHours && (
        <p
          data-lead-insight="tenex-hourly"
          className="text-[15px] text-[var(--ink)] bg-[var(--paper-sunk)] border-l-4 border-[var(--blue)] rounded-r-[6px] p-3.5 m-0 max-w-[75ch]"
        >
          In the {date} general election, {countOf(hourly.activeCountyCount ?? hourly.countyCount, 'county', 'counties')} recorded{' '}
          {n(hourly.totalCheckins)} check-ins. The most check-ins were from <strong>{hourly.peakWindow}</strong>{' '}
          ({shareLabel(peakShare)} of those check-ins).
        </p>
      )}
      {zeroReports.length > 0 && (
        <p className="border-l-2 border-dashed border-[var(--ink-muted)] pl-3 text-[15px] text-[var(--ink)] m-0 max-w-[75ch]">
          <em>{UNUSUAL}.</em> The published file shows zero Election Day check-ins for{' '}
          {new Intl.ListFormat('en-US').format(zeroReports)}. We leave {zeroReports.length === 1 ? 'it' : 'them'} out of each
          hour’s county count. Those rows may cover only early voting sites.
        </p>
      )}
      {hasHours ? (
        <>
          <p className="text-[15px] text-[var(--ink-soft)] m-0">
            The county count includes only places with check-ins during that hour. Fewer counties
            may report late in the day. These counts can’t tell us how long people waited.
          </p>
          <p className="text-[13px] text-[var(--ink-muted)] m-0">{hourly.note}</p>
          <ul className="list-none m-0 p-0 space-y-2">
            {hours.map((h) => (
              <li key={h.timeWindow} className="space-y-1">
                <div className="flex flex-wrap items-baseline justify-between gap-x-2 text-[13px] font-mono-data">
                  <span>{h.timeWindow}</span>
                  <span className="text-[var(--ink-soft)]">
                    {h.percent} ({n(h.checkins)}) · {countOf(h.countyCount, 'county', 'counties')}
                  </span>
                </div>
                <div className="h-2 rounded bg-[var(--paper-sunk)] overflow-hidden" aria-hidden="true">
                  <div className="h-full rounded bg-[var(--ink)]" style={{ width: `${(h.share / peakShare) * 100}%` }} />
                </div>
              </li>
            ))}
          </ul>
          <div className="flex flex-wrap items-center gap-x-5 gap-y-1">
            <ShowNumbersToggle open={showNumbers} onToggle={() => setShowNumbers((open) => !open)} controlsId="hourly-numbers" />
            <Link to={`/data/${hourly.datasetAlias}`} className="inline-flex items-center min-h-[44px] text-[14px] text-[var(--blue)] underline">
              See the source table for all elections
            </Link>
          </div>
          <div id="hourly-numbers" hidden={!showNumbers} className="table-scroll" tabIndex={0} role="region" aria-label="Hourly check-ins">
            <SortableTable
              caption={`Election Day check-ins on ${date}, in local polling-place time`}
              columns={[
                { label: 'Time', value: (h) => h.order },
                { label: 'Check-ins', value: (h) => h.checkins },
                { label: 'Share of check-ins', value: (h) => h.share },
                { label: 'Counties with check-ins', value: (h) => h.countyCount },
              ]}
              rows={hours}
            >
              {(h) => (
                <tr key={h.timeWindow}>
                  <th scope="row">{h.timeWindow}</th>
                  <td>{n(h.checkins)}</td>
                  <td>{h.percent}</td>
                  <td>{n(h.countyCount)}</td>
                </tr>
              )}
            </SortableTable>
          </div>
        </>
      ) : date ? (
        <p className="text-[15px] text-[var(--ink-soft)] m-0">
          We can’t identify a peak hour for {date}.{' '}
          <Link to={`/data/${hourly.datasetAlias}`} className={PLACE_LINK}>See the source table for all elections</Link>
        </p>
      ) : (
        <p className="text-[15px] text-[var(--ink-soft)] m-0">
          No hourly check-ins are available for a general election. You can still check the county portals above.
        </p>
      )}
    </section>
  );
}
