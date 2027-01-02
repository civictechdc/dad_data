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
import { buildFindings } from './findings.js';
import { MISSING_LABEL, whyMissing } from './missing.js';
import { addUp, mainReason } from './offices.js';
import { buildQuestionDetail, formatCheckTestLimitation } from './question-pages.js';
import { percent } from '../percent.js';
import { searchIndex, type SearchIndex } from './search.js';
import { loadCheckTests } from './sources.js';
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

  // Queries that also trigger mail jargon still jump straight to exact dataset alias and render visibly
  for (const [query, expectedAlias] of [
    ['usps-rto-county-exposure-2026', 'usps-rto-county-exposure-2026'],
    ['mail_lifecycle_funnel_7state', 'mail-lifecycle-funnel-7state'],
  ] as const) {
    const res = searchIndex(index, query);
    assert.equal(res.groups.datasets.length, 1, query);
    assert.equal(res.groups.datasets[0]!.alias, expectedAlias, query);
    assert.equal(res.bestMatch?.to, `/data/${expectedAlias}`, query);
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
    dimStates: [
      { State_Abbr: 'CA', state_fips: '06', state_full: 'California', is_territory: false },
      { State_Abbr: 'FL', state_fips: '12', state_full: 'Florida', is_territory: false },
      { State_Abbr: 'GA', state_fips: '13', state_full: 'Georgia', is_territory: false },
      { State_Abbr: 'ME', state_fips: '23', state_full: 'Maine', is_territory: false },
      { State_Abbr: 'NC', state_fips: '37', state_full: 'North Carolina', is_territory: false },
      { State_Abbr: 'ND', state_fips: '38', state_full: 'North Dakota', is_territory: false },
      { State_Abbr: 'NV', state_fips: '32', state_full: 'Nevada', is_territory: false },
      { State_Abbr: 'PA', state_fips: '42', state_full: 'Pennsylvania', is_territory: false },
      { State_Abbr: 'VA', state_fips: '51', state_full: 'Virginia', is_territory: false },
    ],
    dimCounties: [
      { county_fips_2022: '32031', State_Abbr: 'NV', county_name: 'WASHOE COUNTY' },
      { county_fips_2022: '42003', State_Abbr: 'PA', county_name: 'ALLEGHENY COUNTY' },
    ],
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

  // P1 #5: verify exact channel labels, deduplicated election_id, SPM nativePct <= 100 & warning, and comparable budget counts/years
  const funnelPanel = mail.panels.find((p) => p.id === 'mail-lifecycle-7state')!;
  assert.ok(funnelPanel.table);
  const seenStates = new Set<string>();
  for (const row of funnelPanel.table.rows) {
    const stateName = row[0]!.text;
    assert.ok(!seenStates.has(stateName), `duplicate state row ${stateName}`);
    seenStates.add(stateName);
    assert.notEqual(stateName, 'Nevada', 'only Washoe County is in the file');
    if (stateName.endsWith(' (military and overseas)')) {
      assert.equal(row[5]!.text, 'Military and overseas only', stateName);
    } else if (stateName.endsWith(' (without military and overseas)')) {
      assert.equal(row[5]!.text, 'Mail only (drop box separated)', stateName);
    } else if (['North Carolina', 'Georgia', 'Maine', 'Washoe County, Nevada'].includes(stateName)) {
      assert.equal(row[5]!.text, 'Mail incl. military/overseas; drop box separated', stateName);
    } else {
      assert.equal(row[5]!.text, 'Mail and drop box combined', stateName);
    }
  }

  // In the seven states' files only a count that we hide, or one marked as wrong, is missing for returns.
  assert.doesNotMatch(funnelPanel.note!, /doesn’t give a complete return count/);
  const hiddenRows = funnelPanel.table.rows.filter((r) => r[2]!.text === 'Hidden');
  assert.ok(hiddenRows.length > 0, 'expected live mail panel to include at least one privacy-hidden place');
  const hiddenSentence = funnelPanel.note!.match(/We hide some counts for [^.]+\./)?.[0] ?? '';
  assert.ok(hiddenSentence, 'expected live mail panel note to include the hidden-counts sentence');
  for (const row of hiddenRows) {
    assert.ok(hiddenSentence.includes(row[0]!.text), `the hidden-counts sentence names ${row[0]!.text}`);
  }
  const washoeRow = funnelPanel.table.rows.find((r) => r[0]!.text === 'Washoe County, Nevada');
  assert.ok(washoeRow, 'expected live mail panel to include Washoe County, Nevada');
  assert.deepEqual(washoeRow.slice(2, 5).map((c) => c.text), ['Hidden', 'Not given', 'Cannot calculate']);
  assert.match(funnelPanel.note!, /The file of Washoe County, Nevada doesn’t say how many were rejected\./);

  const spmPanel = mail.panels.find((p) => p.id === 'usps-spm-delivery')!;
  assert.ok(spmPanel.table);
  assert.match(spmPanel.note ?? '', /Do not compare 2024 and 2026 scores directly/i);
  for (const row of spmPanel.table.rows) {
    assert.ok(['Election mail', 'First-class letters'].includes(row[1]!.text), `unexpected mail class label ${row[1]!.text}`);
    const pctMatch = /^(\d+)%$/.exec(row[4]!.text);
    if (pctMatch) assert.ok(Number(pctMatch[1]) <= 100, `nativePct exceeded 100%: ${row[4]!.text}`);
  }

  const budgetPanel = money.panels.find((p) => p.id === 'county-budgets-harmonized')!;
  assert.ok(budgetPanel.table);
  assert.match(budgetPanel.text, /^7 states have county election budgets we can compare for some years, and 1 of them for the four years to 2024\./);
  assert.equal(budgetPanel.table.columns[1], 'Years we can compare');
  assert.doesNotMatch(JSON.stringify(budgetPanel.table.rows), /2014–2025/);

  // Directly confirm VA (only 12 comparable rows, all in 2017) is never inflated to 2014–2025 and ND (0 comparable) stays out of rows
  const vaNdStore = buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'VA', state_fips: '51', state_full: 'Virginia', is_territory: false },
      { State_Abbr: 'ND', state_fips: '38', state_full: 'North Dakota', is_territory: false },
    ],
    dimCounties: [],
    errataRows: [],
    ericTimeline: [],
  });
  const vaNdMoney = (await buildTopicDetail(vaNdStore, 'money'))!;
  const vaNdPanel = vaNdMoney.panels.find((p) => p.id === 'county-budgets-harmonized')!;
  assert.match(vaNdPanel.text, /^1 state has county election budgets we can compare for some years, and 0 of them/);
  assert.equal(vaNdPanel.table!.rows.length, 1);
  assert.equal(vaNdPanel.table!.rows[0]![0]!.text, 'Virginia');
  assert.equal(vaNdPanel.table!.rows[0]![1]!.text, '2017');
  assert.equal(vaNdPanel.table!.rows[0]![2]!.text, '12');
});

test('Latest check_tests.csv recall caveat, honest direct-SPAE wait copy, and Clark County Confidential public-record note are surfaced', async () => {
  const store = buildCoreStoreFromTables({
    dimStates: [{ State_Abbr: 'NV', state_fips: '32', state_full: 'Nevada', is_territory: false }],
    dimCounties: [{ county_fips_2022: '32003', State_Abbr: 'NV', county_name: 'CLARK COUNTY' }],
    mart2: [{ Year: 2024, State_Abbr: 'NV', county_fips_2022: '32003', eavs_mail_ret: 1000, eavs_mail_rej_tot: 10 }],
    errataRows: [],
    ericTimeline: [],
  });

  const missingPage = buildQuestionDetail(store, 'missing')!;
  assert.match(missingPage.about.methodNote, /An empty row for “other” kinds doesn’t/);
  const latest = loadCheckTests().at(-1)!;
  const planted = Number(latest.planted);
  const caught = Number(latest.caught);
  const voterRecall = Number(latest.voter_weighted_recall);
  const limits = missingPage.about.limitations.join(' ');
  assert.ok(
    limits.includes(`we put ${latest.planted} made-up mistakes into a copy of the survey`) &&
      limits.includes(
        `The checks caught ${latest.caught} (${percent(caught / planted, 1)} of the mistakes, covering ${percent(voterRecall, 1)} of the registered voters at those offices).`,
      ),
    limits,
  );
  assert.match(limits, /changes that can really happen, .* The checks took (?:none|\d+) of them for/);

  // Empty-string shock_false_positives MUST NOT coerce to 0 (`Number('') === 0` guard).
  const legacyBlank = formatCheckTestLimitation({
    date: '2026-12-26',
    planted: '50',
    caught: '39',
    voter_weighted_recall: '',
    shock_cases: '6',
    shock_false_positives: '',
  });
  assert.match(legacyBlank, /put 50 made-up mistakes .* caught 39\. Some errors/);
  assert.doesNotMatch(legacyBlank, /can really happen|registered voters/);

  assert.match(MEASURE_SPECS.wait_minutes!.description, /direct weighted average/i);
  assert.match(MEASURE_SPECS.wait_minutes!.description, /not a modeled estimate/i);
  assert.match(MEASURE_SPECS.wait_minutes!.description, /dropped off a mail ballot.*exact written-in times over an hour/i);
  assert.doesNotMatch(MEASURE_SPECS.wait_minutes!.description, /In five states/i);
  assert.match(MEASURE_SPECS.wait_minutes!.formula, /no MRP model/i);
  assert.match(whyMissing('few_answers', 'wait_minutes', 2024, 'Sample County').sentence, /people who voted in person/i);

  const pollingTopic = (await buildTopicDetail(store, 'polling-places'))!;
  assert.ok(pollingTopic.about.limitations.some((l) => /direct weighted averages for people who voted in person/i.test(l) && /not modeled estimates/i.test(l)));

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
        origin: 'model',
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
  assert.doesNotMatch(waitDetail.origin, /statistical model/i);
  assert.match(waitDetail.origin, /direct weighted averages/i);
  const nvDetail = buildTableDetail(fakeCatalog, 'nv-ballots-by-county')!;
  assert.ok(nvDetail.warnings.some((w) => /Confidential/.test(w) && /public release/i.test(w)));

  await withCoreStoreForTest(store, async () => {
    const clark = (await getCountyDetail('32003', 2024))!;
    assert.ok((clark.unknowns ?? []).some((u) => /Confidential/.test(u) && /public release/i.test(u) && /not a leaked file/i.test(u)));
  });
});

test('Inline partialCoverage propagates cleanly (PA 2022 84.66% within the 80%-85% band for a state) and keeps partial_intra_county distinct from partial_dropped_mcds_material', async () => {
  const store = buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'PA', state_fips: '42', state_full: 'Pennsylvania', is_territory: false },
      { State_Abbr: 'IL', state_fips: '17', state_full: 'Illinois', is_territory: false, eavs_reporting_grain: 'county_and_board' },
      { State_Abbr: 'WI', state_fips: '55', state_full: 'Wisconsin', is_territory: false, eavs_reporting_grain: 'municipality' },
    ],
    dimCounties: [
      { county_fips_2022: '42003', State_Abbr: 'PA', county_name: 'ALLEGHENY COUNTY' },
      { county_fips_2022: '42071', State_Abbr: 'PA', county_name: 'LANCASTER COUNTY' },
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
      { Year: 2022, State_Abbr: 'PA', FIPSCode: '4200300000', county_fips: '42003', regist_tot: 100000, mail_ret: null, mail_rej_tot: null },
      { Year: 2022, State_Abbr: 'PA', FIPSCode: '4207100000', county_fips: '42071', regist_tot: 53400, mail_ret: null, mail_rej_tot: null },
      { Year: 2022, State_Abbr: 'PA', FIPSCode: '4210100000', county_fips: '42101', regist_tot: 846600, mail_ret: 100000, mail_rej_tot: 1500 },
      { Year: 2022, State_Abbr: 'IL', FIPSCode: '1703100000', county_fips: '17031', regist_tot: 3100000, mail_ret: 100000, mail_rej_tot: 1000 },
      { Year: 2022, State_Abbr: 'WI', FIPSCode: '5507900000', county_fips: '55079', regist_tot: 500000, mail_ret: 40000, mail_rej_tot: 200 },
    ],
    errataRows: [],
    ericTimeline: [],
  });

  await withCoreStoreForTest(store, async () => {
    const metric = computeStateMetric(store, 'PA', 2022, 'mail_rejection_rate');
    assert.ok(Math.abs(metric.coverage - 0.8466) < 1e-6);

    const pa = (await getStateDetail('PA', 2022))!;
    const mail = pa.measures.find((m) => m.key === 'mail_rejection_rate')!;
    assert.ok(Math.abs((mail.partialCoverage ?? 0) - 0.8466) < 1e-6);
    assert.match(mail.coverageNote ?? '', /about 85% of the voters in Pennsylvania/);

    const measureHtml = renderInRouter(
      React.createElement(MeasureList, {
        measures: [mail],
        showNumbers: true,
        typicalLabel: 'Typical state',
        view: { level: 'state', year: 2022 },
      }),
    );
    assert.match(measureHtml, /Covers ~85% of voters/);
    assert.match(measureHtml, /~85% covered/);

    const bandHtml = renderInRouter(
      React.createElement(BandChart, {
        series: [{ year: 2022, value: 0.015, peerMedian: 0.012, peerP25: 0.008, peerP75: 0.02, partialCoverage: 0.8466, coverageNote: mail.coverageNote }],
        placeLabel: 'Pennsylvania',
        peerLabel: 'Other states',
        unit: 'percent',
        showTable: true,
      }),
    );
    assert.match(bandHtml, /Covers only part of the voters/);
    assert.match(bandHtml, /Covers ~85% of voters/);

    const rangeHtml = renderInRouter(
      React.createElement(MeasureRangeBar, {
        value: 0.015,
        peerMedian: 0.012,
        peerP25: 0.008,
        peerP75: 0.02,
        status: 'typical',
        partialCoverage: 0.8466,
        coverageNote: mail.coverageNote,
      }),
    );
    assert.match(rangeHtml, /about 85% of the voters in Pennsylvania/);

    const explore = await getExploreData({ measure: 'mail_rejection_rate', level: 'state', year: 2022 });
    const paRow = explore.rows.find((r) => r.id === 'PA')!;
    assert.ok(Math.abs((paRow.partialCoverage ?? 0) - 0.8466) < 1e-6);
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
    assert.match(scatterHtml, /Covers only part of the voters/);
    assert.match(scatterHtml, /Covers ~85% of voters/);

    const tileHtml = renderInRouter(
      React.createElement(StateTileMap, {
        states: explore.stateMap,
        measureLabel: 'Mail ballots rejected (2022)',
      }),
    );
    assert.match(tileHtml, /from offices with 85% of its voters/);
    assert.match(tileHtml, /\* Covers only part of the voters/);
    assert.match(tileHtml, />PA\*<\/span>/);
    assert.match(tileHtml, /border:2px dashed/);

    const cook = (await getCountyDetail('17031', 2022))!;
    const mke = (await getCountyDetail('55079', 2022))!;
    assert.ok((cook.unknowns ?? []).some((u) => /Every local office inside Cook County is on the federal file/.test(u)));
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
  assert.match(whyMissing('not_applicable', 'voters_per_polling_place', 2024, 'Oregon').sentence, /not the same as zero, or as no answer/);
  assert.match(whyMissing('not_available', 'mail_rejection_rate', 2024, 'Test').sentence, /not the same as zero/);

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
        heldInCounty: new Set(),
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
        heldInCounty: new Set(),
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

    // Missing finding distinguishes -88/-77/blank_other exclusion from -99/non-other blank lowering score
    const missingFinding = await getFindingById('pattern-missing-reporting-2024');
    assert.ok(missingFinding);
    const ctx = missingFinding.context.find((c) => c.id === 'blank-not-zero');
    assert.ok(ctx);
    assert.match(ctx.plainSummary, /questions that do not apply are left out/i);
    // The scorecard keeps empty “other” rows out of the answers an office owes (`blank_other`).
    assert.match(ctx.plainSummary, /An empty row for “other” kinds doesn’t/);
    assert.match(ctx.technicalDetail, /non-other blank\/anomaly/);
    assert.match(ctx.technicalDetail, /-77 \(valid skip\)/);
    assert.match(ctx.technicalDetail, /blank_other/);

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

test('P1 #1: buildFindings populates partialCoverage and coverageNote end-to-end into BandChart', () => {
  const peerCounties = Array.from({ length: 10 }, (_, idx) => {
    const fips = `42${String(101 + idx * 2).padStart(3, '0')}`;
    const rej = 60 + idx * 5;
    return {
      fips,
      name: `PEER ${idx + 1} COUNTY`,
      mailRet: 10000,
      mailRej: rej,
      regist: 100000,
    };
  });
  const store = buildCoreStoreFromTables({
    dimStates: [{ State_Abbr: 'PA', state_fips: '42', state_full: 'Pennsylvania', is_territory: false }],
    dimCounties: [
      { county_fips_2022: '42003', State_Abbr: 'PA', county_name: 'ALLEGHENY COUNTY' },
      ...peerCounties.map((p) => ({ county_fips_2022: p.fips, State_Abbr: 'PA', county_name: p.name })),
    ],
    mart1: [{ Year: 2024, State_Abbr: 'PA', eavs_regist_tot: 1100000 }],
    mart2: [
      { Year: 2024, State_Abbr: 'PA', county_fips_2022: '42003', eavs_mail_ret: 6000, eavs_mail_rej_tot: 900, eavs_mail_rejection_rate: 0.15, state_admin_mail_rejection_rate: 0.14 },
      // 2008 to 2016 wouldn't do: this county's real counts of rejected mail ballots are marked as wrong in those years.
      ...[2020, 2004].map((Year) => ({ Year, State_Abbr: 'PA', county_fips_2022: '42003', eavs_mail_ret: 5000, eavs_mail_rej_tot: 100, eavs_mail_rejection_rate: 0.02 })),
      ...peerCounties.flatMap((p) => [
        { Year: 2024, State_Abbr: 'PA', county_fips_2022: p.fips, eavs_mail_ret: p.mailRet, eavs_mail_rej_tot: p.mailRej, eavs_mail_rejection_rate: p.mailRej / p.mailRet },
        { Year: 2020, State_Abbr: 'PA', county_fips_2022: p.fips, eavs_mail_ret: p.mailRet, eavs_mail_rej_tot: p.mailRej, eavs_mail_rejection_rate: p.mailRej / p.mailRet },
      ]),
    ],
    mart3: [
      { Year: 2024, State_Abbr: 'PA', county_fips_2022: '42003', eavs_regist_tot: 100000 },
      ...[2020, 2004].map((Year) => ({ Year, State_Abbr: 'PA', county_fips_2022: '42003', eavs_regist_tot: 95000 })),
      ...peerCounties.flatMap((p) => [
        { Year: 2024, State_Abbr: 'PA', county_fips_2022: p.fips, eavs_regist_tot: p.regist },
        { Year: 2020, State_Abbr: 'PA', county_fips_2022: p.fips, eavs_regist_tot: p.regist },
      ]),
    ],
    mart7: [
      { Year: 2020, State_Abbr: 'PA', county_fips_2022: '42003', pdb_pct_rural_pop_cen_2020: 10 },
      ...peerCounties.map((p) => ({ Year: 2020, State_Abbr: 'PA', county_fips_2022: p.fips, pdb_pct_rural_pop_cen_2020: 10 })),
    ],
    mart4: [
      { Year: 2024, State_Abbr: 'PA', county_fips_2022: '42003', eavs_turnout_tot: 70000 },
      ...[2020, 2004].map((Year) => ({ Year, State_Abbr: 'PA', county_fips_2022: '42003', eavs_turnout_tot: 65000 })),
      ...peerCounties.flatMap((p) => [
        { Year: 2024, State_Abbr: 'PA', county_fips_2022: p.fips, eavs_turnout_tot: 70000 },
        { Year: 2020, State_Abbr: 'PA', county_fips_2022: p.fips, eavs_turnout_tot: 65000 },
      ]),
    ],
    timeseries: [
      { Year: 2024, State_Abbr: 'PA', FIPSCode: '4200300001', county_fips: '42003', regist_tot: 85000, mail_ret: 6000, mail_rej_tot: 900 },
      { Year: 2024, State_Abbr: 'PA', FIPSCode: '4200300002', county_fips: '42003', regist_tot: 15000, mail_ret: null, mail_rej_tot: null },
      ...[2020, 2004].map((Year) => ({ Year, State_Abbr: 'PA', FIPSCode: '4200300001', county_fips: '42003', regist_tot: 95000, mail_ret: 5000, mail_rej_tot: 100 })),
      ...peerCounties.flatMap((p) => [
        { Year: 2024, State_Abbr: 'PA', FIPSCode: `${p.fips}00000`, county_fips: p.fips, regist_tot: p.regist, mail_ret: p.mailRet, mail_rej_tot: p.mailRej },
        { Year: 2020, State_Abbr: 'PA', FIPSCode: `${p.fips}00000`, county_fips: p.fips, regist_tot: p.regist, mail_ret: p.mailRet, mail_rej_tot: p.mailRej },
      ]),
    ],
    errataRows: [],
    ericTimeline: [],
  });
  const findings = buildFindings(store);
  const mailFinding = findings.find((f) => f.countyFips === '42003' && f.questionSlug === 'mail');
  assert.ok(mailFinding, 'expected place finding for 42003 mail rejection');
  const pt2024 = mailFinding.series.find((s) => s.year === 2024)!;
  assert.ok(Math.abs((pt2024.partialCoverage ?? 0) - 0.85) < 1e-6);
  assert.match(pt2024.coverageNote ?? '', /about 85% of the voters in/);
  const bandHtml = renderInRouter(
    React.createElement(BandChart, {
      series: mailFinding.series,
      placeLabel: mailFinding.placeName,
      peerLabel: 'Similar counties',
      unit: 'percent',
      showTable: true,
    }),
  );
  assert.match(bandHtml, /Covers only part of the voters/);
  assert.match(bandHtml, /Covers ~85% of voters/);
});

test('P1 #4: mainReason, whyNoWorkerRate, all-mail -99 precedence, early-voting workers, and the denominator of a state ratio', () => {
  // mainReason never collapses all-missing (-99 + blank) into few_offices
  assert.equal(mainReason(new Map([['not_available', 60], ['not_reported', 40]]), false), 'not_available');
  assert.equal(mainReason(new Map([['not_reported', 60], ['not_available', 40]]), false), 'not_reported');
  assert.equal(mainReason(new Map([['not_reported', 60], ['incomplete', 40]]), false), 'few_offices');

  const store = buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'OR', state_fips: '41', state_full: 'Oregon', is_territory: false },
      { State_Abbr: 'WA', state_fips: '53', state_full: 'Washington', is_territory: false },
      { State_Abbr: 'ZZ', state_fips: '99', state_full: 'Testland', is_territory: false },
    ],
    dimCounties: [
      { county_fips_2022: '41051', State_Abbr: 'OR', county_name: 'MULTNOMAH COUNTY' },
      { county_fips_2022: '53033', State_Abbr: 'WA', county_name: 'KING COUNTY' },
      { county_fips_2022: '99001', State_Abbr: 'ZZ', county_name: 'ALPHA COUNTY' },
      { county_fips_2022: '99002', State_Abbr: 'ZZ', county_name: 'BETA COUNTY' },
    ],
    mart2: [
      { Year: 2024, State_Abbr: 'OR', county_fips_2022: '41051', lif_all_mail_voting_flag: true },
      { Year: 2024, State_Abbr: 'WA', county_fips_2022: '53033', lif_all_mail_voting_flag: true },
    ],
    mart4: [
      { Year: 2024, State_Abbr: 'OR', county_fips_2022: '41051', eavs_turnout_tot: 300000 },
      { Year: 2024, State_Abbr: 'WA', county_fips_2022: '53033', eavs_turnout_tot: 500000 },
      { Year: 2024, State_Abbr: 'ZZ', county_fips_2022: '99001', eavs_turnout_tot: 50000, eavs_voters_per_pollworker: 200, eavs_pworker_tot: 100 },
      { Year: 2024, State_Abbr: 'ZZ', county_fips_2022: '99002', eavs_turnout_tot: 50000, eavs_voters_per_pollworker: null },
    ],
    timeseries: [
      // OR: explicit -99 sentinels must NOT be overwritten by all-mail -88 inference
      { Year: 2024, State_Abbr: 'OR', FIPSCode: '4105100000', county_fips: '41051', regist_tot: 500000, turnout_tot: 300000, turnout_ed: -99, pworker_tot: -99 },
      // WA: early voting + poll workers filed with null turnout_ed must NOT become pollWorkersMissing='not_applicable'
      { Year: 2024, State_Abbr: 'WA', FIPSCode: '5303300000', county_fips: '53033', regist_tot: 700000, turnout_tot: 500000, turnout_ed: null, turnout_ev: 20000, pworker_tot: 100 },
      // ZZ: one county reported (200), one county has none_to_count (0 in-person voters) -> coverage must remain 1
      { Year: 2024, State_Abbr: 'ZZ', FIPSCode: '9900100000', county_fips: '99001', regist_tot: 60000, turnout_tot: 50000, turnout_ed: 10000, turnout_ev: 10000, pworker_tot: 100 },
      { Year: 2024, State_Abbr: 'ZZ', FIPSCode: '9900200000', county_fips: '99002', regist_tot: 60000, turnout_tot: 50000, turnout_ed: 0, turnout_ev: 0, pworker_tot: null },
    ],
    errataRows: [],
    ericTimeline: [],
  });

  const orCounty = store.countyYearMap.get('2024:41051')!;
  assert.equal(getMetricFromCounty(orCounty, 'voters_per_polling_place').missing, 'not_available');
  assert.equal(getMetricFromCounty(orCounty, 'voters_per_pollworker').missing, 'not_available');
  // Held-back ballots must NOT turn -99 or -88 pollWorkersMissing into 'inconsistent'
  orCounty.heldBack = { counts: ['ballots'], note: 'held back', erratumIds: [] };
  assert.equal(getMetricFromCounty(orCounty, 'voters_per_pollworker').missing, 'not_available');
  orCounty.pollWorkersMissing = 'not_applicable';
  assert.equal(getMetricFromCounty(orCounty, 'voters_per_pollworker').missing, 'not_applicable');

  const waCounty = store.countyYearMap.get('2024:53033')!;
  assert.notEqual(waCounty.pollWorkersMissing, 'not_applicable');

  // none_to_count and not_applicable counties take nothing away from the state's coverage
  const betaCounty = store.countyYearMap.get('2024:99002')!;
  betaCounty.pollWorkersMissing = 'not_applicable';
  const zzMetric = computeStateMetric(store, 'ZZ', 2024, 'voters_per_pollworker');
  assert.equal(zzMetric.value, 200);
  assert.deepEqual([zzMetric.numerator, zzMetric.denominator], [20_000, 100]);
  assert.equal(zzMetric.coverage, 1);
});
