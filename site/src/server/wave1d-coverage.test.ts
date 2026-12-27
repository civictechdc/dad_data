import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { StaticRouter } from 'react-router-dom';
import { classifyEavsSentinel, cleanNumeric, EAVS_SENTINEL_LABELS } from './analytics.js';
import type { DdkCatalogState } from './catalog.js';
import { computeStateMetric, getMetricFromCounty, MEASURE_SPECS } from './core-store.js';
import { buildTableDetail } from './data-library.js';
import {
  buildCoreStoreFromTables,
  getCountyDetail,
  getExploreData,
  getFindingById,
  getStateDetail,
  withCoreStoreForTest,
} from './data-service.js';
import { plainErratum } from './errata-text.js';
import { MISSING_LABEL, whyMissing } from './missing.js';
import { addUp } from './offices.js';
import { buildQuestionDetail } from './question-pages.js';
import { searchIndex, type SearchIndex } from './search.js';
import { buildTopicDetail } from './topic-pages.js';
import { topicsOfTable } from './topics.js';
import { BandChart, MeasureRangeBar, ReportingBarsChart, ScatterPlot, StateTileMap } from '../client/components/Charts.js';
import { MeasureList } from '../client/components/PlaceSections.js';
import { SearchResultsView } from '../client/components/SearchResultsView.js';

function renderInRouter(element: React.ReactElement): string {
  return renderToStaticMarkup(React.createElement(StaticRouter, { location: '/' }, element));
}

const DARK_GOLD_ALIASES = [
  'mail-lifecycle-funnel-7state',
  'county-election-budgets-harmonized',
  'usps-rto-county-exposure-2026',
  'usps-spm-county-rollup',
  'verified-voting-dre-audit-2024-jurisdiction',
] as const;

test('Dataset search returns matched datasets visibly, sets bestMatch, and never renders Nothing matched', () => {
  const index: SearchIndex = {
    yearSpan: '2004 to 2024',
    states: [{ name: 'Pennsylvania', abbr: 'PA' }],
    counties: [{ name: 'Clark County', stateAbbr: 'NV', fips: '32003' }],
    findings: [],
    questions: [],
    datasets: [
      {
        alias: 'county-election-budgets-harmonized',
        name: 'What counties spend on elections',
        layer: 'linked',
        rows: 37723,
        description: 'Election spending by county, harmonized across state reports.',
      },
      {
        alias: 'mail-lifecycle-funnel-7state',
        name: 'What happened to mail ballots in seven states',
        layer: 'linked',
        rows: 1348,
        description: 'Tracks requested, sent, returned, rejected, and counted mail ballots.',
      },
      {
        alias: 'usps-rto-county-exposure-2026',
        name: 'Counties affected by later mail pickup',
        layer: 'linked',
        rows: 3235,
        description: 'Share of each county more than 50 miles from a mail plant.',
      },
    ],
  };

  // Dataset-only match (no jargon expansion) triggers bestMatch -> /data/<alias>
  const onlyDataset = searchIndex(index, 'county-election-budgets-harmonized');
  assert.equal(onlyDataset.groups.datasets.length, 1);
  assert.equal(onlyDataset.totalCount, 1);
  assert.ok(onlyDataset.bestMatch);
  assert.equal(onlyDataset.bestMatch.to, '/data/county-election-budgets-harmonized');
  assert.equal(onlyDataset.bestMatch.badge, 'Matched to places');
  const onlyDatasetHtml = renderInRouter(React.createElement(SearchResultsView, { data: onlyDataset }));
  assert.doesNotMatch(onlyDatasetHtml, /Nothing matched/);
  assert.match(onlyDatasetHtml, /Data tables \(1\)/);
  assert.match(onlyDatasetHtml, /\/data\/county-election-budgets-harmonized/);
  assert.match(onlyDatasetHtml, /Matched to places/);

  // Queries that also trigger mail jargon still render matched datasets visibly
  for (const [query, expectedAlias] of [
    ['usps-rto-county-exposure-2026', 'usps-rto-county-exposure-2026'],
    ['mail_lifecycle_funnel_7state', 'mail-lifecycle-funnel-7state'],
  ] as const) {
    const res = searchIndex(index, query);
    assert.equal(res.groups.datasets.length, 1, query);
    assert.equal(res.groups.datasets[0]!.alias, expectedAlias, query);
    const html = renderInRouter(React.createElement(SearchResultsView, { data: res }));
    assert.doesNotMatch(html, /Nothing matched/);
    assert.match(html, /Data tables \(1\)/);
    assert.match(html, new RegExp(`/data/${expectedAlias}`));
  }

  const empty = searchIndex(index, 'nonexistent-xyz-token');
  assert.equal(empty.totalCount, 0);
  const emptyHtml = renderInRouter(React.createElement(SearchResultsView, { data: empty }));
  assert.match(emptyHtml, /Nothing matched/);
});

test('All five dark Gold tables map to owning topics even without catalog tags, and live topic panels surface them', async () => {
  assert.deepEqual(topicsOfTable('mail-lifecycle-funnel-7state', []), ['mail-voting']);
  assert.deepEqual(topicsOfTable('usps-rto-county-exposure-2026', []), ['mail-voting']);
  assert.deepEqual(topicsOfTable('usps-spm-county-rollup', []), ['mail-voting']);
  assert.deepEqual(topicsOfTable('county-election-budgets-harmonized', []), ['money']);
  assert.deepEqual(topicsOfTable('verified-voting-dre-audit-2024-jurisdiction', []), ['machines', 'records']);

  const store = buildCoreStoreFromTables({
    dimStates: [{ State_Abbr: 'PA', state_fips: '42', state_full: 'Pennsylvania', is_territory: false }],
    dimCounties: [{ county_fips_2022: '42003', State_Abbr: 'PA', county_name: 'ALLEGHENY COUNTY' }],
    errataRows: [],
    ericTimeline: [],
  });
  const [mail, money, machines, records] = await Promise.all([
    buildTopicDetail(store, 'mail-voting'),
    buildTopicDetail(store, 'money'),
    buildTopicDetail(store, 'machines'),
    buildTopicDetail(store, 'records'),
  ]);
  assert.ok(mail && money && machines && records);
  const allLinks = [
    ...mail.panels,
    ...money.panels,
    ...machines.panels,
    ...records.panels,
  ].flatMap((p) => (p.link ? [p.link.to] : []));
  for (const alias of DARK_GOLD_ALIASES) {
    assert.ok(allLinks.includes(`/data/${alias}`), `missing topic panel link for ${alias}`);
  }
  for (const topic of [mail, money, machines, records]) {
    assert.doesNotMatch(JSON.stringify(topic.panels), /NaN|undefined|null/, topic.slug);
  }
});

test('Round-13 32/50 caveat, honest direct-SPAE wait copy, and Clark County Confidential public-record note are surfaced', async () => {
  const store = buildCoreStoreFromTables({
    dimStates: [{ State_Abbr: 'NV', state_fips: '32', state_full: 'Nevada', is_territory: false }],
    dimCounties: [{ county_fips_2022: '32003', State_Abbr: 'NV', county_name: 'CLARK COUNTY' }],
    mart2: [{ Year: 2024, State_Abbr: 'NV', county_fips_2022: '32003', eavs_mail_ret: 1000, eavs_mail_rej_tot: 10 }],
    errataRows: [],
    ericTimeline: [],
  });

  const missingPage = buildQuestionDetail(store, 'missing')!;
  assert.ok(missingPage.about.limitations.some((l) => /32 of 50 made-up mistakes \(64%\)/.test(l)));

  assert.match(MEASURE_SPECS.wait_minutes!.description, /direct weighted average/i);
  assert.match(MEASURE_SPECS.wait_minutes!.description, /not a modeled estimate/i);
  assert.match(MEASURE_SPECS.wait_minutes!.formula, /no MRP model/i);

  const pollingTopic = (await buildTopicDetail(store, 'polling-places'))!;
  assert.ok(pollingTopic.about.limitations.some((l) => /direct weighted averages/i.test(l) && /not modeled estimates/i.test(l)));

  const fakeCatalog: DdkCatalogState = {
    fetchedAt: Date.now(),
    catalogVersion: 'test',
    activeReleaseId: 'test',
    releaseManifestUrl: '',
    tableMap: new Map(),
    datasets: [
      {
        alias: 'polling-wait-times-mrp-county',
        name: 'Wait times',
        layer: 'linked',
        description: 'Direct SPAE waits.',
        rows: 3144,
        sizeBytes: 1000,
        columns: ['Year'],
        columnDetails: [{ name: 'Year', type: 'integer', description: 'Year' }],
        rowMeaning: 'One county.',
        warnings: [],
        technicalNotes: '',
        publishers: [],
        madeFrom: [],
        geography: 'US',
        years: '2024',
        citation: '',
        origin: 'rule',
        subjects: ['polling-access-waits'],
        files: [],
        url: null,
      },
      {
        alias: 'nv-ballots-by-county',
        name: 'Nevada ballots',
        layer: 'source',
        description: 'NV CVRs.',
        rows: 17,
        sizeBytes: 1000,
        columns: ['Year'],
        columnDetails: [{ name: 'Year', type: 'integer', description: 'Year' }],
        rowMeaning: 'One county.',
        warnings: [],
        technicalNotes: '',
        publishers: [],
        madeFrom: [],
        geography: 'NV',
        years: '2026',
        citation: '',
        origin: 'publisher',
        subjects: ['turnout-benchmarks'],
        files: [],
        url: null,
      },
    ],
  };
  const waitDetail = buildTableDetail(fakeCatalog, 'polling-wait-times-mrp-county')!;
  assert.ok(waitDetail.warnings.some((w) => /direct weighted survey averages/i.test(w) && /mrp/i.test(w)));
  const nvDetail = buildTableDetail(fakeCatalog, 'nv-ballots-by-county')!;
  assert.ok(nvDetail.warnings.some((w) => /Confidential/.test(w) && /public release/i.test(w)));

  await withCoreStoreForTest(store, async () => {
    const clark = (await getCountyDetail('32003', 2024))!;
    assert.ok((clark.unknowns ?? []).some((u) => /Confidential/.test(u) && /public release/i.test(u) && /not a leaked file/i.test(u)));
  });
});

test('Inline partialCoverage propagates cleanly (PA 2022 74.66%) and keeps partial_intra_county distinct from partial_dropped_mcds_material', async () => {
  const store = buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'PA', state_fips: '42', state_full: 'Pennsylvania', is_territory: false },
      { State_Abbr: 'IL', state_fips: '17', state_full: 'Illinois', is_territory: false, eavs_reporting_grain: 'county_and_board' },
      { State_Abbr: 'WI', state_fips: '55', state_full: 'Wisconsin', is_territory: false, eavs_reporting_grain: 'municipality' },
    ],
    dimCounties: [
      { county_fips_2022: '42003', State_Abbr: 'PA', county_name: 'ALLEGHENY COUNTY' },
      { county_fips_2022: '42101', State_Abbr: 'PA', county_name: 'PHILADELPHIA COUNTY' },
      { county_fips_2022: '17031', State_Abbr: 'IL', county_name: 'COOK COUNTY' },
      { county_fips_2022: '55079', State_Abbr: 'WI', county_name: 'MILWAUKEE COUNTY', is_statistical_county_rollup: true },
    ],
    mart1: [
      { Year: 2022, State_Abbr: 'PA', eavs_regist_tot: 1000000 },
      { Year: 2022, State_Abbr: 'IL', eavs_regist_tot: 3100000 },
      { Year: 2022, State_Abbr: 'WI', eavs_regist_tot: 500000 },
    ],
    mart2: [
      { Year: 2022, State_Abbr: 'PA', county_fips_2022: '42003', eavs_mail_ret: null, eavs_mail_rej_tot: null },
      { Year: 2022, State_Abbr: 'PA', county_fips_2022: '42101', eavs_mail_ret: 100000, eavs_mail_rej_tot: 1500, eavs_mail_rejection_rate: 0.015 },
      { Year: 2022, State_Abbr: 'IL', county_fips_2022: '17031', is_partial_county_reporting: true, dropped_muni_voter_share: 0, county_rollup_completeness_tier: 'partial_intra_county', eavs_mail_ret: 100000, eavs_mail_rej_tot: 1000, eavs_mail_rejection_rate: 0.01 },
      { Year: 2022, State_Abbr: 'WI', county_fips_2022: '55079', is_partial_county_reporting: true, dropped_muni_voter_share: 0.155, county_rollup_completeness_tier: 'partial_dropped_mcds_material', eavs_mail_ret: 40000, eavs_mail_rej_tot: 200, eavs_mail_rejection_rate: 0.005, is_statistical_county_rollup: true },
    ],
    timeseries: [
      { Year: 2022, State_Abbr: 'PA', FIPSCode: '4200300000', county_fips: '42003', regist_tot: 253400, mail_ret: null, mail_rej_tot: null },
      { Year: 2022, State_Abbr: 'PA', FIPSCode: '4210100000', county_fips: '42101', regist_tot: 746600, mail_ret: 100000, mail_rej_tot: 1500 },
      { Year: 2022, State_Abbr: 'IL', FIPSCode: '1703100000', county_fips: '17031', regist_tot: 3100000, mail_ret: 100000, mail_rej_tot: 1000 },
      { Year: 2022, State_Abbr: 'WI', FIPSCode: '5507900000', county_fips: '55079', regist_tot: 500000, mail_ret: 40000, mail_rej_tot: 200 },
    ],
    errataRows: [],
    ericTimeline: [],
  });

  await withCoreStoreForTest(store, async () => {
    const metric = computeStateMetric(store, 'PA', 2022, 'mail_rejection_rate');
    assert.ok(Math.abs(metric.coverage - 0.7466) < 1e-6);

    const pa = (await getStateDetail('PA', 2022))!;
    const mail = pa.measures.find((m) => m.key === 'mail_rejection_rate')!;
    assert.ok(Math.abs((mail.partialCoverage ?? 0) - 0.7466) < 1e-6);
    assert.match(mail.coverageNote ?? '', /about 75% of the voters in Pennsylvania/);

    const measureHtml = renderInRouter(
      React.createElement(MeasureList, {
        measures: [mail],
        showNumbers: true,
        typicalLabel: 'Typical state',
        view: { level: 'state', year: 2022 },
      }),
    );
    assert.match(measureHtml, /Covers ~75% of voters/);
    assert.match(measureHtml, /~75% covered/);

    const bandHtml = renderInRouter(
      React.createElement(BandChart, {
        series: [{ year: 2022, value: 0.015, peerMedian: 0.012, peerP25: 0.008, peerP75: 0.02, partialCoverage: 0.7466, coverageNote: mail.coverageNote }],
        placeLabel: 'Pennsylvania',
        peerLabel: 'Other states',
        unit: 'percent',
        showTable: true,
      }),
    );
    assert.match(bandHtml, /Under 95% of voters covered/);
    assert.match(bandHtml, /Covers ~75% of voters/);

    const rangeHtml = renderInRouter(
      React.createElement(MeasureRangeBar, {
        value: 0.015,
        peerMedian: 0.012,
        peerP25: 0.008,
        peerP75: 0.02,
        status: 'typical',
        partialCoverage: 0.7466,
        coverageNote: mail.coverageNote,
      }),
    );
    assert.match(rangeHtml, /about 75% of the voters in Pennsylvania/);

    const explore = await getExploreData({ measure: 'mail_rejection_rate', level: 'state', year: 2022 });
    const paRow = explore.rows.find((r) => r.id === 'PA')!;
    assert.ok(Math.abs((paRow.partialCoverage ?? 0) - 0.7466) < 1e-6);
    const scatterHtml = renderInRouter(
      React.createElement(ScatterPlot, {
        points: explore.scatterPoints,
        xLabel: 'Registered voters',
        yLabel: 'Mail ballots rejected',
        yUnit: 'percent',
        xUnit: 'log10',
        pagePath: (p) => `/places/${p.stateAbbr.toLowerCase()}`,
      }),
    );
    assert.match(scatterHtml, /Under 95% covered/);
    assert.match(scatterHtml, /Covers ~75% of voters/);

    const tileHtml = renderInRouter(
      React.createElement(StateTileMap, {
        states: explore.stateMap,
        measureLabel: 'Mail ballots rejected (2022)',
      }),
    );
    assert.match(tileHtml, /from offices with 75% of its voters/);

    const cook = (await getCountyDetail('17031', 2022))!;
    const mke = (await getCountyDetail('55079', 2022))!;
    assert.ok((cook.unknowns ?? []).some((u) => /All local offices inside Cook County are included/.test(u)));
    assert.ok(!(cook.unknowns ?? []).some((u) => /leave out offices/.test(u)));
    assert.ok((mke.unknowns ?? []).some((u) => /leave out offices/.test(u)));
  });
});

test('Strict -88 (Does not apply) vs -99 (Not available) vs blank vs genuine 0.0 across helpers, stores, errata, and charts', async () => {
  assert.equal(classifyEavsSentinel(-88), 'not_applicable');
  assert.equal(classifyEavsSentinel(-888), 'not_applicable');
  assert.equal(classifyEavsSentinel(-99), 'not_available');
  assert.equal(classifyEavsSentinel(-9999), 'not_available');
  assert.equal(classifyEavsSentinel(-77), 'valid_skip');
  assert.equal(classifyEavsSentinel(-66), 'not_asked');
  assert.equal(classifyEavsSentinel(0), null);
  assert.equal(classifyEavsSentinel(null), null);
  assert.equal(cleanNumeric(-88), null);
  assert.equal(cleanNumeric(-99), null);
  assert.equal(cleanNumeric(0), 0);
  assert.equal(EAVS_SENTINEL_LABELS.not_applicable, 'Does not apply');
  assert.equal(EAVS_SENTINEL_LABELS.not_available, 'Not available');
  assert.equal(MISSING_LABEL.not_applicable, 'Does not apply');
  assert.equal(MISSING_LABEL.not_available, 'Not available');
  assert.match(whyMissing('not_applicable', 'voters_per_polling_place', 2024, 'Oregon').sentence, /separate from zero and from “not available”/);
  assert.match(whyMissing('not_available', 'mail_rejection_rate', 2024, 'Test').sentence, /separate from zero and from questions that do not apply/);

  // errata-text handles -88 and -77 explicitly without leaking raw codes
  assert.equal(plainErratum('turnout_ed=-88 (Not applicable)'), 'voters on Election Day: does not apply');
  assert.equal(plainErratum('pollplace_ed_tot is -88'), 'Election Day polling places does not apply');
  assert.equal(plainErratum('mail_rej_tot=-99 (Data not available)'), 'mail ballots rejected: not available');
  assert.equal(plainErratum('prov_rej=-77 (Valid skip)'), 'provisional ballots rejected: valid skip');

  // Office-level -88 excluded from coverage denominator, -99 counts as missing applicable, genuine 0 stays 0
  const metricWithNa = addUp(
    [
      {
        year: 2024,
        stateAbbr: 'XX',
        code: '1',
        surveyRow: 'r1',
        name: 'A',
        countyFips: '99001',
        statewide: false,
        held: new Set(),
        heldInState: new Set(),
        official: new Set(),
        replaced: {},
        rejected: new Set(),
        notApplicable: new Set(['mailReturned', 'mailRejected']),
        size: 50000,
        mailReturned: null,
        mailRejected: null,
      },
      {
        year: 2024,
        stateAbbr: 'XX',
        code: '2',
        surveyRow: 'r2',
        name: 'B',
        countyFips: '99002',
        statewide: false,
        held: new Set(),
        heldInState: new Set(),
        official: new Set(),
        replaced: {},
        rejected: new Set(),
        size: 50000,
        mailReturned: 1000,
        mailRejected: 0,
      },
    ],
    'mail_rejection_rate',
  );
  assert.equal(metricWithNa.value, 0);
  assert.equal(metricWithNa.coverage, 1);

  const store = buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'OR', state_fips: '41', state_full: 'Oregon', is_territory: false },
      { State_Abbr: 'HI', state_fips: '15', state_full: 'Hawaii', is_territory: false },
      { State_Abbr: 'TX', state_fips: '48', state_full: 'Texas', is_territory: false },
    ],
    dimCounties: [
      { county_fips_2022: '41051', State_Abbr: 'OR', county_name: 'MULTNOMAH COUNTY' },
      { county_fips_2022: '15003', State_Abbr: 'HI', county_name: 'HONOLULU COUNTY' },
      { county_fips_2022: '48001', State_Abbr: 'TX', county_name: 'ANDERSON COUNTY' },
    ],
    mart2: [
      { Year: 2024, State_Abbr: 'OR', county_fips_2022: '41051', lif_all_mail_voting_flag: true, eavs_mail_ret: 100000, eavs_mail_rej_tot: 1000, eavs_mail_rejection_rate: 0.01 },
      { Year: 2022, State_Abbr: 'OR', county_fips_2022: '41051', lif_all_mail_voting_flag: true, eavs_mail_ret: 90000, eavs_mail_rej_tot: 900, eavs_mail_rejection_rate: 0.01 },
      { Year: 2024, State_Abbr: 'HI', county_fips_2022: '15003', lif_all_mail_voting_flag: true, eavs_mail_ret: 100000, eavs_mail_rej_tot: 0, eavs_mail_rejection_rate: 0 },
      { Year: 2024, State_Abbr: 'TX', county_fips_2022: '48001', lif_all_mail_voting_flag: false, eavs_mail_ret: null, eavs_mail_rej_tot: null, eavs_mail_rejection_rate: null },
    ],
    timeseries: [
      { Year: 2024, State_Abbr: 'OR', FIPSCode: '4105100000', county_fips: '41051', regist_tot: 500000, turnout_tot: 350000, mail_ret: 100000, mail_rej_tot: 1000, turnout_ed: null, pollplace_ed_tot: 1, pworker_tot: null },
      { Year: 2022, State_Abbr: 'OR', FIPSCode: '4105100000', county_fips: '41051', regist_tot: 490000, turnout_tot: 300000, mail_ret: 90000, mail_rej_tot: 900, turnout_ed: null, pollplace_ed_tot: 1, pworker_tot: null },
      { Year: 2024, State_Abbr: 'HI', FIPSCode: '1500300000', county_fips: '15003', regist_tot: 500000, turnout_tot: 300000, mail_ret: 100000, mail_rej_tot: 0, turnout_ed: 0, pollplace_ed_tot: null, pworker_tot: 50 },
      { Year: 2024, State_Abbr: 'TX', FIPSCode: '4800100000', county_fips: '48001', regist_tot: 30000, turnout_tot: 20000, mail_ret: -99, mail_rej_tot: -99, turnout_ed: null, pollplace_ed_tot: null, pworker_tot: null },
    ],
    scoreState: [
      { State_Abbr: 'OR', Year: 2024, reported_of_applicable_share: 0.71, not_available_of_applicable_share: 0.29, blank_and_anomaly_of_applicable_share: 0, not_applicable_share: 0.14, jurisdictions: 36, completeness_tier: 'low' },
    ],
    errataRows: [],
    ericTimeline: [],
  });

  await withCoreStoreForTest(store, async () => {
    // OR (all-mail, no Election Day turnout reported) => Does not apply in 2024, Not checked in 2022
    assert.equal(computeStateMetric(store, 'OR', 2024, 'voters_per_polling_place').missing, 'not_applicable');
    assert.equal(computeStateMetric(store, 'OR', 2022, 'voters_per_polling_place').missing, 'other_years');
    assert.equal(computeStateMetric(store, 'OR', 2024, 'voters_per_pollworker').missing, 'not_applicable');
    assert.equal(getMetricFromCounty(store.countyYearMap.get('2024:41051')!, 'voters_per_polling_place').missing, 'not_applicable');
    assert.equal(getMetricFromCounty(store.countyYearMap.get('2024:41051')!, 'voters_per_pollworker').missing, 'not_applicable');

    // HI (genuine 0 Election Day turnout & genuine 0 mail rejections) must NOT be relabeled as not_applicable
    const hiCounty = store.countyYearMap.get('2024:15003')!;
    assert.equal(getMetricFromCounty(hiCounty, 'mail_rejection_rate').value, 0);
    assert.equal(getMetricFromCounty(hiCounty, 'voters_per_polling_place').missing, 'incomplete');
    assert.equal(getMetricFromCounty(hiCounty, 'voters_per_polling_place').filed, 0);

    // TX (-99 sentinels) => Not available, never Does not apply and never 0
    assert.equal(computeStateMetric(store, 'TX', 2024, 'mail_rejection_rate').missing, 'not_available');
    assert.equal(computeStateMetric(store, 'TX', 2024, 'voters_per_polling_place').missing, 'not_reported');
    const txDetail = (await getStateDetail('TX', 2024))!;
    assert.equal(txDetail.measures.find((m) => m.key === 'mail_rejection_rate')!.formattedValue, 'Not available');
    assert.equal(txDetail.measures.find((m) => m.key === 'voters_per_polling_place')!.formattedValue, 'No number');

    // Missing finding distinguishes -88 exclusion from -99/blank lowering score
    const missingFinding = await getFindingById('pattern-missing-reporting-2024');
    if (missingFinding) {
      const ctx = missingFinding.context.find((c) => c.id === 'blank-not-zero');
      assert.ok(ctx);
      assert.match(ctx.plainSummary, /questions that do not apply are left out/i);
    }

    // ReportingBarsChart renders notApplicablePct column separately from notAvailablePct
    const barsHtml = renderInRouter(
      React.createElement(ReportingBarsChart, {
        bars: [{ stateAbbr: 'OR', stateName: 'Oregon', reportedPct: 71, notAvailablePct: 29, blankPct: 0, notApplicablePct: 14, tier: 'low', jurisdictions: 36 }],
        lowPct: 80,
        highPct: 90,
        showTable: true,
      }),
    );
    assert.match(barsHtml, /Does not apply \(excluded\)/);
    assert.match(barsHtml, /14\.0%/);
  });
});
