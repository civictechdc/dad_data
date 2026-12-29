import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { api, type WaitTimesPayload } from '../api';
import { CompanionDatasets } from '../components/DataPanels';
import { ErrorState, LoadingState, UnknownsBox } from '../components/UiPrimitives';
import { SortableTable } from '../components/SortableTable';
import { usePageTitle } from '../site';
import { useLatest } from '../use-latest';

const ELECTION_OFFICE_URL = 'https://www.usa.gov/state-election-office';

export function WaitTimesPage({
  initialData = null,
}: {
  initialData?: WaitTimesPayload | null;
} = {}) {
  const [data, setData] = useState<WaitTimesPayload | null>(initialData);
  const [error, setError] = useState<string | null>(null);
  const latest = useLatest();
  const [query, setQuery] = useState('');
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

  const n = (v: number) => v.toLocaleString('en-US');
  const past = data.pastWaits;
  const hourly = data.historicalHourlyContext;
  const countyCount = new Set(data.feeds.map((f) => f.countyFips || f.feedId)).size;
  const stateCount = new Set(data.feeds.map((f) => f.stateAbbr)).size;
  const q = query.trim().toLowerCase();
  const visibleFeeds = data.feeds.filter((f) =>
    `${f.displayName} ${f.countyName} ${f.stateName} ${f.stateAbbr} ${f.pollScheduleLabel} ${f.waitMeasurementLabel}`
      .toLowerCase()
      .includes(q),
  );
  const maxHourShare = Math.max(...(hourly?.hours.map((h) => h.share) ?? []), 0.01);

  return (
    <div>
      <section className="border-b border-[var(--line)] py-10 sm:py-12">
        <div className="dd-container">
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
            Where can I see live wait times?
          </h1>
          <p className="text-[17px] text-[var(--ink-soft)] m-0 max-w-[66ch]">
            Some counties post how long people are waiting at each polling place. We link to{' '}
            {data.feeds.length} public maps and pages from {countyCount} counties in {stateCount} states, and say when each one
            updates and how it reports wait times.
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
                : `Counties turn live wait-time maps on during early voting or Election Day. Between elections, use the county portal links, ${past.year} survey averages, and Election Day check-in hours below.`}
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
                type="search"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="County, state, or schedule"
                className="dd-input w-full"
              />
            </div>
          </div>

          <div className="table-scroll" tabIndex={0} role="region" aria-label="Counties that post wait times">
            <SortableTable
              columns={[
                { label: 'County', value: (f) => f.displayName },
                { label: 'State', value: (f) => f.stateName },
                { label: 'When it updates', value: (f) => f.pollScheduleLabel },
                { label: 'How waits are reported', value: (f) => f.waitMeasurementLabel },
                { label: 'Live map', value: (f) => (f.portalUrl ? 1 : 0) },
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
                        className="font-medium text-[var(--blue)] hover:underline"
                      >
                        {f.displayName}
                      </Link>
                    ) : (
                      <span className="font-medium">{f.displayName}</span>
                    )}
                  </td>
                  <td>
                    <Link to={`/places/${f.stateAbbr.toLowerCase()}`} className="text-[var(--blue)] hover:underline">
                      {f.stateName}
                    </Link>
                  </td>
                  <td className="text-[13px] text-[var(--ink-soft)] whitespace-nowrap">
                    {f.pollScheduleLabel}
                  </td>
                  <td className="text-[13px] text-[var(--ink-soft)] whitespace-nowrap">
                    {f.waitMeasurementLabel}
                  </td>
                  <td className="whitespace-nowrap">
                    {f.portalUrl ? (
                      <a
                        href={f.portalUrl}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center min-h-[44px] text-[13px] font-medium text-[var(--blue)] hover:underline"
                      >
                        {f.adapter === 'tenex_mapbox_html' || f.portalUrl.includes('locator.')
                          ? 'Open county live map ↗'
                          : 'Open county portal ↗'}
                      </a>
                    ) : (
                      <span className="text-[13px] text-[var(--ink-muted)]">Not listed</span>
                    )}
                  </td>
                  <td className="font-mono-data font-semibold">
                    {f.waitMinutes !== null ? `${f.waitMinutes.toFixed(1)} min` : 'No average'}
                    {f.waitOfState && <span className="block font-normal text-[12px] text-[var(--ink-soft)]">all of {f.waitOfState}</span>}
                  </td>
                  <td className="font-mono-data">
                    {f.over30Share !== null ? `${Math.round(f.over30Share * 100)}%` : 'No average'}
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

        {/* Off-season historical Tenex Election Day hourly check-in context */}
        <section
          aria-labelledby="hourly-context-heading"
          className="dd-card p-5 sm:p-6 space-y-4 min-w-0"
          data-testid="tenex-hourly-context"
        >
          <div className="flex flex-wrap items-baseline justify-between gap-3">
            <div>
              <p className="eyebrow m-0 mb-1">Between elections · Historical Election Day check-ins</p>
              <h2 id="hourly-context-heading" className="font-serif text-[24px] font-semibold m-0">
                When are polling places busiest on Election Day?
              </h2>
            </div>
            <Link
              to="/data/tenex-hourly-checkins-2024-2026"
              className="inline-flex items-center min-h-[44px] text-[14px] font-semibold text-[var(--blue)] underline"
            >
              Inspect hourly check-in table
            </Link>
          </div>

          {hourly?.available && hourly.hours.length > 0 ? (
            <>
              <p
                data-lead-insight="tenex-hourly"
                className="text-[15px] text-[var(--ink)] bg-[var(--paper-sunk)] border-l-4 border-[var(--blue)] rounded-r-[6px] p-3.5 m-0 max-w-[75ch]"
              >
                In {n(hourly.countyCount)} counties that posted hourly counts, the busiest hour was{' '}
                <strong>{hourly.peakWindow}</strong>
                {hourly.peakShare !== null ? `, with ${(hourly.peakShare * 100).toFixed(1)}% of check-ins` : ''}. That is out
                of {n(hourly.totalCheckins)} voters checked in on {hourly.electionDates.length} election days.
              </p>
              <ul className="list-none m-0 p-0 space-y-2">
                {hourly.hours.map((h) => (
                  <li key={h.timeWindow} className="space-y-1">
                    <div className="flex items-baseline justify-between gap-2 text-[13px]">
                      <span className="font-mono-data text-[var(--ink)]">{h.timeWindow}</span>
                      <span className="font-mono-data text-[var(--ink-soft)]">
                        {(h.share * 100).toFixed(1)}% ({n(h.checkins)})
                      </span>
                    </div>
                    <div className="h-2 rounded bg-[var(--paper-sunk)] overflow-hidden" aria-hidden="true">
                      <div
                        className="h-full rounded bg-[var(--ink)]"
                        style={{
                          width: `${h.checkins <= 0 ? 0 : Math.max(2, (h.share / maxHourShare) * 100)}%`,
                        }}
                      />
                    </div>
                  </li>
                ))}
              </ul>
            </>
          ) : (
            <p className="text-[15px] text-[var(--ink-soft)] m-0 max-w-[72ch]">
              Between elections, live county wait-time maps go offline—especially the 24 ElectionLink
              dashboards that only publish on Election Day. Our archive includes historical Election
              Day hourly check-in counts from participating Tenex counties (2024–2026) so voters and
              reporters can see when polling-place traffic typically peaks.
            </p>
          )}
          <p className="text-[13px] text-[var(--ink-muted)] m-0 max-w-[75ch]">
            {hourly?.note ??
              'Unofficial Election Day check-ins from counties that publish Tenex ElectionLink hourly tables.'}
          </p>
        </section>

        <section aria-labelledby="past-heading">
          <h2 id="past-heading" className="font-serif text-[26px] font-semibold m-0 mb-2">
            Where did people wait longest in {past.year}?
          </h2>
          <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-5 max-w-[72ch]">
            {past.typicalMinutes !== null &&
              `In the typical state, voters waited about ${Math.round(past.typicalMinutes)} minutes on average. `}
            These counties had the longest averages among the {n(past.countiesWithOwn)} where at least{' '}
            {past.minAnswers} voters answered a national survey.
          </p>

          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
            {past.longestCounties.map((c) => (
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
                    {Math.round(c.over30Share * 100)}% waited more than 30 minutes
                  </p>
                )}
              </Link>
            ))}
          </div>
        </section>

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
            `The ${past.year} averages are direct weighted survey averages from about 200 voters in each state (each bracket counts as 0, 5, 20, 45 or 75 minutes), so they can be off by several minutes.`,
            `Where fewer than ${past.minAnswers} voters in a county answered, we show the average for the whole state. If fewer answered in the state too, we show none.`,
          ]}
        />
      </div>
    </div>
  );
}
