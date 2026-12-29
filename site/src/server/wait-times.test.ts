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
import type { FeedConfig } from '../normalize.js';
import { buildCoreStoreFromTables } from './data-service.js';
import { FEED_REGISTRY } from './sources.js';
import {
  buildWaitTimesPayload,
  formatMeasurementTypeLabel,
  formatPollScheduleLabel,
  resolveFeedDisplayName,
  resolveFeedPortalUrl,
  summarizeTenexHourlyCheckins,
  validatePortalUrl,
  type WaitTimesPayload,
} from './wait-times.js';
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
