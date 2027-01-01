/**
 * Wave 4A unit & SSR verification suite: zero-sprawl folding of Wave 2/3 non-PDF Gold,
 * curated Silver, and Tier-1 federated tables across themes, topics, strict place scoping,
 * `TABLE_EXTRA_WARNINGS`, `mart_7` FJC optional columns, laws/mail/voter-roll panels,
 * `DistrictPage` Manski bounds + ShowNumbersToggle + CompanionDatasets, and Express/static parity.
 */
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import {
  buildFederalBenchPanel,
  buildStateLegislationPanel,
  darkGoldLawsPanels,
  MART7_BASE_COLUMNS,
  MART7_FJC_OPTIONAL_COLUMNS,
} from './bench-context.js';
import type { CatalogDatasetMeta, DdkCatalogState } from './catalog.js';
import { buildDataLibrary, buildTableDetail, loadCompanionCoverage } from './data-library.js';
import { buildCoreStoreFromTables } from './data-service.js';
import { validateParquetColumns } from './ddk-client.js';
import { buildDistrictDetail, CD_ZCTA_MANSKI_COLUMNS, congressOrdinal, parseManskiBoundsRow } from './districts.js';
import { darkGoldMailPanels, darkGoldVoterRollPanels } from './topic-panels.js';
import {
  companionAliasesForCounty,
  companionAliasesForDistrict,
  companionAliasesForState,
  DATA_LIBRARY_THEMES,
  TOPIC_COMPANION_TABLES,
  TOPICS,
  topicsOfTable,
} from './topics.js';
import type { DistrictDetailResponse } from './types.js';
import { CompanionDatasets } from '../client/components/DataPanels.js';
import { DistrictPage } from '../client/pages/DistrictPage.js';

function renderAt(element: React.ReactElement, initialEntry = '/', path = '*') {
  return renderToStaticMarkup(
    React.createElement(
      MemoryRouter,
      { initialEntries: [initialEntry] },
      React.createElement(Routes, null, React.createElement(Route, { path, element })),
    ),
  );
}

function makeDataset(
  overrides: Partial<CatalogDatasetMeta> & Pick<CatalogDatasetMeta, 'alias' | 'name'>,
): CatalogDatasetMeta {
  const url = `https://dad.spicygov.ai/data/objects/test/${overrides.alias}.parquet`;
  return {
    layer: 'answers',
    description: `Plain description for ${overrides.alias}.`,
    rows: 100,
    sizeBytes: 24_000,
    columns: ['State_Abbr', 'Year'],
    columnDetails: [],
    rowMeaning: 'One record.',
    warnings: [],
    technicalNotes: '',
    publishers: [{ name: 'Official Publisher' }],
    madeFrom: [],
    geography: 'United States',
    years: '2024',
    citation: 'Test citation.',
    origin: 'rule',
    subjects: [],
    files: [{ name: `${overrides.alias}.parquet`, url, rows: 100, sizeBytes: 24_000 }],
    url,
    ...overrides,
  };
}

function makeCatalog(datasets: CatalogDatasetMeta[]): DdkCatalogState {
  return {
    fetchedAt: Date.now(),
    catalogVersion: 'wave4a-test',
    activeReleaseId: 'wave4a-test-release',
    releaseManifestUrl: 'https://dad.spicygov.ai/release.manifest.json',
    datasets,
    tableMap: new Map(
      datasets.map((d) => [d.alias, { url: d.url ?? '', rows: d.rows, sizeBytes: d.sizeBytes, sha256: null, memberCount: 1 }]),
    ),
  };
}

function makeMinimalStore(datasets: CatalogDatasetMeta[] = []) {
  return buildCoreStoreFromTables({
    catalog: makeCatalog(datasets),
    dimStates: [
      { State_Abbr: 'AK', state_fips: '02', state_full: 'Alaska', is_territory: false },
      { State_Abbr: 'CA', state_fips: '06', state_full: 'California', is_territory: false },
      { State_Abbr: 'DC', state_fips: '11', state_full: 'District of Columbia', is_territory: false },
      { State_Abbr: 'ME', state_fips: '23', state_full: 'Maine', is_territory: false },
      { State_Abbr: 'NV', state_fips: '32', state_full: 'Nevada', is_territory: false },
      { State_Abbr: 'OH', state_fips: '39', state_full: 'Ohio', is_territory: false },
      { State_Abbr: 'UT', state_fips: '49', state_full: 'Utah', is_territory: false },
      { State_Abbr: 'WY', state_fips: '56', state_full: 'Wyoming', is_territory: false },
    ],
    dimCounties: [
      { county_fips_2022: '06007', State_Abbr: 'CA', county_name: 'BUTTE COUNTY' },
      { county_fips_2022: '23005', State_Abbr: 'ME', county_name: 'CUMBERLAND COUNTY' },
      { county_fips_2022: '32031', State_Abbr: 'NV', county_name: 'WASHOE COUNTY' },
      { county_fips_2022: '39049', State_Abbr: 'OH', county_name: 'FRANKLIN COUNTY' },
      { county_fips_2022: '49035', State_Abbr: 'UT', county_name: 'SALT LAKE COUNTY' },
    ],
    errataRows: [],
    ericTimeline: [],
  });
}

const WAVE23_GOLD_ALIASES = [
  'cd-zcta-manski-bounds',
  'state-election-legislation',
  'federal-voting-judges-summary',
  'me-absentee-panel-cohorts',
  'ut-nvra-panel-cohorts',
  'nv-washoe-mail-cure-transit',
] as const;

const WAVE23_SILVER_AND_FEDERATED_ALIASES = [
  'federated-cisa-dotgov-coverage',
  'federated-fec-election-summary',
  'federated-fjc-judges',
  'federated-irs-election-finance',
  'federated-openstates-summary',
  'silver-ces-state-year',
  'silver-fl-evid-hourly-checkins',
  'silver-ga-rla-audit-summary',
  'silver-geojson-precinct-coverage',
  'silver-openelections-county-summary',
  'silver-state-precinct-turnout-excel',
  'silver-tx-2024-vtd-county-summary',
  'eac-notices-of-clarification',
  'eac-engineering-change-orders',
  'eac-eavs-2026-crosswalk',
  'federal-election-authority-anchors',
] as const;

test('All 6 new Gold tables and curated Silver/federated aliases fold into existing themes & topics with zero nav sprawl', () => {
  assert.equal(DATA_LIBRARY_THEMES.length, 6, 'must keep exact 6 curated Data Library themes');
  assert.equal(TOPICS.length, 9, 'must keep exact 9 topics');
  assert.equal(Object.keys(TOPIC_COMPANION_TABLES).length, 9, 'must keep exact 9 topic companion entries');

  const layoutSrc = readFileSync(new URL('../client/components/Layout.tsx', import.meta.url), 'utf8');
  const navBlock = layoutSrc.match(/const NAV_ITEMS = \[([\s\S]*?)\];/)?.[1] ?? '';
  const navLabels = [...navBlock.matchAll(/label:\s*'([^']+)'/g)].map((m) => m[1]);
  assert.deepEqual(navLabels, ['Findings', 'Topics', 'Places', 'Data', 'How we know', 'About']);

  const themedAliases = new Set(DATA_LIBRARY_THEMES.flatMap((t) => t.aliases));
  const topicCompanions = new Set(Object.values(TOPIC_COMPANION_TABLES).flat());
  for (const alias of [...WAVE23_GOLD_ALIASES, ...WAVE23_SILVER_AND_FEDERATED_ALIASES]) {
    assert.ok(themedAliases.has(alias), `${alias} must appear in an existing DATA_LIBRARY_THEMES entry`);
    assert.ok(topicCompanions.has(alias), `${alias} must appear in an existing TOPIC_COMPANION_TABLES entry`);
  }

  // Zero-tag source tables still resolve to their owning topics without falling into orphan places.
  assert.deepEqual(topicsOfTable('state-election-legislation', []), ['laws']);
  assert.deepEqual(topicsOfTable('federal-voting-judges-summary', []), ['laws']);
  assert.deepEqual(topicsOfTable('me-absentee-panel-cohorts', []), ['mail-voting']);
  assert.deepEqual(topicsOfTable('nv-washoe-mail-cure-transit', []), ['mail-voting']);
  assert.deepEqual(topicsOfTable('ut-nvra-panel-cohorts', []), ['voter-rolls']);
  assert.deepEqual(topicsOfTable('federated-cisa-dotgov-coverage', []), ['records']);
  assert.deepEqual(topicsOfTable('silver-fl-evid-hourly-checkins', []), ['polling-places']);
  assert.deepEqual(topicsOfTable('silver-ga-rla-audit-summary', []), ['machines']);
  assert.deepEqual(topicsOfTable('silver-tx-2024-vtd-county-summary', []), ['votes']);
  assert.deepEqual(topicsOfTable('federated-irs-election-finance', []), ['money']);
  assert.deepEqual(topicsOfTable('cd-zcta-manski-bounds', []), ['places']);
});

test('State, county, and district companion scoping fails closed so narrow panels never leak onto unrelated places', async () => {
  // ME absentee panel: strictly ME only
  assert.ok(companionAliasesForState('ME').includes('me-absentee-panel-cohorts'));
  assert.ok(companionAliasesForCounty('ME', '23005').includes('me-absentee-panel-cohorts'));
  for (const other of ['NH', 'VT', 'UT', 'NV', 'OH', 'FL', 'GA', 'TX']) {
    assert.ok(!companionAliasesForState(other).includes('me-absentee-panel-cohorts'), `ME panel leaked to state ${other}`);
    assert.ok(!companionAliasesForCounty(other, '39049').includes('me-absentee-panel-cohorts'), `ME panel leaked to county in ${other}`);
  }

  // UT NVRA panel: strictly UT only
  assert.ok(companionAliasesForState('UT').includes('ut-nvra-panel-cohorts'));
  assert.ok(companionAliasesForCounty('UT', '49035').includes('ut-nvra-panel-cohorts'));
  for (const other of ['ME', 'NV', 'OH', 'CO', 'FL', 'GA', 'TX']) {
    assert.ok(!companionAliasesForState(other).includes('ut-nvra-panel-cohorts'), `UT panel leaked to state ${other}`);
    assert.ok(!companionAliasesForCounty(other, '32031').includes('ut-nvra-panel-cohorts'), `UT panel leaked to county in ${other}`);
  }

  // NV Washoe mail cure/transit: strictly NV state and Washoe County 32031 only (never Clark 32003!)
  assert.ok(companionAliasesForState('NV').includes('nv-washoe-mail-cure-transit'));
  assert.ok(companionAliasesForCounty('NV', '32031').includes('nv-washoe-mail-cure-transit'));
  assert.ok(!companionAliasesForCounty('NV', '32003').includes('nv-washoe-mail-cure-transit'), 'Washoe panel leaked to Clark County 32003');
  assert.ok(!companionAliasesForCounty('NV', '32510').includes('nv-washoe-mail-cure-transit'), 'Washoe panel leaked to Carson City 32510');
  assert.ok(!companionAliasesForState('OH').includes('nv-washoe-mail-cure-transit'));

  // FL, GA, TX Silver panels stay strictly within their states
  assert.ok(companionAliasesForState('FL').includes('silver-fl-evid-hourly-checkins'));
  assert.ok(!companionAliasesForState('GA').includes('silver-fl-evid-hourly-checkins'));
  assert.ok(companionAliasesForState('GA').includes('silver-ga-rla-audit-summary'));
  assert.ok(companionAliasesForCounty('GA', '13121').includes('silver-ga-rla-audit-summary'));
  assert.ok(!companionAliasesForState('FL').includes('silver-ga-rla-audit-summary'));
  assert.ok(companionAliasesForState('TX').includes('silver-tx-2024-vtd-county-summary'));
  assert.ok(companionAliasesForCounty('TX', '48201').includes('silver-tx-2024-vtd-county-summary'));
  assert.ok(!companionAliasesForState('OH').includes('silver-tx-2024-vtd-county-summary'));

  // Territory guards: legislation excludes PR; judges & Manski bounds include PR but exclude AS/GU/MP/VI
  assert.ok(!companionAliasesForState('PR').includes('state-election-legislation'));
  assert.ok(companionAliasesForState('PR').includes('federal-voting-judges-summary'));
  assert.ok(companionAliasesForState('PR').includes('cd-zcta-manski-bounds'));
  for (const terr of ['AS', 'GU', 'MP', 'VI']) {
    assert.ok(!companionAliasesForState(terr).includes('federal-voting-judges-summary'));
    assert.ok(!companionAliasesForState(terr).includes('cd-zcta-manski-bounds'));
    assert.deepEqual(companionAliasesForDistrict(terr, 'at-large'), []);
  }

  // District companion helper
  assert.deepEqual(companionAliasesForDistrict('CA', '1'), ['cd-zcta-manski-bounds', 'mart-8-cd-rollups-cvr-forensics']);
  assert.deepEqual(companionAliasesForDistrict('wy', 'at-large'), ['cd-zcta-manski-bounds', 'mart-8-cd-rollups-cvr-forensics']);
  assert.deepEqual(companionAliasesForDistrict('PR', 'at-large'), ['cd-zcta-manski-bounds']);

  // Coverage-checked companions read lowercase `state_abbr` (FL EViD), state-only (OpenElections), and CISA .gov safely
  const catalog = makeCatalog([
    makeDataset({ alias: 'silver-fl-evid-hourly-checkins', name: 'FL EViD' }),
    makeDataset({ alias: 'silver-state-precinct-turnout-excel', name: 'State Excel' }),
    makeDataset({ alias: 'silver-openelections-county-summary', name: 'OpenElections' }),
    makeDataset({ alias: 'federated-cisa-dotgov-coverage', name: 'CISA .gov' }),
  ]);
  const calls: Array<{ alias: string; columns: string[] }> = [];
  const coverage = await loadCompanionCoverage(catalog, async (alias, columns) => {
    calls.push({ alias, columns });
    if (alias === 'silver-fl-evid-hourly-checkins') {
      assert.deepEqual(columns, ['state_abbr', 'county_fips_2022']);
      return [{ state_abbr: 'FL', county_fips_2022: '12086' }];
    }
    if (alias === 'silver-state-precinct-turnout-excel') {
      return [{ State_Abbr: 'CA', county_fips_2022: '06017' }];
    }
    if (alias === 'silver-openelections-county-summary') {
      assert.deepEqual(columns, ['State_Abbr']);
      return [{ State_Abbr: 'OH' }];
    }
    return [{ State_Abbr: 'NV', county_fips_2022: '32031' }];
  });
  assert.equal(calls.length, 4);
  assert.ok(companionAliasesForCounty('FL', '12086', coverage).includes('silver-fl-evid-hourly-checkins'));
  assert.ok(!companionAliasesForCounty('FL', '12001', coverage).includes('silver-fl-evid-hourly-checkins'));
  assert.ok(companionAliasesForCounty('CA', '06017', coverage).includes('silver-state-precinct-turnout-excel'));
  assert.ok(!companionAliasesForCounty('CA', '06037', coverage).includes('silver-state-precinct-turnout-excel'));
  assert.ok(companionAliasesForState('OH', coverage).includes('silver-openelections-county-summary'));
  assert.ok(!companionAliasesForState('UT', coverage).includes('silver-openelections-county-summary'));
  assert.ok(companionAliasesForCounty('NV', '32031', coverage).includes('federated-cisa-dotgov-coverage'));
  assert.ok(!companionAliasesForCounty('NV', '32003', coverage).includes('federated-cisa-dotgov-coverage'));
});

test('TABLE_EXTRA_WARNINGS attaches plain-English overlap, k>=11, .gov, enacted-vs-proposed, and non-causal caveats', () => {
  const catalog = makeCatalog([
    makeDataset({ alias: 'me-absentee-panel-cohorts', name: 'Maine absentee cohorts' }),
    makeDataset({ alias: 'ut-nvra-panel-cohorts', name: 'Utah removal cohorts' }),
    makeDataset({ alias: 'nv-washoe-mail-cure-transit', name: 'Washoe mail cure & transit' }),
    makeDataset({ alias: 'federated-cisa-dotgov-coverage', name: 'Verified .gov domains' }),
    makeDataset({ alias: 'state-election-legislation', name: 'State election legislation' }),
    makeDataset({ alias: 'federal-voting-judges-summary', name: 'Federal voting judges summary' }),
  ]);

  const lib = buildDataLibrary(catalog);
  const warningsFor = (alias: string) => buildTableDetail(catalog, alias)!.warnings.join(' ');

  assert.match(warningsFor('me-absentee-panel-cohorts'), /Never add.*official county absentee totals/i);
  assert.match(warningsFor('me-absentee-panel-cohorts'), /under 11.*hidden.*never shown as zero/i);
  assert.match(warningsFor('ut-nvra-panel-cohorts'), /Never add.*official monthly voter-removal totals/i);
  assert.match(warningsFor('ut-nvra-panel-cohorts'), /under 11.*hidden.*never shown as zero/i);
  assert.match(warningsFor('nv-washoe-mail-cure-transit'), /Washoe County, Nevada only/i);
  assert.match(warningsFor('nv-washoe-mail-cure-transit'), /under 11.*hidden/i);
  assert.match(warningsFor('federated-cisa-dotgov-coverage'), /verified CISA \.gov domain registration only/i);
  assert.match(warningsFor('federated-cisa-dotgov-coverage'), /never a cybersecurity score/i);
  assert.match(warningsFor('state-election-legislation'), /introduced bill is not enacted law/i);
  assert.match(warningsFor('state-election-legislation'), /two-year session in its first year/i);
  assert.match(warningsFor('state-election-legislation'), /LegiScan \(CC BY 4\.0\).*National Conference of State Legislatures/i);
  assert.match(warningsFor('federal-voting-judges-summary'), /alongside federal voting-rights lawsuits.*context only/i);
  assert.doesNotMatch(warningsFor('federal-voting-judges-summary'), /\bcaused\b/i);

  // Critical warnings stay surfaced on CompanionDatasets cards even when listed after a generic warning.
  const cardsHtml = renderAt(React.createElement(CompanionDatasets, { tables: lib.tables }));
  assert.match(cardsHtml, /Never add these to Maine/);
  assert.match(cardsHtml, /never a cybersecurity score/);
  assert.match(cardsHtml, /introduced bill is not enacted law/);
});

test('Laws panels separate proposed vs enacted bills, frame FJC bench non-causally without double-counting, and handle pre-cutover absence', async () => {
  const store = makeMinimalStore();

  // Pre-cutover absence returns [] cleanly without crashing
  const emptyPanels = await darkGoldLawsPanels(store, async () => []);
  assert.deepEqual(emptyPanels, []);

  const legPanel = await buildStateLegislationPanel(store, async (alias) => {
    assert.equal(alias, 'state-election-legislation');
    return [
      {
        Year: 2024, jurisdiction_code: 'US', State_Abbr: null, is_federal_congress: true,
        legiscan_bill_count: 400, legiscan_enacted_count: 3, ncsl_bill_count: null, ncsl_enacted_count: null, source_coverage: 'legiscan_only',
      },
      {
        Year: 2024, jurisdiction_code: 'CA', State_Abbr: 'CA', is_federal_congress: false,
        legiscan_bill_count: 140, legiscan_enacted_count: 22, ncsl_bill_count: 125, ncsl_enacted_count: 19, source_coverage: 'both',
      },
      {
        Year: 2024, jurisdiction_code: 'OH', State_Abbr: 'OH', is_federal_congress: false,
        legiscan_bill_count: 55, legiscan_enacted_count: 4, ncsl_bill_count: null, ncsl_enacted_count: null, source_coverage: 'legiscan_only',
      },
    ];
  });
  assert.ok(legPanel);
  assert.deepEqual(legPanel.table?.columns, ['State', 'Bills, LegiScan', 'Became law, LegiScan', 'Bills, NCSL', 'Became law, NCSL']);
  assert.equal(legPanel.table?.rows.length, 2, 'Federal Congress US row excluded from state rows');
  assert.equal(legPanel.table?.rows[0]![0]!.text, 'California');
  assert.equal(legPanel.table?.rows[0]![1]!.text, '140');
  assert.equal(legPanel.table?.rows[0]![2]!.text, '22');
  assert.equal(legPanel.table?.rows[0]![3]!.text, '125');
  assert.equal(legPanel.table?.rows[0]![4]!.text, '19');
  // Null NCSL values stay "Not recorded", never coalesced to 0
  assert.equal(legPanel.table?.rows[1]![3]!.text, 'Not recorded');
  assert.equal(legPanel.table?.rows[1]![3]!.missing, true);
  assert.match(legPanel.note ?? '', /not enacted law/i);
  assert.match(legPanel.note ?? '', /two-year session in its first year/i);

  const benchPanel = await buildFederalBenchPanel(store, async (alias) => {
    assert.equal(alias, 'federal-voting-judges-summary');
    return [
      {
        Year: 2024, federal_circuit: '6', State_Abbr: 'OH',
        fjc_voting_cases_filed_count: 12, purcell_fjc_mentioned_count: 2,
        has_fjc_district_bench_row: true, district_active_judge_count: 18, district_senior_judge_count: 11,
        district_active_dem_appointed_share: 0.444, district_active_rep_appointed_share: 0.556,
        district_vacancy_events_in_year: 1,
      },
      // Separate UNKNOWN-circuit case row for OH must add to filings WITHOUT double-counting bench counts
      {
        Year: 2024, federal_circuit: 'UNKNOWN', State_Abbr: 'OH',
        fjc_voting_cases_filed_count: 3, purcell_fjc_mentioned_count: 0,
        has_fjc_district_bench_row: false, district_active_judge_count: null, district_senior_judge_count: null,
        district_active_dem_appointed_share: null, district_active_rep_appointed_share: null,
        district_vacancy_events_in_year: null,
      },
    ];
  });
  assert.ok(benchPanel);
  assert.equal(benchPanel.table?.rows.length, 1);
  assert.equal(benchPanel.table?.rows[0]![0]!.text, 'Ohio');
  assert.equal(benchPanel.table?.rows[0]![1]!.text, '15', 'filings summed across circuit + UNKNOWN rows');
  assert.equal(benchPanel.table?.rows[0]![2]!.text, '18', 'active judge count not double-counted');
  assert.equal(benchPanel.table?.rows[0]![3]!.text, '11');
  assert.deepEqual(benchPanel.table?.columns.slice(4), ['Share appointed by a Democrat', 'Share appointed by a Republican']);
  assert.match(benchPanel.text, /alongside/i);
  assert.doesNotMatch(`${benchPanel.heading} ${benchPanel.text} ${benchPanel.note}`, /\bcaused\b/i);
});

test('Mail and voter-roll cohort panels enforce k>=11 suppression, ISO snapshot ordering, general-election preference, and gold_overlap_guard', async () => {
  const store = makeMinimalStore();

  const mailPanels = await darkGoldMailPanels(store, async (alias) => {
    if (alias === 'me-absentee-panel-cohorts') {
      return [
        // Planted negative control: non-ISO ALL_SUPPRESSED rollover row sorts > '2024-11-05' lexicographically ('A' > '2')
        {
          Year: 2024, State_Abbr: 'ME', county_fips_2022: '23005', snapshot_date: 'ALL_SUPPRESSED',
          cohort_view: 'county_party_status_reason', ballot_status: 'ALL_SUPPRESSED',
          panel_ballot_records: null, k_suppressed: true, gold_overlap_guard: 'do_not_union_with_me_absentee_summary',
        },
        {
          Year: 2024, State_Abbr: 'ME', county_fips_2022: '23005', snapshot_date: '2024-10-15',
          cohort_view: 'county_party_status_reason', ballot_status: 'ACC',
          panel_ballot_records: 100, k_suppressed: false, gold_overlap_guard: 'do_not_union_with_me_absentee_summary',
        },
        {
          Year: 2024, State_Abbr: 'ME', county_fips_2022: '23005', snapshot_date: '2024-11-05',
          cohort_view: 'county_party_status_reason', ballot_status: 'ACC',
          panel_ballot_records: 1500, k_suppressed: false, gold_overlap_guard: 'do_not_union_with_me_absentee_summary',
        },
        {
          Year: 2024, State_Abbr: 'ME', county_fips_2022: '23005', snapshot_date: '2024-11-05',
          cohort_view: 'county_party_status_reason', ballot_status: 'ACH',
          panel_ballot_records: 42, k_suppressed: false, gold_overlap_guard: 'do_not_union_with_me_absentee_summary',
        },
        {
          Year: 2024, State_Abbr: 'ME', county_fips_2022: '23005', snapshot_date: '2024-11-05',
          cohort_view: 'county_party_status_reason', ballot_status: 'RNC',
          panel_ballot_records: 19, k_suppressed: false, gold_overlap_guard: 'do_not_union_with_me_absentee_summary',
        },
        // Planted negative control: k_suppressed = true WITH leaked value 7 must NEVER be summed or shown as 0
        {
          Year: 2024, State_Abbr: 'ME', county_fips_2022: '23005', snapshot_date: '2024-11-05',
          cohort_view: 'county_party_status_reason', ballot_status: 'REJ',
          panel_ballot_records: 7, k_suppressed: true, gold_overlap_guard: 'do_not_union_with_me_absentee_summary',
        },
        // Planted negative control: ALL_SUPPRESSED ballot_status on the latest dated snapshot translates to plain English
        {
          Year: 2024, State_Abbr: 'ME', county_fips_2022: '23005', snapshot_date: '2024-11-05',
          cohort_view: 'county_party_status_reason', ballot_status: 'ALL_SUPPRESSED',
          panel_ballot_records: null, k_suppressed: true, gold_overlap_guard: 'do_not_union_with_me_absentee_summary',
        },
        // Planted negative control: row missing required gold_overlap_guard fails closed
        {
          Year: 2024, State_Abbr: 'ME', county_fips_2022: '23005', snapshot_date: '2024-11-05',
          cohort_view: 'county_party_status_reason', ballot_status: 'BAD_GUARD',
          panel_ballot_records: 9999, k_suppressed: false, gold_overlap_guard: 'unexpected_guard',
        },
      ];
    }
    if (alias === 'nv-washoe-mail-cure-transit') {
      return [
        // Planted negative control: '2024_primary' sorts > '2024_general' lexicographically ('p' > 'g')
        {
          Year: 2024, State_Abbr: 'NV', county_fips_2022: '32031', election_id: '2024_primary',
          metric_kind: 'cure_status', metric_value: 'CURED', ballot_records: 9999, k_suppressed: false,
        },
        {
          Year: 2024, State_Abbr: 'NV', county_fips_2022: '32031', election_id: '2024_general',
          metric_kind: 'cure_status', metric_value: 'CURED', ballot_records: 420, k_suppressed: false,
        },
        // Every group has its own row: added up, the three ways of counting would all give the same total.
        {
          Year: 2024, State_Abbr: 'NV', county_fips_2022: '32031', election_id: '2024_general',
          metric_kind: 'transit_bucket', metric_value: '8_14_days', ballot_records: 3100, k_suppressed: false,
        },
        {
          Year: 2024, State_Abbr: 'NV', county_fips_2022: '32031', election_id: '2024_general',
          metric_kind: 'transit_bucket', metric_value: '4_7_days', ballot_records: 5200, k_suppressed: false,
        },
        {
          Year: 2024, State_Abbr: 'NV', county_fips_2022: '32031', election_id: '2024_general',
          metric_kind: 'uocava_flag', metric_value: 'true', ballot_records: 7, k_suppressed: true,
        },
        // Planted non-Washoe county row must be ignored
        {
          Year: 2024, State_Abbr: 'NV', county_fips_2022: '32003', election_id: '2024_general',
          metric_kind: 'cure_status', metric_value: 'CURED', ballot_records: 50000, k_suppressed: false,
        },
      ];
    }
    return [];
  });

  const mePanel = mailPanels.find((p) => p.id === 'me-absentee-panel-cohorts')!;
  assert.ok(mePanel);
  assert.match(mePanel.eyebrow, /2024-11-05/, 'ISO snapshot date must win over ALL_SUPPRESSED');
  assert.doesNotMatch(JSON.stringify(mePanel), /ALL_SUPPRESSED/, 'raw ALL_SUPPRESSED sentinel must never appear in panel text');
  assert.equal(mePanel.table?.rows.length, 5, 'invalid gold_overlap_guard and non-ISO rollover excluded');
  assert.ok(mePanel.table!.rows.some((r) => r[0]!.text === 'Accepted, challenged (ACH)'), 'ACH stays distinct from plain Accepted');
  assert.ok(mePanel.table!.rows.some((r) => r[0]!.text === 'Returned, not fixed or counted (RNC)'));
  const rejRow = mePanel.table!.rows.find((r) => r[0]!.text === 'Rejected or replaced (REJ)')!;
  assert.equal(rejRow[1]!.text, 'Hidden', 'suppressed cell must never render as 0');
  assert.equal(rejRow[1]!.missing, true);
  assert.equal(rejRow[2]!.text, '1');
  const hiddenGroupRow = mePanel.table!.rows.find((r) => r[0]!.text === 'Small groups, put together')!;
  assert.ok(hiddenGroupRow, 'ALL_SUPPRESSED ballot_status translates to plain English');
  assert.equal(hiddenGroupRow[1]!.text, 'Hidden');
  assert.match(mePanel.note ?? '', /Never add.*official county absentee totals/i);
  assert.doesNotMatch(mePanel.note ?? '', /gold_overlap_guard/, 'no raw machine key leaked in visitor prose');

  const washoePanel = mailPanels.find((p) => p.id === 'nv-washoe-mail-cure-transit')!;
  assert.ok(washoePanel);
  assert.equal(washoePanel.eyebrow, 'Washoe County, Nevada, 2024 general', 'general election wins over primary with plain-English eyebrow');
  assert.doesNotMatch(JSON.stringify(washoePanel), /2024_general|2024_primary/, 'raw snake_case election_id never leaks');
  assert.deepEqual(
    washoePanel.table!.rows.map((row) => row.map((c) => c.text)),
    [
      ['Signature problem', 'Fixed', '420'],
      ['Days from mailing to return', '4 to 7 days', '5,200'],
      ['Days from mailing to return', '8 to 14 days', '3,100'],
      ['Voter in the military or overseas', 'Yes', 'Hidden'],
    ],
    '2024_general wins over 2024_primary, Clark County 32003 is left out, and a hidden 7 never shows',
  );
  assert.equal(washoePanel.table!.rows.at(-1)![2]!.missing, true);

  // One county's ballots never stand as the state's, and an unknown number of rejected ballots never as 0.
  const funnelRow = (abbr: string, fips: string, counted: number, rejected: number | null) => ({
    Year: 2026, election_id: '2026_general', State_Abbr: abbr, county_fips_2022: fips, mail_channel: 'domestic_mail',
    stage_4_returned: 1000, stage_7_counted: counted, stage_8_rejected_total: rejected, funnel_identity_ok: true,
  });
  for (const unknown of [0, null]) {
    const [funnelPanel] = await darkGoldMailPanels(store, async (alias) =>
      alias === 'mail-lifecycle-funnel-7state'
        ? [funnelRow('ME', '23005', 990, 10), funnelRow('ME', '23001', 1000, 0), funnelRow('NV', '32031', 995, unknown)]
        : [],
    );
    assert.match(funnelPanel!.text, /tracked for 1 state and Washoe County, Nevada,/);
    assert.deepEqual(
      funnelPanel!.table!.rows.map((r) => [r[0]!.text, r[0]!.to, r[2]!.text, r[3]!.text, r[4]!.text]),
      [
        ['Maine', '/places/me', '2,000', '10', '0.50%'],
        ['Washoe County, Nevada', '/places/nv/32031', '1,000', 'Not given', 'Cannot calculate'],
      ],
    );
    assert.match(funnelPanel!.note!, /doesn’t say how many were rejected\. 5 of the returned ballots there weren’t counted\./);
  }
  // Suppressed null rejected when counted === returned must stay unknown (never 0 / 0.00%), and county-only omits "0 states".
  const [suppressedOnlyPanel] = await darkGoldMailPanels(store, async (alias) =>
    alias === 'mail-lifecycle-funnel-7state' ? [funnelRow('NV', '32031', 1000, null)] : [],
  );
  assert.match(suppressedOnlyPanel!.text, /tracked for Washoe County, Nevada,/);
  assert.doesNotMatch(suppressedOnlyPanel!.text, /0 states/);
  assert.deepEqual(
    suppressedOnlyPanel!.table!.rows.map((r) => [r[0]!.text, r[3]!.text, r[4]!.text]),
    [['Washoe County, Nevada', 'Not given', 'Cannot calculate']],
  );
  assert.match(suppressedOnlyPanel!.note!, /doesn’t say how many were rejected\./);
  assert.doesNotMatch(suppressedOnlyPanel!.note!, /0 of the returned ballots/);

  // A flagged county or a stale flag on contradictory counts invalidates the state aggregate.
  for (const bad of [
    { ...funnelRow('ME', '23001', 980, 20), funnel_identity_ok: false },
    funnelRow('ME', '23001', 990, 20),
    funnelRow('ME', '23001', 1001, null),
  ]) {
    const [panel] = await darkGoldMailPanels(store, async (alias) =>
      alias === 'mail-lifecycle-funnel-7state' ? [funnelRow('ME', '23005', 950, 20), bad] : [],
    );
    assert.deepEqual(panel!.table!.rows[0]!.slice(2, 5).map((cell) => cell.text), ['Inconsistent', 'Inconsistent', 'Cannot calculate']);
    assert.match(panel!.note!, /Maine/);
    assert.doesNotMatch(panel!.note!, /weren’t counted/);
  }

  // One missing county must not turn the other county into a statewide total.
  for (const [missing, returned, rejected, rate] of [
    ['stage_4_returned', 'Not given', 'Not given', 'Cannot calculate'],
    ['stage_7_counted', '2,000', '40', '2.00%'],
  ] as const) {
    const [panel] = await darkGoldMailPanels(store, async (alias) =>
      alias === 'mail-lifecycle-funnel-7state'
        ? [funnelRow('ME', '23005', 980, 20), { ...funnelRow('ME', '23001', 980, 20), [missing]: null }]
        : [],
    );
    assert.deepEqual(panel!.table!.rows[0]!.slice(2, 5).map((cell) => cell.text), [returned, rejected, rate]);
    if (missing === 'stage_4_returned') assert.equal(panel!.table!.rows[0]![2]!.missing, true);
  }
  const [partial] = await darkGoldMailPanels(store, async (alias) =>
    alias === 'mail-lifecycle-funnel-7state'
      ? [funnelRow('ME', '23005', 980, 20), { ...funnelRow('ME', '23001', 1000, null), stage_7_counted: null }]
      : [],
  );
  assert.doesNotMatch(partial!.note!, /weren’t counted/);
  assert.deepEqual(partial!.table!.rows[0]!.slice(2, 5).map((cell) => cell.text), ['2,000', 'Not given', 'Cannot calculate']);

  // A count that we hide to protect voters is never blamed on the state's file, and only a real gap is.
  // Realistic `pa_dos_mail_summary` rows never report rejected ballots (`stage_8_rejected_total: null` on all PA rows),
  // and `nv_washoe_mail_k11_2026_general` omits rejected counts upstream (`wording.json`), so both render
  // Returned='Hidden' while Rejected and Rejected share stay 'Not given' and both stay in the non-reporting note.
  const gapIn = (abbr: string, granularity: string, dataset: string) => ({
    ...funnelRow(abbr, abbr === 'NV' ? '32031' : '23001', 980, 20), stage_4_returned: null, stage_8_rejected_total: null,
    source_granularity: granularity, source_dataset_id: dataset,
  });
  const [withHidden] = await darkGoldMailPanels(store, async (alias) =>
    alias === 'mail-lifecycle-funnel-7state'
      ? [
          funnelRow('ME', '23005', 980, 20),
          gapIn('NV', 'county_k11_aggregate', 'nv_washoe_mail_k11_2026_general'),
          gapIn('ME', 'ballot_level_panel', 'me_absentee_summary_2026g'),
          {
            ...funnelRow('PA', '42001', 980, null),
            source_granularity: 'county_admin_aggregate',
            source_dataset_id: 'pa_dos_mail_summary_2026_general',
          },
          {
            ...gapIn('PA', 'county_admin_aggregate', 'pa_dos_mail_summary_2026_general'),
            county_fips_2022: '42003',
            stage_7_counted: null,
          },
          funnelRow('CA', '06001', 980, 20),
          { ...gapIn('CA', 'county_admin_aggregate', 'ca_votecal_15377_2026'), county_fips_2022: '06003' },
        ]
      : [],
  );
  const cells = new Map(withHidden!.table!.rows.map((r) => [r[0]!.text, r.slice(2, 5).map((c) => c.text)]));
  assert.deepEqual(cells.get('Maine'), ['Hidden', 'Hidden', 'Cannot calculate']);
  for (const place of ['PA', 'Washoe County, Nevada']) {
    assert.deepEqual(cells.get(place), ['Hidden', 'Not given', 'Cannot calculate'], place);
  }
  assert.deepEqual(cells.get('California'), ['Not given', 'Not given', 'Cannot calculate']);
  assert.match(
    withHidden!.note!,
    /We hide some counts for Maine, PA and Washoe County, Nevada, because they could reveal groups of 1 to 10 ballots\. So we can’t give their totals here\./,
  );
  assert.equal(withHidden!.note!.match(/The file of/g)?.length, 3);
  assert.match(withHidden!.note!, /The file of PA doesn’t say how many were rejected\./);
  assert.match(withHidden!.note!, /The file of Washoe County, Nevada doesn’t say how many were rejected\./);
  assert.doesNotMatch(withHidden!.note!, /weren’t counted/);
  assert.match(withHidden!.note!, /The file of California doesn’t give a complete return count\./);

  // Planted negative control 1: badIdentity > 0 beats Hidden and omits the place from hiddenNote.
  const [badBeatsHidden] = await darkGoldMailPanels(store, async (alias) =>
    alias === 'mail-lifecycle-funnel-7state'
      ? [
          gapIn('ME', 'ballot_level_panel', 'me_absentee_summary_2026g'),
          { ...funnelRow('ME', '23005', 980, 20), funnel_identity_ok: false },
        ]
      : [],
  );
  assert.deepEqual(
    badBeatsHidden!.table!.rows[0]!.slice(2, 5).map((c) => c.text),
    ['Inconsistent', 'Inconsistent', 'Cannot calculate'],
  );
  assert.doesNotMatch(badBeatsHidden!.note!, /We hide some counts/);
  assert.match(badBeatsHidden!.note!, /Some counts for Maine conflict\./);

  // Planted negative control 2: mixed self-hidden + upstream-missingReturned in one state discloses BOTH
  // privacy hiding and the upstream return gap without exposing a partial sum.
  const [mixedHiddenAndMissing] = await darkGoldMailPanels(store, async (alias) =>
    alias === 'mail-lifecycle-funnel-7state'
      ? [
          funnelRow('CA', '06001', 980, 20),
          { ...gapIn('CA', 'ballot_level_panel', 'ca_panel_2026'), county_fips_2022: '06003' },
          {
            ...funnelRow('CA', '06005', 980, 20),
            stage_4_returned: null,
            source_granularity: 'county_admin_aggregate',
            source_dataset_id: 'ca_votecal_15377_2026',
          },
        ]
      : [],
  );
  assert.deepEqual(
    mixedHiddenAndMissing!.table!.rows[0]!.slice(2, 5).map((c) => c.text),
    ['Hidden', 'Hidden', 'Cannot calculate'],
  );
  assert.match(
    mixedHiddenAndMissing!.note!,
    /We hide some counts for California, because they could reveal groups of 1 to 10 ballots\. So we can’t give its total here\./,
  );
  assert.match(mixedHiddenAndMissing!.note!, /The file of California doesn’t give a complete return count\./);

  // Planted negative control 3: panel/k11 rows with non-null stage_4_returned (including genuine 0)
  // and null stage_8_rejected_total keep Rejected as 'Not given' (never 'Hidden').
  const [panelNonNullReturnedNullRej] = await darkGoldMailPanels(store, async (alias) =>
    alias === 'mail-lifecycle-funnel-7state'
      ? [
          {
            ...funnelRow('ME', '23005', 980, null),
            source_granularity: 'ballot_level_panel',
            source_dataset_id: 'me_absentee_summary_2026g',
          },
          {
            ...funnelRow('ME', '23001', 0, 0),
            stage_4_returned: 0,
            source_granularity: 'ballot_level_panel',
            source_dataset_id: 'me_absentee_summary_2026g',
          },
          {
            ...funnelRow('NV', '32031', 980, null),
            source_granularity: 'county_k11_aggregate',
            source_dataset_id: 'nv_washoe_mail_k11_2026_general',
          },
        ]
      : [],
  );
  const nonHiddenCells = new Map(
    panelNonNullReturnedNullRej!.table!.rows.map((r) => [r[0]!.text, r.slice(2, 5).map((c) => c.text)]),
  );
  assert.deepEqual(nonHiddenCells.get('Maine'), ['1,000', 'Not given', 'Cannot calculate']);
  assert.deepEqual(nonHiddenCells.get('Washoe County, Nevada'), ['1,000', 'Not given', 'Cannot calculate']);
  assert.doesNotMatch(panelNonNullReturnedNullRej!.note!, /We hide some counts/);
  assert.match(
    panelNonNullReturnedNullRej!.note!,
    /The file of Maine doesn’t say how many were rejected\. 20 of the returned ballots there weren’t counted\./,
  );
  assert.match(
    panelNonNullReturnedNullRej!.note!,
    /The file of Washoe County, Nevada doesn’t say how many were rejected\. 20 of the returned ballots there weren’t counted\./,
  );

  // Planted negative control 4: singular hidden place uses "its total" rather than "their totals",
  // and hiddenReturned with explicit 0 rejected (no missing/hidden rejected) still renders Hidden rather than Not given.
  const [singleHidden] = await darkGoldMailPanels(store, async (alias) =>
    alias === 'mail-lifecycle-funnel-7state'
      ? [
          funnelRow('CA', '06001', 980, 20),
          funnelRow('ME', '23005', 980, 20),
          gapIn('ME', 'ballot_level_panel', 'me_absentee_summary_2026g'),
        ]
      : [],
  );
  assert.match(
    singleHidden!.note!,
    /We hide some counts for Maine, because they could reveal groups of 1 to 10 ballots\. So we can’t give its total here\./,
  );
  assert.doesNotMatch(singleHidden!.note!, /their totals/);

  const [hiddenReturnedZeroRej] = await darkGoldMailPanels(store, async (alias) =>
    alias === 'mail-lifecycle-funnel-7state'
      ? [
          {
            ...funnelRow('ME', '23001', 0, 0),
            stage_4_returned: null,
            stage_7_counted: null,
            stage_8_rejected_total: 0,
            source_granularity: 'ballot_level_panel',
            source_dataset_id: 'me_absentee_summary_2026g',
          },
        ]
      : [],
  );
  assert.deepEqual(
    hiddenReturnedZeroRej!.table!.rows[0]!.slice(2, 5).map((c) => c.text),
    ['Hidden', 'Hidden', 'Cannot calculate'],
  );
  assert.doesNotMatch(hiddenReturnedZeroRej!.note!, /The file of/);

  // Primary-only fallback prints plain English "primary" in eyebrow
  const washoePrimaryOnly = await darkGoldMailPanels(store, async (alias) =>
    alias === 'nv-washoe-mail-cure-transit'
      ? [
          {
            Year: 2024, State_Abbr: 'NV', county_fips_2022: '32031', election_id: '2024_primary',
            metric_kind: 'cure_status', metric_value: 'CURED', ballot_records: 88, k_suppressed: false,
          },
        ]
      : [],
  );
  assert.equal(washoePrimaryOnly[0]?.eyebrow, 'Washoe County, Nevada, 2024 primary');

  const utPanels = await darkGoldVoterRollPanels(store, async (alias) => {
    assert.equal(alias, 'ut-nvra-panel-cohorts');
    return [
      // Planted negative control: non-ISO ALL_SUPPRESSED snapshot_date sorts > '2024-10-01'
      {
        Year: 2024, State_Abbr: 'UT', county_fips_2022: '49035', snapshot_date: 'ALL_SUPPRESSED',
        removal_reason: 'ALL_SUPPRESSED', panel_removal_records: null, k_suppressed: true,
        gold_overlap_guard: 'do_not_union_with_ut_nvra_monthly',
      },
      {
        Year: 2024, State_Abbr: 'UT', county_fips_2022: '49035', snapshot_date: '2024-10-01',
        removal_reason: 'MOVED', panel_removal_records: 850, k_suppressed: false,
        gold_overlap_guard: 'do_not_union_with_ut_nvra_monthly',
      },
      {
        Year: 2024, State_Abbr: 'UT', county_fips_2022: '49035', snapshot_date: '2024-10-01',
        removal_reason: 'OTHER_SMALL', panel_removal_records: 4, k_suppressed: true,
        gold_overlap_guard: 'do_not_union_with_ut_nvra_monthly',
      },
      {
        Year: 2024, State_Abbr: 'UT', county_fips_2022: '49035', snapshot_date: '2024-10-01',
        removal_reason: 'ALL_SUPPRESSED', panel_removal_records: null, k_suppressed: true,
        gold_overlap_guard: 'do_not_union_with_ut_nvra_monthly',
      },
    ];
  });
  assert.equal(utPanels.length, 1);
  assert.match(utPanels[0]!.eyebrow, /2024-10-01/, 'ISO snapshot date wins over ALL_SUPPRESSED');
  assert.doesNotMatch(JSON.stringify(utPanels[0]), /ALL_SUPPRESSED/, 'raw ALL_SUPPRESSED sentinel must never appear in UT panel text');
  const smallRow = utPanels[0]!.table!.rows.find((r) => r[0]!.text === 'OTHER_SMALL')!;
  assert.equal(smallRow[1]!.text, 'Hidden');
  assert.equal(smallRow[1]!.missing, true);
  assert.ok(utPanels[0]!.table!.rows.some((r) => r[0]!.text === 'Small groups, put together'));
  assert.match(utPanels[0]!.note ?? '', /Never add.*official monthly voter-removal totals/i);
});

test('mart_7 FJC optional columns stay 100% backwards-compatible on pre-cutover and post-cutover schemas', () => {
  // Pre-cutover schema without FJC columns passes validateParquetColumns via optionalColumns
  const selectedPre = validateParquetColumns(
    'mart-7-equity-disability-tribal-litigation',
    [...MART7_BASE_COLUMNS],
    [...MART7_BASE_COLUMNS, ...MART7_FJC_OPTIONAL_COLUMNS],
    { optionalColumns: [...MART7_FJC_OPTIONAL_COLUMNS] },
  );
  assert.deepEqual(selectedPre, [...MART7_BASE_COLUMNS]);

  // Post-cutover schema with FJC columns selects both base and optional columns cleanly
  const selectedPost = validateParquetColumns(
    'mart-7-equity-disability-tribal-litigation',
    [...MART7_BASE_COLUMNS, ...MART7_FJC_OPTIONAL_COLUMNS],
    [...MART7_BASE_COLUMNS, ...MART7_FJC_OPTIONAL_COLUMNS],
    { optionalColumns: [...MART7_FJC_OPTIONAL_COLUMNS] },
  );
  assert.deepEqual(selectedPost, [...MART7_BASE_COLUMNS, ...MART7_FJC_OPTIONAL_COLUMNS]);

  // Planted negative control: missing required base column still fails closed
  assert.throws(
    () =>
      validateParquetColumns(
        'mart-7-equity-disability-tribal-litigation',
        MART7_BASE_COLUMNS.filter((c) => c !== 'svi_rpl_themes'),
        [...MART7_BASE_COLUMNS, ...MART7_FJC_OPTIONAL_COLUMNS],
        { optionalColumns: [...MART7_FJC_OPTIONAL_COLUMNS] },
      ),
    /missing required column\(s\): svi_rpl_themes/,
  );
});

test('District detail & DistrictPage render Manski bounds, ShowNumbersToggle, CompanionDatasets, and graceful pre-cutover fallback', async () => {
  assert.equal(congressOrdinal(118), '118th Congress');
  assert.equal(congressOrdinal(119), '119th Congress');
  assert.equal(congressOrdinal(121), '121st Congress');
  assert.equal(parseManskiBoundsRow({ congress: 118, exact_unsplit_vap_share: 0.5, manski_lb_p50: 0.3, manski_ub_p50: 0.7 }, 119), null);

  const postCatalogDatasets = [
    makeDataset({ alias: 'dim-cd-119', name: '119th Congress districts' }),
    makeDataset({ alias: 'mart-8-cd-rollups-cvr-forensics', name: 'Congressional district rollups' }),
    makeDataset({ alias: 'cd-zcta-manski-bounds', name: 'ZIP-to-district Manski bounds' }),
  ];
  const postStore = makeMinimalStore(postCatalogDatasets);

  const detail = await buildDistrictDetail(postStore, 'CA', '1', 2024, {
    loadParquet: async (table: string) => {
      if (table === 'dim-cd-119') {
        return [
          { State_Abbr: 'CA', cd_geoid_119: '0601', cd_code: '01' },
          { State_Abbr: 'CA', cd_geoid_119: '0602', cd_code: '02' },
          { State_Abbr: 'CA', cd_geoid_119: '0603', cd_code: '03' },
        ];
      }
      return [
        {
          Year: 2024, congress: 119, cd_geoid: '0601', metric_name: 'mail_rejection_rate',
          n_counties_total: 2, n_split_counties: 1, requires_manski_bounds: false,
          cd_metric_lower: 0.015, cd_metric_weighted_est: 0.024, cd_metric_upper: 0.035,
          cd_metric_point_safe: null, is_retrojected_boundary: false,
        },
        {
          Year: 2024, congress: 119, cd_geoid: '0602', metric_name: 'mail_rejection_rate',
          n_counties_total: 2, n_split_counties: 0, requires_manski_bounds: false,
          cd_metric_lower: 0.01, cd_metric_weighted_est: 0.01, cd_metric_upper: 0.01,
          cd_metric_point_safe: 0.01, is_retrojected_boundary: false,
        },
        {
          Year: 2024, congress: 119, cd_geoid: '0603', metric_name: 'mail_rejection_rate',
          n_counties_total: 2, n_split_counties: 0, requires_manski_bounds: false,
          cd_metric_lower: 0.05, cd_metric_weighted_est: 0.05, cd_metric_upper: 0.05,
          cd_metric_point_safe: 0.05, is_retrojected_boundary: false,
        },
      ];
    },
    loadOptionalParquet: async (table: string, cols?: string[]) => {
      assert.equal(table, 'cd-zcta-manski-bounds');
      assert.deepEqual(cols, [...CD_ZCTA_MANSKI_COLUMNS]);
      return [
        {
          congress: 119, cd_geoid: '0601', State_Abbr: 'CA',
          n_zctas_total: 52, n_unsplit_zctas: 38, n_split_zctas: 14,
          cd_total_vap: 590000, exact_unsplit_vap_share: 0.725, split_vap_share: 0.255, unassigned_vap_share: 0.02,
          manski_lb_p50: 0.362, manski_ub_p50: 0.638, manski_width_p50: 0.276, manski_max_sharp_width: 0.275,
          requires_manski_bounds: true, hud_contradicted_zcta_count: 3, hud_tract_disagree_zcta_count: 2,
        },
      ];
    },
    loadDistrictParts: () => [{ county: '06007', district: '0601', adults: '165000' }],
  });

  assert.ok(detail);
  assert.equal(detail.manskiBounds?.congressLabel, '119th Congress');
  assert.equal(detail.manskiBounds?.hudContradictedZctaCount, 3);
  assert.deepEqual(
    detail.companionTables?.map((t) => t.alias),
    ['cd-zcta-manski-bounds', 'mart-8-cd-rollups-cvr-forensics'],
  );

  // Default view: Show the numbers closed, Manski card + HUD caveat + CompanionDatasets visible
  type DistrictPageProps = { initialData?: DistrictDetailResponse | null; initialShowNumbers?: boolean };
  const defaultHtml = renderAt(
    React.createElement<DistrictPageProps>(DistrictPage, { initialData: detail }),
    '/places/ca/districts/1',
    '/places/:state/districts/:code',
  );
  assert.match(defaultHtml, /Show the numbers/);
  assert.match(defaultHtml, /119th Congress/);
  assert.match(defaultHtml, /ZIP code areas and adults from the 2020 Census/);
  assert.match(defaultHtml, /72\.5%/);
  assert.match(defaultHtml, /36\.2% to 63\.8%/);
  assert.match(defaultHtml, /72\.5% of its adults live in ZIP codes that lie wholly inside it\. But 14 ZIP codes cross its border, and 2\.00% of its adults live outside any ZIP code area/);
  assert.match(defaultHtml, /For 3 ZIP codes here, the housing department’s list and the 2020 Census don’t agree/);
  assert.match(defaultHtml, /href="\/data\/cd-zcta-manski-bounds"/);
  assert.match(defaultHtml, /href="\/data\/mart-8-cd-rollups-cvr-forensics"/);
  assert.doesNotMatch(defaultHtml, /data-testid="district-manski-numbers"/);
  assert.doesNotMatch(defaultHtml, /\bNaN\b|\bundefined\b/);

  // Show the numbers adds the counts behind the card and the name of the table
  const expandedHtml = renderAt(
    React.createElement<DistrictPageProps>(DistrictPage, { initialData: detail, initialShowNumbers: true }),
    '/places/ca/districts/1',
    '/places/:state/districts/:code',
  );
  assert.match(expandedHtml, /Hide the numbers/);
  assert.match(expandedHtml, /data-testid="district-manski-numbers"/);
  assert.match(expandedHtml, /590,000/);
  const words = expandedHtml.replace(/<[^>]*>/g, ' ');
  assert.doesNotMatch(words.replace(/cd-zcta-manski-bounds/g, '').replace('ZIP-to-district Manski bounds', ''), /Manski|ZCTA|\bVAP\b|identification bounds|point estimate/i, 'plain words only');
  assert.match(expandedHtml, /Source: mart-8-cd-rollups-cvr-forensics/);

  // Pre-cutover graceful fallback: cd-zcta-manski-bounds absent in catalog and loader returns []
  const preStore = makeMinimalStore([
    makeDataset({ alias: 'dim-cd-119', name: '119th Congress districts' }),
    makeDataset({ alias: 'mart-8-cd-rollups-cvr-forensics', name: 'Congressional district rollups' }),
  ]);
  const preDetail = await buildDistrictDetail(preStore, 'CA', '1', 2024, {
    loadParquet: async (table: string) =>
      table === 'dim-cd-119'
        ? [{ State_Abbr: 'CA', cd_geoid_119: '0601', cd_code: '01' }]
        : [],
    loadOptionalParquet: async () => [],
    loadDistrictParts: () => [],
  });
  assert.ok(preDetail);
  assert.equal(preDetail.manskiBounds, null);
  assert.deepEqual(preDetail.companionTables?.map((t) => t.alias), ['mart-8-cd-rollups-cvr-forensics']);

  const preHtml = renderAt(
    React.createElement<DistrictPageProps>(DistrictPage, { initialData: preDetail }),
    '/places/ca/districts/1',
    '/places/:state/districts/:code',
  );
  assert.doesNotMatch(preHtml, /district-manski-heading/);
  assert.match(preHtml, /Show the numbers/);
  assert.match(preHtml, /href="\/data\/mart-8-cd-rollups-cvr-forensics"/);

  // Unsplit at-large districts: AK (0200, unassigned blocks outside ZCTAs) & DC (1198, wholly inside ZCTAs)
  const atLargeLoader = {
    loadParquet: async (table: string) =>
      table === 'dim-cd-119'
        ? [
            { State_Abbr: 'AK', cd_geoid_119: '0200', cd_code: '00' },
            { State_Abbr: 'DC', cd_geoid_119: '1198', cd_code: '98' },
          ]
        : [],
    loadOptionalParquet: async () => [
      {
        congress: 119, cd_geoid: '0200', State_Abbr: 'AK',
        n_zctas_total: 238, n_unsplit_zctas: 238, n_split_zctas: 0,
        cd_total_vap: 552000, exact_unsplit_vap_share: 0.92, split_vap_share: 0, unassigned_vap_share: 0.08,
        manski_lb_p50: 0.46, manski_ub_p50: 0.54, manski_width_p50: 0.08, manski_max_sharp_width: 0.08,
        requires_manski_bounds: true, hud_contradicted_zcta_count: 0, hud_tract_disagree_zcta_count: 0,
      },
      {
        congress: 119, cd_geoid: '1198', State_Abbr: 'DC',
        n_zctas_total: 53, n_unsplit_zctas: 53, n_split_zctas: 0,
        cd_total_vap: 560000, exact_unsplit_vap_share: 1, split_vap_share: 0, unassigned_vap_share: 0,
        manski_lb_p50: 0.5, manski_ub_p50: 0.5, manski_width_p50: 0, manski_max_sharp_width: 0,
        requires_manski_bounds: false, hud_contradicted_zcta_count: 0, hud_tract_disagree_zcta_count: 0,
      },
    ],
    loadDistrictParts: () => [],
  };

  const akDetail = await buildDistrictDetail(postStore, 'AK', 'at-large', 2024, atLargeLoader);
  assert.ok(akDetail);
  assert.equal(akDetail.geoid, '0200');
  assert.equal(akDetail.manskiBounds?.splitZctas, 0);
  assert.equal(akDetail.manskiBounds?.unassignedVapShare, 0.08);
  const akHtml = renderAt(
    React.createElement<DistrictPageProps>(DistrictPage, { initialData: akDetail }),
    '/places/ak/districts/at-large',
    '/places/:state/districts/:code',
  );
  assert.match(akHtml, /No ZIP code crosses its border\. But 8\.00% of its adults live outside any ZIP code area on the Census map/);
  assert.doesNotMatch(akHtml, /ZIP codes? cross(es)? its border, and/);

  const dcDetail = await buildDistrictDetail(postStore, 'DC', 'at-large', 2024, atLargeLoader);
  assert.ok(dcDetail);
  assert.equal(dcDetail.geoid, '1198');
  assert.equal(dcDetail.manskiBounds?.exactUnsplitVapShare, 1);
  assert.deepEqual(
    dcDetail.companionTables?.map((t) => t.alias),
    ['cd-zcta-manski-bounds', 'mart-8-cd-rollups-cvr-forensics'],
  );
  const dcHtml = renderAt(
    React.createElement<DistrictPageProps>(DistrictPage, { initialData: dcDetail }),
    '/places/dc/districts/at-large',
    '/places/:state/districts/:code',
  );
  assert.match(dcHtml, /No ZIP code crosses its border\. So numbers by ZIP code add up exactly\./);
  assert.doesNotMatch(dcHtml, /outside any ZIP code area|A number by ZIP code can’t say/);
});

test('Express sources.ts and static sources.ts export identical symbols including loadOptionalParquetTable', () => {
  const extractExports = (relPath: string) => {
    const src = readFileSync(new URL(relPath, import.meta.url), 'utf8');
    const names = new Set<string>();
    for (const m of src.matchAll(/export\s+(?:async\s+)?(?:const|function)\s+(\w+)/g)) names.add(m[1]!);
    for (const m of src.matchAll(/export\s*\{([^}]+)\}/g)) {
      for (const item of m[1]!.split(',')) {
        const clean = item.trim().split(/\s+as\s+/).pop()?.trim();
        if (clean) names.add(clean);
      }
    }
    return [...names].sort();
  };
  const serverExports = extractExports('./sources.ts');
  const staticExports = extractExports('../static/sources.ts');
  assert.deepEqual(serverExports, staticExports);
  assert.ok(serverExports.includes('loadOptionalParquetTable'));
});
