/**
 * Unit & SSR tests for Council-enriched `/wait-times` (`sej3dd-86te`):
 * - Validated `https://` county portal URLs (zero raw ArcGIS `/FeatureServer` links)
 * - Burlington County NJ real feed disambiguation (VMS WaitStatus vs. Tenex ElectionLink)
 * - Plain-language polling schedule and measurement type labels
 * - Off-season Tenex historical Election Day hourly check-in context (`tenex-hourly-checkins-2024-2026`)
 * - `WaitTimesPage` SSR rendering & ARIA/44px touch target hygiene
 */
import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { InMemoryWaitTimesStore } from '../mock-storage.js';
import {
  ALLOWED_TELEMETRY_KEYS,
  type FeedConfig,
  type WaitTimeRecord,
} from '../normalize.js';
import { buildCoreStoreFromTables } from './data-service.js';
import { FEED_REGISTRY } from './sources.js';
import * as serverSources from './sources.js';
import {
  buildWaitTimesPayload,
  fetchLatestWaitTimesSnapshot,
  formatMeasurementTypeLabel,
  formatPollScheduleLabel,
  parseLatestWaitTimesSnapshot,
  resolveFeedDisplayName,
  resolveFeedPortalUrl,
  STANDBY_WAIT_TIMES_SNAPSHOT,
  summarizeTenexHourlyCheckins,
  validatePortalUrl,
  validateWaitTimePollerUrl,
  type WaitTimesActiveSnapshot,
  type WaitTimesPayload,
} from './wait-times.js';
import fs from 'node:fs';
import path from 'node:path';
import { BANNED_ESSAY_JARGON_RE } from './mail-roll-essay.js';
import { SHOW_LIVE_WAIT_TIMES } from './topics.js';
import { CountyPage } from '../client/pages/CountyPage.js';
import { WaitTimesPage } from '../client/pages/WaitTimesPage.js';
import type { CountyDetailResponse } from './types.js';
import type { DdkCatalogState } from './catalog.js';

function emptyCatalog(): DdkCatalogState {
  return {
    fetchedAt: Date.now(),
    catalogVersion: 'test-v1',
    activeReleaseId: 'test-release-1',
    releaseManifestUrl: 'https://dad.spicygov.ai/release.manifest.json',
    datasets: [],
    tableMap: new Map(),
  };
}

test('validatePortalUrl accepts clean https portals and rejects non-https, credentials, templates, and raw ArcGIS APIs', () => {
  assert.equal(validatePortalUrl('https://locator.lavote.gov/'), 'https://locator.lavote.gov/');
  assert.equal(
    validatePortalUrl('https://updates.electionlink.net/widgets/travistx/2026-11-03/Election%20Day%20Voting%20Dashboard.html'),
    'https://updates.electionlink.net/widgets/travistx/2026-11-03/Election%20Day%20Voting%20Dashboard.html',
  );

  // Planted negative controls
  const rejected = [
    '',
    null,
    undefined,
    'http://locator.lavote.gov/',
    'javascript:alert(1)',
    'data:text/html,<h1>x</h1>',
    'https://user:pass@locator.lavote.gov/',
    'https://services1.arcgis.com/RmCCgQtiZLDCtblq/arcgis/rest/services/Vote_Center_Wait_Time/FeatureServer/0',
    'https://gis.example.gov/arcgis/rest/services/WaitTimes/MapServer/2',
    'https://county.gov/rest/services/elections/query',
    'https://county.gov/wait-times?f=json',
    'https://county.gov/wait-times?a=1&f=pjson',
    'https://updates.electionlink.net/widgets/travistx/{election_date}/{dashboard_file}',
    'not a url',
  ];
  for (const bad of rejected) {
    assert.equal(validatePortalUrl(bad), null, `expected rejection for: ${String(bad)}`);
  }
});

test('all 34 production feeds in FEED_REGISTRY resolve to clean https human-viewable portals (zero ArcGIS API links)', () => {
  assert.equal(FEED_REGISTRY.feeds.length, 34);
  const arcgisFeeds = FEED_REGISTRY.feeds.filter((f) => f.adapter !== 'tenex_mapbox_html');
  const tenexFeeds = FEED_REGISTRY.feeds.filter((f) => f.adapter === 'tenex_mapbox_html');
  assert.equal(arcgisFeeds.length, 10);
  assert.equal(tenexFeeds.length, 24);

  for (const feed of arcgisFeeds) {
    assert.ok(feed.portal_url, `ArcGIS feed ${feed.feed_id} must declare a curated portal_url`);
    const resolved = resolveFeedPortalUrl(feed);
    assert.ok(resolved && resolved.startsWith('https://'), `invalid portal_url for ${feed.feed_id}`);
    assert.doesNotMatch(resolved, /\/(?:feature|map)server|\/rest\/services\/|[?&]f=p?json/i);
  }

  for (const feed of tenexFeeds) {
    const resolved = resolveFeedPortalUrl(feed);
    assert.ok(
      resolved && resolved.startsWith('https://updates.electionlink.net/widgets/') && resolved.endsWith('.html'),
      `unexpected Tenex portal URL for ${feed.feed_id}: ${String(resolved)}`,
    );
    assert.equal(resolved.includes('{'), false);
  }

  // Active election window date flows into Tenex resolved portal URL
  const travis = tenexFeeds.find((f) => f.feed_id === 'tenex_travistx')!;
  const activePortal = resolveFeedPortalUrl(travis, {
    election_id: '2028-11-07_general',
    window_end_utc: '2028-11-08T06:00:00.000Z',
  });
  assert.equal(
    activePortal,
    'https://updates.electionlink.net/widgets/travistx/2028-11-07/Election%20Day%20Voting%20Dashboard.html',
  );

  // Planted negative control: ArcGIS feed without portal_url never falls back to raw layer_url
  const bareArcgis = { ...arcgisFeeds[0]!, portal_url: undefined } as FeedConfig;
  assert.equal(resolveFeedPortalUrl(bareArcgis), null);
});

test('Burlington County NJ feeds keep descriptive display names and plain-language schedule/measurement labels', () => {
  const vms = FEED_REGISTRY.feeds.find((f) => f.feed_id === 'burlington_nj_vms')!;
  const tenex = FEED_REGISTRY.feeds.find((f) => f.feed_id === 'tenex_burlingtonnj')!;
  const vmsName = resolveFeedDisplayName(vms, 'Burlington County', 2);
  const tenexName = resolveFeedDisplayName(tenex, 'Burlington County', 2);
  assert.equal(vmsName, 'Burlington County (VMS WaitStatus)');
  assert.equal(tenexName, 'Burlington County (Tenex ElectionLink)');
  assert.notEqual(vmsName, tenexName);
  assert.doesNotMatch(vmsName, /first source|second source/i);
  assert.doesNotMatch(tenexName, /first source|second source/i);

  // Single-feed county keeps canonical county name
  const la = FEED_REGISTRY.feeds.find((f) => f.feed_id === 'la_county_ca')!;
  assert.equal(resolveFeedDisplayName(la, 'Los Angeles County', 1), 'Los Angeles County');

  assert.equal(formatPollScheduleLabel('active_window'), 'Election Day & early voting');
  assert.equal(formatPollScheduleLabel('disabled_off_cycle'), 'Election Day dashboard');
  assert.equal(formatMeasurementTypeLabel('continuous'), 'Estimated minutes');
  assert.equal(formatMeasurementTypeLabel('coded_interval_right_censored'), 'Time ranges (e.g., >60 min)');
});

test('Tenex uses only the latest general election with usable Election Day check-ins', () => {
  const morning = { county_fips_2022: '04019', time_window: '7 AM - 8 AM', checkins_count: 900 };
  const otherDates = [
    { ...morning, election_date: '2028-03-07' }, // later primary
    { ...morning, election_date: '2028-11-01' }, // not the general election
    { ...morning, election_date: '2028-11-07', voting_phase: 'early_voting' },
    { ...morning, election_date: '2028-11-07', checkins_count: -99 },
    { ...morning, election_date: '2028-11-07', county_fips_2022: '' },
    { ...morning, election_date: '' },
  ];
  const recent = { ...morning, election_date: '2026-11-03', checkins_count: 100 };
  const oddYear = { ...morning, election_date: '2025-11-04', checkins_count: 777 }; // odd-year November Tuesday
  const earlier = { ...morning, election_date: '2024-11-05', county_fips_2022: '48453' };
  const rows = [earlier, oddYear, recent, ...otherDates];
  const summary = summarizeTenexHourlyCheckins(rows);
  assert.deepEqual(summary, summarizeTenexHourlyCheckins(rows.reverse()));
  assert.deepEqual(summary.electionDates, ['2026-11-03']);
  assert.equal(summary.totalCheckins, 100);
  assert.equal(summary.countyCount, 1);
  assert.equal(summary.peakShare, 1);
  const evenVsOdd = summarizeTenexHourlyCheckins([earlier, oddYear]);
  assert.deepEqual(evenVsOdd.electionDates, ['2024-11-05']);
  assert.equal(evenVsOdd.totalCheckins, 900);
  const noGeneral = summarizeTenexHourlyCheckins([...otherDates, oddYear]);
  assert.equal(noGeneral.available, false);
  assert.deepEqual(noGeneral.hours, []);
  assert.deepEqual(noGeneral.electionDates, []);
});

test('Tenex counts distinct contributing counties per local window, sorts hours and ignores bad rows', () => {
  const empty = summarizeTenexHourlyCheckins([]);
  assert.equal(empty.available, false);
  assert.equal(empty.totalCheckins, 0);
  assert.equal(empty.peakWindow, null);

  const summary = summarizeTenexHourlyCheckins([
    { county_fips_2022: '48453', election_date: '2024-11-05', voting_phase: 'election_day', time_window: '12 PM - 1 PM', checkins_count: 1500 },
    { county_fips_2022: '48453', election_date: '2024-11-05', voting_phase: 'election_day', time_window_label: '7:00 AM - 8:00 AM', checkins_count: 4200 },
    { county_fips_2022: '12115', election_date: '2024-11-05', voting_phase: 'election_day', time_window: '7 AM - 8 AM', checkins_count: 1800 },
    { county_fips_2022: '12115', election_date: '2024-11-05', voting_phase: 'election_day', time_window: '6 PM - CLOSE', checkins_count: 500 },
    { county_fips_2022: '48453', election_date: '2024-11-05', voting_phase: 'election_day', time_window: '6 PM - CLOSE', checkins_count: 0 },
    // Planted negative controls (non-election-day phases, zero check-ins, negative, NaN, blank window)
    { county_fips_2022: '48453', election_date: '2024-11-05', voting_phase: 'early_voting', time_window_label: '12:00 PM - 1:00 PM', checkins_count: 50_000 },
    { county_fips_2022: '48453', election_date: '2024-11-05', voting_phase: 'post_election', time_window_label: '12:00 PM - 1:00 PM', checkins_count: 10_000 },
    { county_fips_2022: '48453', election_date: '2024-11-05', voting_phase: 'election_day', time_window: '7 PM - CLOSE', checkins_count: 0 },
    { county_fips_2022: '48453', election_date: '2024-11-05', voting_phase: 'election_day', time_window: '8 AM - 9 AM', checkins_count: -10 },
    { county_fips_2022: '48453', election_date: '2024-11-05', voting_phase: 'election_day', time_window: '9 AM - 10 AM', checkins_count: Number.NaN },
    { county_fips_2022: '48453', election_date: '2024-11-05', voting_phase: 'election_day', time_window: '', checkins_count: 9999 },
  ]);

  assert.equal(summary.available, true);
  assert.equal(summary.countyCount, 2);
  assert.deepEqual(summary.electionDates, ['2024-11-05']);
  assert.equal(summary.totalCheckins, 8000);
  assert.equal(summary.peakWindow, '7 AM - 8 AM');
  assert.ok(summary.peakShare !== null && Math.abs(summary.peakShare - 0.75) < 1e-9);
  assert.deepEqual(summary.hours, [
    { timeWindow: '7 AM - 8 AM', checkins: 6000, countyCount: 2, share: 0.75 },
    { timeWindow: '12 PM - 1 PM', checkins: 1500, countyCount: 1, share: 0.1875 },
    { timeWindow: '6 PM - CLOSE', checkins: 500, countyCount: 1, share: 0.0625 },
  ]);
  assert.match(summary.note, /local polling-place time/);
});

function renderWaitTimes(initialData: WaitTimesPayload) {
  return renderToStaticMarkup(React.createElement(
    MemoryRouter,
    { initialEntries: ['/wait-times'] },
    React.createElement<{ initialData: WaitTimesPayload }>(WaitTimesPage, { initialData }),
  ));
}

test('Tenex shows zero-only counties in both file shapes without changing the hours or denominators', async () => {
  const store = buildCoreStoreFromTables({
    catalog: emptyCatalog(), errataRows: [], ericTimeline: [],
    dimStates: [{ State_Abbr: 'FL', state_fips: '12', state_full: 'Florida', is_territory: false }],
    dimCounties: [{ county_fips_2022: '12117', State_Abbr: 'FL', county_name: 'Seminole County' }],
  });
  const day = '2026-11-03';
  const report = (county_fips_2022: string, time_window: string, checkins_count: number) => ({
    county_fips_2022, election_date: day, voting_phase: 'election_day', time_window, checkins_count,
  });
  const rows = [
    report('12115', '7 AM - 8 AM', 300), report('12115', '8 AM - 9 AM', 0),
    report('12057', '7 AM - 8 AM', 100), report('12057', '8 AM - 9 AM', 100),
    report('12117', '7 AM - 8 AM', 0), report('12117', '8 AM - 9 AM', 0),
    { ...report('12117', '7 AM - 8 AM', 89_967), voting_phase: 'early_voting' },
    { ...report('12117', '7 AM - 8 AM', 58_061), election_date: '2024-11-05' },
    { ...report('12115', '7 AM - 8 AM', 0), election_date: '2028-11-07' },
  ];
  const legacy = rows.map(({ time_window, ...row }) => ({
    ...row, time_window_label: time_window.replace(/(\d+) ([AP]M)/g, '$1:00 $2'),
    tenex_slug: 'sample', jurisdiction_name: row.county_fips_2022 === '12117' ? 'Seminole County' : '',
    state_abbr: 'FL', voting_date: row.election_date, hour_start_local: Number(time_window[0]), source_format: 'csv_table',
  }));
  const load = (file: Record<string, unknown>[]) => buildWaitTimesPayload(
    store, new InMemoryWaitTimesStore(), '2026-12-01T00:00:00Z', async () => file,
  );
  const payload = await load(legacy);
  const summary = payload.historicalHourlyContext;
  assert.deepEqual(summary, (await load(rows.toReversed())).historicalHourlyContext);
  assert.deepEqual(summary.electionDates, [day]);
  assert.equal(summary.totalCheckins, 500);
  assert.equal(summary.activeCountyCount, 2);
  assert.equal(summary.countyCount, 2);
  assert.deepEqual(summary.hours, [
    { timeWindow: '7 AM - 8 AM', checkins: 400, countyCount: 2, share: 0.8 },
    { timeWindow: '8 AM - 9 AM', checkins: 100, countyCount: 1, share: 0.2 },
  ]);
  assert.deepEqual(summary.zeroReportedCounties, [
    { fips: '12117', countyName: 'Seminole County', state: 'FL', rowCount: 2 },
  ]);
  assert.deepEqual(summarizeTenexHourlyCheckins(legacy).zeroReportedCounties, summary.zeroReportedCounties);
  const text = renderWaitTimes(payload).replace(/<[^>]*>/g, '');
  assert.match(text, /2 counties recorded 500 check-ins/);
  assert.match(text, /published file shows zero Election Day check-ins for Seminole County, FL \(2 rows\)/);
  assert.match(text, /leave it out of each hour’s county count/);
  assert.match(text, /Unusual, not proven wrong/);
  assert.doesNotMatch(text, /leave out check-ins at early voting sites/);

  const onlyZeros = await load(rows.filter(r => r.checkins_count === 0 && r.election_date === day));
  const zeroHtml = renderWaitTimes(onlyZeros);
  assert.match(zeroHtml, /Seminole County, FL \(2 rows\)/);
  assert.match(zeroHtml, /identify a peak hour for November 3, 2026/);
  assert.doesNotMatch(zeroHtml, /hourly-numbers|data-lead-insight="tenex-hourly"|NaN|Infinity/);
});

test('Zero-only reports retain the date and evidence but give no peak. Invalid values never become zeros', () => {
  const row = {
    county_fips_2022: '06113', election_date: '2026-11-03', time_window: '10 AM - 11 AM',
    jurisdiction_name: 'Yolo County', state_abbr: 'CA', checkins_count: 0,
  };
  const summary = summarizeTenexHourlyCheckins([
    row, { ...row, election_date: '2024-11-05', county_fips_2022: '12057' },
    ...[null, undefined, '', '  ', false, -99, -1, Number.NaN, 0.25].map(checkins_count => ({ ...row, checkins_count })),
    { ...row, voting_phase: 'early_voting' }, { ...row, time_window: '' },
  ]);
  assert.deepEqual(summary.electionDates, ['2026-11-03']);
  assert.equal(summary.available, false);
  assert.equal(summary.activeCountyCount, 0);
  assert.equal(summary.totalCheckins, 0);
  assert.deepEqual(summary.hours, []);
  assert.equal(summary.peakShare, null);
  assert.deepEqual(summary.zeroReportedCounties, [
    { fips: '06113', countyName: 'Yolo County', state: 'CA', rowCount: 1 },
  ]);
});

test('buildWaitTimesPayload + WaitTimesPage SSR render Burlington disambiguation, portal links, schedule/measurement, and Tenex hourly context', async () => {
  const store = buildCoreStoreFromTables({
    catalog: emptyCatalog(),
    dimStates: [
      { State_Abbr: 'NJ', state_fips: '34', state_full: 'New Jersey', is_territory: false },
      { State_Abbr: 'CA', state_fips: '06', state_full: 'California', is_territory: false },
      { State_Abbr: 'TX', state_fips: '48', state_full: 'Texas', is_territory: false },
    ],
    dimCounties: [
      { county_fips_2022: '34005', State_Abbr: 'NJ', county_name: 'Burlington County' },
      { county_fips_2022: '06037', State_Abbr: 'CA', county_name: 'Los Angeles County' },
      { county_fips_2022: '48453', State_Abbr: 'TX', county_name: 'Travis County' },
    ],
    errataRows: [],
    ericTimeline: [],
  });
  const mockWaitStore = new InMemoryWaitTimesStore();

  const stubHourlyLoader = async () => [
    { county_fips_2022: '48453', election_date: '2024-11-05', time_window: '7 AM - 8 AM', checkins_count: 14_200 },
    { county_fips_2022: '12115', election_date: '2024-11-05', time_window: '11 AM - 12 PM', checkins_count: 9_800 },
  ];

  const payload = await buildWaitTimesPayload(
    store,
    mockWaitStore,
    '2026-07-01T12:00:00.000Z',
    stubHourlyLoader,
  );

  assert.equal(payload.feedCount, 34);
  const burl = payload.feeds.filter((f) => f.countyFips === '34005');
  assert.equal(burl.length, 2);
  assert.deepEqual(
    burl.map((f) => f.displayName).sort(),
    ['Burlington County (Tenex ElectionLink)', 'Burlington County (VMS WaitStatus)'],
  );
  assert.ok(payload.feeds.every((f) => f.portalUrl !== null && f.portalUrl.startsWith('https://')));
  assert.equal(payload.historicalHourlyContext.available, true);
  assert.equal(payload.historicalHourlyContext.peakWindow, '7 AM - 8 AM');

  const html = renderWaitTimes(payload);
  assert.deepEqual(payload.historicalHourlyContext.zeroReportedCounties, []);
  assert.doesNotMatch(html, /zero Election Day check-ins|Unusual, not proven wrong/);

  assert.match(html, /Burlington County \(VMS WaitStatus\)/);
  assert.match(html, /Burlington County \(Tenex ElectionLink\)/);
  assert.doesNotMatch(html, /first source|second source/i);
  assert.match(html, /When it updates/);
  assert.match(html, /How waits are reported/);
  assert.match(html, /Election Day &amp; early voting/);
  assert.match(html, /Election Day dashboard/);
  assert.match(html, /Estimated minutes/);
  assert.match(html, /Time ranges \(e\.g\., &gt;60 min\)/);
  assert.equal(payload.activeElection, false);
  assert.match(html, /County map or portal/);
  assert.match(html, /Open county election portal/);
  assert.match(html, /Open county dashboard \(Election Day only\)/);
  assert.doesNotMatch(html, /Open county live map|>Live map<|\bmrp\b|code name/i);
  assert.match(html, /24 county dashboards built on Tenex ElectionLink.*only on Election Day/);
  assert.match(html, /aria-live="polite"[^>]*>34 of 34 feeds/);
  const links = html.match(/<a [^>]*target="_blank"[^>]*>.*?<\/a>/g) ?? [];
  assert.equal(links.length, payload.feedCount);
  for (const link of links) {
    assert.match(link, /<span aria-hidden="true"[^>]*>↗<\/span><span class="sr-only"> \(opens in new tab\)<\/span>/);
  }
  assert.match(html, /<nav aria-label="Breadcrumb"[^>]*>.*?Home<.*?Places<.*?Live wait times<\/span><\/nav>/);
  assert.match(html, /data-testid="tenex-hourly-context"/);
  assert.match(html, /data-lead-insight="tenex-hourly"/);
  assert.match(html, /November 5, 2024/);
  assert.match(html, /59\.2% \(14,200\) · 1 county/);
  assert.match(html, /aria-expanded="false" aria-controls="hourly-numbers".*?Show the numbers/);
  assert.match(html, /id="hourly-numbers"[^>]*hidden="".*?<caption[^>]*>[^<]*local polling-place time/);
  assert.match(html, /<th scope="row">7 AM - 8 AM<\/th><td[^>]*>14,200<\/td><td[^>]*>59\.2%<\/td><td[^>]*>1<\/td>/);
  assert.match(html, /\/data\/tenex-hourly-checkins-2024-2026/);
  assert.doesNotMatch(html, /FeatureServer|MapServer|\/rest\/services\//i);
  assert.doesNotMatch(html, /\bNaN\b/);
  assert.doesNotMatch(html, /\/Users\//);
  assert.equal(BANNED_ESSAY_JARGON_RE.test(html), false);

  // The same Tenex link should still be advertised as live during an election.
  mockWaitStore.upsertElectionWindow({
    election_id: '2026-11-03_general',
    is_active: true,
    window_start_utc: '2026-11-03T00:00:00.000Z',
    window_end_utc: '2026-11-04T03:00:00.000Z',
  });
  const active = renderWaitTimes(await buildWaitTimesPayload(store, mockWaitStore, '2026-11-03T12:00:00.000Z', stubHourlyLoader));
  assert.match(active, />Live map</);
  assert.match(active, /Open county live map/);
  assert.match(active, /Open county portal/);
  assert.doesNotMatch(active, /County map or portal|Open county election portal/);

  // Off-season fallback when hourly check-in table is absent
  const emptyPayload = await buildWaitTimesPayload(
    store,
    mockWaitStore,
    '2026-07-01T12:00:00.000Z',
    async () => [],
  );
  assert.equal(emptyPayload.historicalHourlyContext.available, false);
  const fallbackHtml = renderWaitTimes(emptyPayload);
  assert.match(fallbackHtml, /No hourly check-ins/);
  assert.doesNotMatch(fallbackHtml, /\bNaN\b|hourly-numbers|data-lead-insight="tenex-hourly"/);
});

test('SHOW_LIVE_WAIT_TIMES defaults to false off-season, hiding /wait-times links on CountyPage while keeping /wait-times intact', () => {
  assert.equal(SHOW_LIVE_WAIT_TIMES, false);
  const CountyComp = CountyPage as React.ComponentType<{ initialData?: CountyDetailResponse | null }>;
  const countyFixture = {
    fips: '34005',
    countyName: 'Burlington County',
    stateAbbr: 'NJ',
    stateName: 'New Jersey',
    year: 2024,
    availableYears: [2024],
    summarySentence: 'Sample county summary.',
    peerGroupLabel: 'large counties',
    peerCount: 50,
    reportingPct: 100,
    shown: { registered: '300,000', ballots: '200,000' },
    measures: [],
    errata: [],
    changes: [],
    unusual: [],
    findings: [],
    rules: [],
    hasLiveWaitFeed: true,
    isPartial: false,
    partialNote: null,
    isStatisticalCountyRollupState: false,
    vcus: [],
    districts: [],
    companionTables: [],
    unknowns: [],
  } as unknown as CountyDetailResponse;
  const countyHtml = renderToStaticMarkup(
    React.createElement(
      MemoryRouter,
      { initialEntries: ['/places/nj/34005'] },
      React.createElement(CountyComp, { initialData: countyFixture }),
    ),
  );
  assert.doesNotMatch(countyHtml, /href="\/wait-times"/);
  assert.doesNotMatch(countyHtml, /See live wait times/);
});

function makeBurlingtonDualScaleSnapshot(polledUtc: string): WaitTimesActiveSnapshot {
  const vmsRows: WaitTimeRecord[] = [
    {
      site_id: 'burlington_nj_vms:17-32:10',
      facility_name: 'Civic Hall',
      county_fips_2022: '34005',
      state_abbr: 'NJ',
      lat: 40.05,
      lon: -74.76,
      wait_minutes: 12,
      wait_category: null,
      wait_measurement_type: 'continuous',
      people_in_line: 8,
      site_status: 'Open',
      source_edit_utc: polledUtc,
      polled_utc: polledUtc,
    },
    {
      site_id: 'burlington_nj_vms:17-33:11',
      facility_name: 'Library Annex',
      county_fips_2022: '34005',
      state_abbr: 'NJ',
      lat: 40.07,
      lon: -74.78,
      wait_minutes: 18,
      wait_category: null,
      wait_measurement_type: 'continuous',
      people_in_line: 14,
      site_status: 'Open',
      source_edit_utc: polledUtc,
      polled_utc: polledUtc,
    },
  ];
  const tenexRows: WaitTimeRecord[] = [
    {
      site_id: 'tenex_burlingtonnj:civic_hall',
      facility_name: 'Civic Hall',
      county_fips_2022: '34005',
      state_abbr: 'NJ',
      lat: 40.05,
      lon: -74.76,
      wait_minutes: null,
      wait_category: '< 15 min',
      wait_measurement_type: 'coded_interval_right_censored',
      people_in_line: null,
      site_status: 'Active',
      source_edit_utc: null,
      polled_utc: polledUtc,
    },
    {
      site_id: 'tenex_burlingtonnj:north_branch',
      facility_name: 'North Branch',
      county_fips_2022: '34005',
      state_abbr: 'NJ',
      lat: 40.09,
      lon: -74.74,
      wait_minutes: null,
      wait_category: '30-60 minutes',
      wait_measurement_type: 'coded_interval_right_censored',
      people_in_line: null,
      site_status: 'Active',
      source_edit_utc: null,
      polled_utc: polledUtc,
    },
  ];
  return {
    schema_version: 1,
    status: 'active',
    active_election_id: '2026-11-03_general',
    polled_utc: polledUtc,
    feeds: {
      burlington_nj_vms: {
        feed_id: 'burlington_nj_vms',
        county_fips_2022: '34005',
        state_abbr: 'NJ',
        wait_measurement_type: 'continuous',
        status: 'ok',
        record_count: vmsRows.length,
        last_success_utc: polledUtc,
      },
      tenex_burlingtonnj: {
        feed_id: 'tenex_burlingtonnj',
        county_fips_2022: '34005',
        state_abbr: 'NJ',
        wait_measurement_type: 'coded_interval_right_censored',
        status: 'ok',
        record_count: tenexRows.length,
        last_success_utc: polledUtc,
      },
      broward_fl: {
        feed_id: 'broward_fl',
        county_fips_2022: '12011',
        state_abbr: 'FL',
        wait_measurement_type: 'continuous',
        status: 'error',
        record_count: 0,
        last_success_utc: null,
      },
    },
    records: {
      burlington_nj_vms: vmsRows,
      tenex_burlingtonnj: tenexRows,
      broward_fl: [],
    },
  };
}

test('validateWaitTimePollerUrl enforces strict HTTPS /latest origins and explicit localhost DI', () => {
  assert.equal(
    validateWaitTimePollerUrl('https://wait-times.civictechdc.org/latest'),
    'https://wait-times.civictechdc.org/latest',
  );
  assert.equal(
    validateWaitTimePollerUrl('https://wait-times.civictechdc.org/latest', {
      allowedOrigins: new Set(['https://wait-times.civictechdc.org']),
    }),
    'https://wait-times.civictechdc.org/latest',
  );
  assert.equal(
    validateWaitTimePollerUrl('https://wait-times.civictechdc.org/latest', {
      allowedOrigins: new Set(['https://other.civictechdc.org']),
    }),
    null,
  );

  // Localhost is rejected by default and accepted only via explicit test/dev DI.
  assert.equal(validateWaitTimePollerUrl('http://localhost:8787/latest'), null);
  assert.equal(validateWaitTimePollerUrl('http://127.0.0.1:8787/latest'), null);
  assert.equal(
    validateWaitTimePollerUrl('http://localhost:8787/latest', { allowLocalhost: true }),
    'http://localhost:8787/latest',
  );
  assert.equal(
    validateWaitTimePollerUrl('http://127.0.0.1:8787/latest', { allowLocalhost: true }),
    'http://127.0.0.1:8787/latest',
  );

  // Planted negative controls
  for (const bad of [
    '',
    null,
    undefined,
    'http://wait-times.civictechdc.org/latest',
    'https://user:pass@wait-times.civictechdc.org/latest',
    'https://wait-times.civictechdc.org/latest?debug=1',
    'https://wait-times.civictechdc.org/latest#frag',
    'https://wait-times.civictechdc.org/health',
    'https://wait-times.civictechdc.org/',
    'https://169.254.169.254/latest',
    'https://[::1]/latest',
    'https://2130706433/latest',
    'https://poller.localhost/latest',
    'https://internal/latest',
    'https://metadata.google.internal/latest',
    'https://poller.local/latest',
    'https://host.home.arpa/latest',
    'https://svc.corp/latest',
    'https://wait.private/latest',
    'https://box.localdomain/latest',
    'https://router.lan/latest',
    'https://portal.intranet/latest',
    'https://node.home/latest',
    'file:///etc/passwd',
  ]) {
    assert.equal(validateWaitTimePollerUrl(bad), null, `expected rejection for ${String(bad)}`);
  }
});

test('dd-oddw active snapshot renders live state, separates Burlington NJ 34005 scales, and strips extra PII fields', async () => {
  const polledUtc = '2026-11-03T14:00:00.000Z';
  const clean = makeBurlingtonDualScaleSnapshot(polledUtc);
  const dirty = structuredClone(clean) as unknown as Record<string, unknown>;
  dirty.error = 'PRIVATE BODY https://upstream.invalid/?token=secret_token';
  Object.assign((dirty.feeds as Record<string, Record<string, unknown>>).burlington_nj_vms!, {
    last_error: 'raw body',
    stack: 'private trace',
  });
  Object.assign(
    ((dirty.records as Record<string, Record<string, unknown>[]>).burlington_nj_vms!)[0]!,
    {
      Editor: 'secret_editor',
      POCEmail: 'secret@example.gov',
      POCphone: '609-555-0199',
    },
  );

  let seenUserAgent = '';
  let seenRedirect = '';
  const fetched = await fetchLatestWaitTimesSnapshot('https://wait-times.civictechdc.org/latest', {
    nowIso: polledUtc,
    fetchFn: async (_input, init) => {
      seenRedirect = String(init?.redirect ?? '');
      seenUserAgent = new Headers(init?.headers).get('user-agent') ?? '';
      return new Response(JSON.stringify(dirty), {
        status: 200,
        headers: { 'Content-Type': 'application/json; charset=utf-8' },
      });
    },
  });

  assert.equal(seenRedirect, 'error');
  assert.match(seenUserAgent, /dad-data-wait-time-poller/);
  assert.equal(fetched.status, 'active');
  assert.equal(fetched.active_election_id, '2026-11-03_general');
  assert.deepEqual(
    Object.keys(fetched.records.burlington_nj_vms![0]!).sort(),
    [...ALLOWED_TELEMETRY_KEYS].sort(),
  );
  assert.doesNotMatch(
    JSON.stringify(fetched),
    /secret_editor|secret@example\.gov|555-0199|PRIVATE BODY|secret_token|private trace|raw body/i,
  );

  const store = buildCoreStoreFromTables({
    catalog: emptyCatalog(),
    dimStates: [
      { State_Abbr: 'NJ', state_fips: '34', state_full: 'New Jersey', is_territory: false },
      { State_Abbr: 'FL', state_fips: '12', state_full: 'Florida', is_territory: false },
    ],
    dimCounties: [
      { county_fips_2022: '34005', State_Abbr: 'NJ', county_name: 'Burlington County' },
      { county_fips_2022: '12011', State_Abbr: 'FL', county_name: 'Broward County' },
    ],
    errataRows: [],
    ericTimeline: [],
  });

  // Even with an empty off-cycle mockStore, the verified active Worker snapshot drives live state.
  const payload = await buildWaitTimesPayload(
    store,
    new InMemoryWaitTimesStore(),
    polledUtc,
    async () => [],
    async () => fetched,
  );

  assert.equal(payload.activeElection, true);
  assert.equal(payload.activeWindow?.election_id, '2026-11-03_general');
  assert.equal(payload.liveSnapshot.status, 'active');
  assert.equal(payload.liveSnapshot.polledUtc, polledUtc);
  assert.deepEqual(Object.keys(payload.liveSnapshot.recordsByFeedId).sort(), [
    'broward_fl',
    'burlington_nj_vms',
    'tenex_burlingtonnj',
  ]);

  const vmsItem = payload.feeds.find((f) => f.feedId === 'burlington_nj_vms')!;
  const tenexItem = payload.feeds.find((f) => f.feedId === 'tenex_burlingtonnj')!;
  const browardItem = payload.feeds.find((f) => f.feedId === 'broward_fl')!;

  // Burlington NJ 34005 scales NEVER merge.
  assert.equal(vmsItem.countyFips, '34005');
  assert.equal(tenexItem.countyFips, '34005');
  assert.equal(vmsItem.lastStatus, 'ok');
  assert.equal(vmsItem.liveRecordCount, 2);
  assert.deepEqual(vmsItem.liveSummary, {
    measurementType: 'continuous',
    recordCount: 2,
    medianWaitMinutes: 15,
    maxWaitMinutes: 18,
    sitesWithWaitMinutes: 2,
    categoryCounts: null,
  });
  assert.equal(tenexItem.lastStatus, 'ok');
  assert.equal(tenexItem.liveRecordCount, 2);
  assert.deepEqual(tenexItem.liveSummary, {
    measurementType: 'coded_interval_right_censored',
    recordCount: 2,
    medianWaitMinutes: null,
    maxWaitMinutes: null,
    sitesWithWaitMinutes: 0,
    categoryCounts: Object.assign(Object.create(null), { '< 15 min': 1, '30-60 minutes': 1 }),
  });
  assert.equal(browardItem.lastStatus, 'error');
  assert.equal(browardItem.liveRecordCount, 0);
  assert.equal(browardItem.liveSummary, null);

  const html = renderWaitTimes(payload);
  assert.match(html, /How long are the lines right now\?/);
  assert.match(html, /Election today · 2026-11-03_general/);
  assert.match(html, /Burlington County \(VMS WaitStatus\)/);
  assert.match(html, /Burlington County \(Tenex ElectionLink\)/);
  assert.doesNotMatch(html, /secret_editor|secret@example\.gov|555-0199/i);
});

test('dd-oddw fails closed to standby on bad origin, malformed/PII payloads, prototype traps, oversized bodies, and timeouts', async () => {
  const polledUtc = '2026-11-03T14:00:00.000Z';
  let fetchCalled = 0;
  const neverFetch: typeof fetch = async () => {
    fetchCalled += 1;
    throw new Error('fetch should not be called');
  };

  // Unconfigured or bad origin -> zero network requests, immediate standby.
  assert.deepEqual(await fetchLatestWaitTimesSnapshot(null, { fetchFn: neverFetch }), STANDBY_WAIT_TIMES_SNAPSHOT);
  assert.deepEqual(
    await fetchLatestWaitTimesSnapshot('http://wait-times.civictechdc.org/latest', { fetchFn: neverFetch }),
    STANDBY_WAIT_TIMES_SNAPSHOT,
  );
  assert.deepEqual(
    await fetchLatestWaitTimesSnapshot('http://localhost:8787/latest', { fetchFn: neverFetch }),
    STANDBY_WAIT_TIMES_SNAPSHOT,
  );
  assert.equal(fetchCalled, 0);

  // HTTP error, non-JSON content-type, malformed JSON -> standby.
  for (const resp of [
    new Response('error', { status: 503, headers: { 'Content-Type': 'application/json' } }),
    new Response('<html>ok</html>', { status: 200, headers: { 'Content-Type': 'text/html' } }),
    new Response('{not-json', { status: 200, headers: { 'Content-Type': 'application/json' } }),
  ]) {
    const out = await fetchLatestWaitTimesSnapshot('https://wait-times.civictechdc.org/latest', {
      nowIso: polledUtc,
      fetchFn: async () => resp,
    });
    assert.deepEqual(out, STANDBY_WAIT_TIMES_SNAPSHOT);
  }

  // Oversized response (both Content-Length header AND streaming overflow without header) cancels stream -> standby.
  let headerCancelled = 0;
  const headerOversized = await fetchLatestWaitTimesSnapshot('https://wait-times.civictechdc.org/latest', {
    nowIso: polledUtc,
    maxBytes: 256,
    fetchFn: async () =>
      new Response(
        new ReadableStream({
          cancel() {
            headerCancelled += 1;
          },
        }),
        {
          status: 200,
          headers: { 'Content-Type': 'application/json', 'Content-Length': '1024' },
        },
      ),
  });
  assert.deepEqual(headerOversized, STANDBY_WAIT_TIMES_SNAPSHOT);
  assert.equal(headerCancelled, 1);

  let streamCancelled = 0;
  const streamOversized = await fetchLatestWaitTimesSnapshot('https://wait-times.civictechdc.org/latest', {
    nowIso: polledUtc,
    maxBytes: 256,
    fetchFn: async () =>
      new Response(
        new ReadableStream({
          pull(controller) {
            controller.enqueue(new Uint8Array(200).fill(65));
          },
          cancel() {
            streamCancelled += 1;
          },
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
  });
  assert.deepEqual(streamOversized, STANDBY_WAIT_TIMES_SNAPSHOT);
  assert.equal(streamCancelled, 1);

  // Stalled body stream exceeding timeoutMs cancels stream -> standby.
  let timedOutCancelled = 0;
  const timedOut = await fetchLatestWaitTimesSnapshot('https://wait-times.civictechdc.org/latest', {
    nowIso: polledUtc,
    timeoutMs: 60,
    fetchFn: async () =>
      new Response(
        new ReadableStream({
          start() {},
          cancel() {
            timedOutCancelled += 1;
          },
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
  });
  assert.deepEqual(timedOut, STANDBY_WAIT_TIMES_SNAPSHOT);
  assert.equal(timedOutCancelled, 1);

  // Planted PII / contact-detail / scale-mismatch / future-timestamp / prototype-trap controls fail closed.
  const base = makeBurlingtonDualScaleSnapshot(polledUtc);
  const badVariants: unknown[] = [
    { ...base, schema_version: 2 },
    { ...base, polled_utc: '2026-11-03T15:00:00.000Z' }, // future > 60s skew
    { ...base, active_election_id: 'clerk@county.gov' },
    (() => {
      const c = structuredClone(base);
      c.records.burlington_nj_vms![0]!.facility_name = 'Hall clerk@county.gov';
      return c;
    })(),
    (() => {
      const c = structuredClone(base);
      c.records.burlington_nj_vms![0]!.facility_name = 'Hall 609-555-0199';
      return c;
    })(),
    (() => {
      const c = structuredClone(base);
      c.records.burlington_nj_vms![0]!.site_id = 'tenex_burlingtonnj:wrong_feed';
      return c;
    })(),
    (() => {
      const c = structuredClone(base);
      c.records.burlington_nj_vms![0]!.wait_measurement_type = 'coded_interval_right_censored';
      return c;
    })(),
    (() => {
      const c = structuredClone(base);
      return {
        ...c,
        feeds: {
          ...c.feeds,
          burlington_nj_vms: { ...c.feeds.burlington_nj_vms!, record_count: 99 },
        },
      };
    })(),
    JSON.parse(
      JSON.stringify(base).replace(
        '"feeds":{',
        '"feeds":{"__proto__":{"polluted":true},"constructor":{"prototype":{"polluted":true}},',
      ),
    ),
  ];
  for (const variant of badVariants) {
    assert.deepEqual(parseLatestWaitTimesSnapshot(variant, FEED_REGISTRY.feeds, polledUtc), STANDBY_WAIT_TIMES_SNAPSHOT);
  }
  assert.equal(Object.hasOwn(Object.prototype, 'polluted'), false);
});

test('dd-oddw prototype-key wait_category labels and NaN timeoutMs/maxBytes fail safely', async () => {
  const polledUtc = '2026-11-03T14:00:00.000Z';
  const protoLabels = ['toString', 'constructor', '__proto__'] as const;
  const tenexProtoRows: WaitTimeRecord[] = protoLabels.map((label, idx) => ({
    site_id: `tenex_burlingtonnj:site_${idx}`,
    facility_name: `Site ${idx}`,
    county_fips_2022: '34005',
    state_abbr: 'NJ',
    lat: 40.05,
    lon: -74.76,
    wait_minutes: null,
    wait_category: label,
    wait_measurement_type: 'coded_interval_right_censored',
    people_in_line: null,
    site_status: 'Active',
    source_edit_utc: null,
    polled_utc: polledUtc,
  }));
  const protoSnapshot: WaitTimesActiveSnapshot = {
    schema_version: 1,
    status: 'active',
    active_election_id: '2026-11-03_general',
    polled_utc: polledUtc,
    feeds: {
      tenex_burlingtonnj: {
        feed_id: 'tenex_burlingtonnj',
        county_fips_2022: '34005',
        state_abbr: 'NJ',
        wait_measurement_type: 'coded_interval_right_censored',
        status: 'ok',
        record_count: tenexProtoRows.length,
        last_success_utc: polledUtc,
      },
    },
    records: {
      tenex_burlingtonnj: tenexProtoRows,
    },
  };
  const store = buildCoreStoreFromTables({
    catalog: emptyCatalog(),
    dimStates: [{ State_Abbr: 'NJ', state_fips: '34', state_full: 'New Jersey', is_territory: false }],
    dimCounties: [{ county_fips_2022: '34005', State_Abbr: 'NJ', county_name: 'Burlington County' }],
    errataRows: [],
    ericTimeline: [],
  });
  const payload = await buildWaitTimesPayload(
    store,
    new InMemoryWaitTimesStore(),
    polledUtc,
    async () => [],
    async () => protoSnapshot,
  );
  const tenex = payload.feeds.find((f) => f.feedId === 'tenex_burlingtonnj')!;
  assert.ok(tenex.liveSummary);
  assert.equal(tenex.liveSummary.recordCount, 3);
  assert.equal(Object.getPrototypeOf(tenex.liveSummary.categoryCounts), null);
  assert.equal(tenex.liveSummary.categoryCounts?.toString, 1);
  assert.equal(tenex.liveSummary.categoryCounts?.constructor, 1);
  assert.equal(tenex.liveSummary.categoryCounts?.['__proto__'], 1);
  assert.equal(Object.getPrototypeOf(payload.liveSnapshot.feedsById), null);
  assert.equal(Object.getPrototypeOf(payload.liveSnapshot.recordsByFeedId), null);
  assert.equal(Object.hasOwn(tenex.liveSummary.categoryCounts!, '__proto__'), true);
  assert.equal(Object.hasOwn(Object.prototype, 'polluted'), false);
  const roundTripped = JSON.parse(JSON.stringify(payload)) as typeof payload;
  const rtTenex = roundTripped.feeds.find((f) => f.feedId === 'tenex_burlingtonnj')!;
  assert.equal(rtTenex.liveSummary?.categoryCounts?.toString, 1);
  assert.equal(rtTenex.liveSummary?.categoryCounts?.constructor, 1);

  // NaN / non-finite timeoutMs and maxBytes fall back to safe defaults (never disable cap/timeout).
  let oversizedCancelled = 0;
  let sawValidSignal = false;
  const nanOversized = await fetchLatestWaitTimesSnapshot('https://wait-times.civictechdc.org/latest', {
    nowIso: polledUtc,
    timeoutMs: Number.NaN,
    maxBytes: Number.NaN,
    fetchFn: async (_input, init) => {
      sawValidSignal = init?.signal instanceof AbortSignal;
      return new Response(
        new ReadableStream({
          cancel() {
            oversizedCancelled += 1;
          },
        }),
        {
          status: 200,
          headers: { 'Content-Type': 'application/json', 'Content-Length': String(16 * 1024 * 1024 + 1) },
        },
      );
    },
  });
  assert.equal(sawValidSignal, true);
  assert.equal(oversizedCancelled, 1);
  assert.deepEqual(nanOversized, STANDBY_WAIT_TIMES_SNAPSHOT);

  // Finite valid response succeeds even when NaN/Infinity options are supplied (defaults apply).
  const nanOk = await fetchLatestWaitTimesSnapshot('https://wait-times.civictechdc.org/latest', {
    nowIso: polledUtc,
    timeoutMs: Number.POSITIVE_INFINITY,
    maxBytes: Number.NaN,
    fetchFn: async () =>
      new Response(JSON.stringify(protoSnapshot), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
  });
  assert.equal(nanOk.status, 'active');
  assert.equal(nanOk.records.tenex_burlingtonnj?.length, 3);
});

test('server/sources.ts and static/sources.ts maintain 100% export parity', () => {
  const staticSrc = fs.readFileSync(path.resolve(import.meta.dirname, '../static/sources.ts'), 'utf-8');
  const staticExportNames = new Set<string>();
  for (const match of staticSrc.matchAll(/^export\s+(?:async\s+)?(?:const|function)\s+(\w+)/gm)) {
    staticExportNames.add(match[1]!);
  }
  for (const match of staticSrc.matchAll(/^export\s*\{\s*([^}]+)\s*\}/gm)) {
    for (const part of match[1]!.split(',')) {
      const name = part.trim().split(/\s+as\s+/).pop()?.trim();
      if (name) staticExportNames.add(name);
    }
  }
  const serverExportNames = new Set(Object.keys(serverSources));
  assert.deepEqual([...staticExportNames].sort(), [...serverExportNames].sort());
});
