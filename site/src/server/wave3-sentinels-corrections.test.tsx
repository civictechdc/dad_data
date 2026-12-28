import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { parseCsv } from '../csv-parse.js';
import { markInconsistent } from '../inconsistent.js';
import { EAVS_SENTINEL_LABELS } from './analytics.js';
import type { CatalogDatasetMeta, DdkCatalogState } from './catalog.js';
import { buildTableDetail } from './data-library.js';
import {
  buildCoreStoreFromTables,
  getCountyDetail,
  getMethodPayload,
  getStateDetail,
  getTownDetail,
  readOffices,
  withCoreStoreForTest,
} from './data-service.js';
import { countMissingReason, MISSING_LABEL, showCount, shownTotals } from './missing.js';
import type { Office } from './offices.js';
import {
  allTableCorrectionSummaries,
  BUILD_TABLE_TO_CATALOG_ALIAS,
  tableCorrectionsForAlias,
} from './table-corrections-meta.js';
import { DataTablePage } from '../client/pages/DataTablePage.js';
import { MethodPage } from '../client/pages/MethodPage.js';
import { StatePage } from '../client/pages/StatePage.js';
import type { MethodPayload } from '../client/api.js';

function renderAt(element: React.ReactElement, initialEntry = '/', routePath = '*') {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[initialEntry]}>
      <Routes>
        <Route path={routePath} element={element} />
      </Routes>
    </MemoryRouter>,
  );
}

function makeOffice(overrides: Partial<Office> = {}): Office {
  return {
    year: 2024,
    stateAbbr: 'ND',
    code: '3801700000',
    surveyRow: '2024|ND|3801700000|Cass County',
    name: 'Cass County',
    countyFips: '38017',
    statewide: false,
    held: new Set(),
    heldInState: new Set(),
    official: new Set(),
    replaced: {},
    rejected: new Set(),
    zeros: new Set(),
    notApplicable: new Set(),
    notAvailable: new Set(),
    size: 50000,
    registered: null,
    active: null,
    removed: null,
    removedNotVoting: null,
    ballots: 90000,
    electionDay: null,
    earlyVoting: null,
    mailSent: null,
    mailReturned: null,
    mailRejected: null,
    abroadSent: null,
    abroadReturned: null,
    abroadRejected: null,
    provisionalCast: null,
    provisionalRejected: null,
    dropBoxes: null,
    pollingPlaces: null,
    pollWorkers: null,
    ...overrides,
  };
}

function makeDataset(alias: string, name: string): CatalogDatasetMeta {
  const url = `https://dad.spicygov.ai/data/objects/test/${alias}.parquet`;
  return {
    alias,
    name,
    layer: 'source',
    subjects: ['data-transparency'],
    description: `Description for ${alias}.`,
    rows: 100,
    sizeBytes: 10_000,
    columns: ['State_Abbr', 'Year'],
    columnDetails: [
      { name: 'State_Abbr', type: 'Utf8', description: 'Two-letter state code.' },
      { name: 'Year', type: 'Int64', description: 'Election year.' },
    ],
    rowMeaning: 'One record.',
    warnings: [],
    technicalNotes: '',
    publishers: [{ name: 'Official Publisher' }],
    madeFrom: [],
    geography: 'United States',
    years: '2016 to 2024',
    citation: 'Test citation.',
    origin: 'publisher',
    files: [{ name: `${alias}.parquet`, url, rows: 100, sizeBytes: 10_000 }],
    url,
  };
}

function makeCatalog(datasets: CatalogDatasetMeta[]): DdkCatalogState {
  return {
    fetchedAt: Date.now(),
    catalogVersion: 'test-wave3',
    activeReleaseId: 'test-wave3-release',
    releaseManifestUrl: 'https://dad.spicygov.ai/release.manifest.json',
    datasets,
    tableMap: new Map(
      datasets.map((d) => [d.alias, { url: d.url ?? '', rows: d.rows, sizeBytes: d.sizeBytes, sha256: null, memberCount: 1 }]),
    ),
  };
}

test('showCount and countMissingReason preserve sentinel labels and prioritize inconsistent filed values', () => {
  assert.equal(MISSING_LABEL.not_applicable, EAVS_SENTINEL_LABELS.not_applicable);
  assert.equal(MISSING_LABEL.not_available, EAVS_SENTINEL_LABELS.not_available);

  assert.equal(showCount(12345), '12,345');
  assert.equal(showCount(0), '0');
  assert.equal(showCount(null), 'No number');
  assert.equal(showCount(null, undefined, 'not_applicable'), 'Does not apply');
  assert.equal(showCount(null, undefined, 'not_available'), 'Not available');
  assert.equal(showCount(null, 99999, 'not_applicable'), markInconsistent(99999));
  assert.equal(showCount(null, 99999, 'not_available'), markInconsistent(99999));

  const naOffice = makeOffice({ notApplicable: new Set(['registered']) });
  const navOffice = makeOffice({ notAvailable: new Set(['registered']) });
  const reportedOffice = makeOffice({ registered: 500 });
  const zeroOffice = makeOffice({ registered: 0, notApplicable: new Set(['registered']) });
  const blankOffice = makeOffice();

  assert.equal(countMissingReason([], 'registered'), undefined);
  assert.equal(countMissingReason([naOffice, naOffice], 'registered'), 'not_applicable');
  assert.equal(countMissingReason([navOffice, navOffice], 'registered'), 'not_available');
  assert.equal(countMissingReason([naOffice, navOffice], 'registered'), undefined);
  assert.equal(countMissingReason([naOffice, reportedOffice], 'registered'), undefined);
  assert.equal(countMissingReason([naOffice, zeroOffice], 'registered'), undefined);
  assert.equal(countMissingReason([naOffice, blankOffice], 'registered'), undefined);

  assert.deepEqual(shownTotals(null, null, { filed: { registered: 1234 } }, [naOffice]), {
    registered: markInconsistent(1234),
    ballots: 'No number',
  });
});

test('readOffices marks ND registration not_applicable even when pre-2016 law row has null tpm_same_day_registration', () => {
  const lawMap = new Map<string, Record<string, any>>([
    ['2024:ND', { tpm_same_day_registration: 'no_registration' }],
    ['2012:ND', { tpm_same_day_registration: null }],
  ]);
  const [nd2024, nd2012, nd2008] = readOffices(
    [
      { Year: 2024, State_Abbr: 'ND', FIPSCode: '3801700000', Jurisdiction_Name: 'Cass County', county_fips: '38017', turnout_tot: 90000 },
      { Year: 2012, State_Abbr: 'ND', FIPSCode: '3801700000', Jurisdiction_Name: 'Cass County', county_fips: '38017', turnout_tot: 70000 },
      { Year: 2008, State_Abbr: 'ND', FIPSCode: '3801700000', Jurisdiction_Name: 'Cass County', county_fips: '38017', turnout_tot: 65000 },
    ],
    new Map(),
    [],
    lawMap,
  );
  for (const office of [nd2024!, nd2012!, nd2008!]) {
    assert.equal(office.notApplicable?.has('registered'), true);
    assert.equal(office.notApplicable?.has('active'), true);
    assert.equal(office.notApplicable?.has('removed'), true);
    assert.equal(office.notApplicable?.has('removedNotVoting'), true);
  }
});

test('Sentinels propagate end-to-end across state, county, town, history, and StatePage SSR', async () => {
  const store = buildCoreStoreFromTables({
    catalog: makeCatalog([
      makeDataset('medsl-countypres-clean', 'Presidential election results by county'),
      makeDataset('law-in-force-elections', 'State voting laws in force'),
    ]),
    dimStates: [
      { State_Abbr: 'ND', state_fips: '38', state_full: 'North Dakota', is_territory: false },
      { State_Abbr: 'WY', state_fips: '56', state_full: 'Wyoming', is_territory: false },
      { State_Abbr: 'OH', state_fips: '39', state_full: 'Ohio', is_territory: false },
      { State_Abbr: 'AK', state_fips: '02', state_full: 'Alaska', is_territory: false },
      { State_Abbr: 'WI', state_fips: '55', state_full: 'Wisconsin', is_territory: false },
    ],
    dimCounties: [
      { county_fips_2022: '38017', State_Abbr: 'ND', county_name: 'CASS COUNTY' },
      { county_fips_2022: '56001', State_Abbr: 'WY', county_name: 'ALBANY COUNTY' },
      { county_fips_2022: '39049', State_Abbr: 'OH', county_name: 'FRANKLIN COUNTY' },
      { county_fips_2022: '02020', State_Abbr: 'AK', county_name: 'ANCHORAGE MUNICIPALITY' },
      { county_fips_2022: '55079', State_Abbr: 'WI', county_name: 'MILWAUKEE COUNTY' },
    ],
    lawPanel: [
      { Year: 2024, State_Abbr: 'ND', tpm_same_day_registration: 'no_registration' },
      { Year: 2012, State_Abbr: 'ND', tpm_same_day_registration: null },
    ],
    timeseries: [
      { Year: 2024, State_Abbr: 'ND', FIPSCode: '3801700000', Jurisdiction_Name: 'Cass County', county_fips: '38017', turnout_tot: 90000 },
      { Year: 2012, State_Abbr: 'ND', FIPSCode: '3801700000', Jurisdiction_Name: 'Cass County', county_fips: '38017', turnout_tot: 70000 },
      { Year: 2024, State_Abbr: 'WY', FIPSCode: '5600100000', Jurisdiction_Name: 'Albany County', county_fips: '56001', regist_tot: -99, turnout_tot: -99 },
      { Year: 2024, State_Abbr: 'OH', FIPSCode: '3904900000', Jurisdiction_Name: 'Franklin County', county_fips: '39049', turnout_tot: 600000 },
      { Year: 2024, State_Abbr: 'AK', FIPSCode: '0200000000', Jurisdiction_Name: 'Alaska Statewide', county_fips: null, turnout_tot: 340000 },
      { Year: 2024, State_Abbr: 'WI', FIPSCode: '5553000000', Jurisdiction_Name: 'Milwaukee City', county_fips: '55079', regist_tot: -99, turnout_tot: -99, mail_ret: -99 },
    ],
    mart1: [
      { Year: 2024, State_Abbr: 'ND', eavs_turnout_tot: 90000 },
      { Year: 2012, State_Abbr: 'ND', eavs_turnout_tot: 70000 },
      { Year: 2024, State_Abbr: 'WY', eavs_regist_tot: null, eavs_turnout_tot: null },
      { Year: 2024, State_Abbr: 'OH', eavs_regist_tot: null, eavs_turnout_tot: 600000 },
      { Year: 2024, State_Abbr: 'WI', eavs_regist_tot: null, eavs_turnout_tot: null },
    ],
    mart3: [
      { Year: 2024, State_Abbr: 'ND', county_fips_2022: '38017', eavs_regist_tot: -88 },
      { Year: 2012, State_Abbr: 'ND', county_fips_2022: '38017', eavs_regist_tot: null },
      { Year: 2024, State_Abbr: 'WY', county_fips_2022: '56001', eavs_regist_tot: -99 },
      { Year: 2024, State_Abbr: 'OH', county_fips_2022: '39049', eavs_regist_tot: null },
      { Year: 2024, State_Abbr: 'WI', county_fips_2022: '55079', eavs_regist_tot: -99 },
    ],
    mart4: [
      { Year: 2024, State_Abbr: 'ND', county_fips_2022: '38017', eavs_turnout_tot: 90000 },
      { Year: 2012, State_Abbr: 'ND', county_fips_2022: '38017', eavs_turnout_tot: 70000 },
      { Year: 2024, State_Abbr: 'WY', county_fips_2022: '56001', eavs_turnout_tot: -99 },
      { Year: 2024, State_Abbr: 'OH', county_fips_2022: '39049', eavs_turnout_tot: 600000 },
    ],
    mart9: [
      {
        Year: 2024,
        State_Abbr: 'WI',
        canonical_geo_id: 'WI_53000',
        fips_10_digit: '5553000000',
        Jurisdiction_Name: 'Milwaukee City',
        primary_county_fips: '55079',
        county_fips_2022: '55079',
        vcu_admin_grain: 'municipality',
      },
    ],
    errataRows: [],
    ericTimeline: [],
  });

  await withCoreStoreForTest(store, async () => {
    const nd2024 = (await getStateDetail('ND', 2024))!;
    assert.equal(nd2024.year, 2024);
    assert.equal(nd2024.kpis.shown.registered, 'Does not apply');
    const ndHtml = renderAt(<StatePage initialData={nd2024} />, '/places/nd', '/places/:state');
    assert.match(ndHtml, /Does not apply/);
    assert.match(ndHtml, /No voter registration in this state/);
    assert.doesNotMatch(ndHtml, /On the list in 2024/);

    const nd2012 = (await getStateDetail('ND', 2012))!;
    assert.equal(nd2012.year, 2012);
    assert.equal(nd2012.kpis.shown.registered, 'Does not apply');

    const cass = (await getCountyDetail('38017', 2024))!;
    assert.equal(cass.shown.registered, 'Does not apply');
    assert.equal(cass.history.find((h) => h.year === 2012)?.shown.registered, 'Does not apply');

    const wy = (await getStateDetail('WY', 2024))!;
    assert.equal(wy.kpis.shown.registered, 'Not available');
    assert.equal(wy.kpis.shown.ballots, 'Not available');
    const wyHtml = renderAt(<StatePage initialData={wy} />, '/places/wy', '/places/:state');
    assert.match(wyHtml, /Not available/);
    assert.match(wyHtml, /Marked “not available” in 2024/);
    assert.doesNotMatch(wyHtml, /On the list in 2024/);

    const albany = (await getCountyDetail('56001', 2024))!;
    assert.equal(albany.shown.registered, 'Not available');
    assert.equal(albany.shown.ballots, 'Not available');

    const oh = (await getStateDetail('OH', 2024))!;
    assert.equal(oh.kpis.shown.registered, 'No number');
    const ohHtml = renderAt(<StatePage initialData={oh} />, '/places/oh', '/places/:state');
    assert.match(ohHtml, /On the list in 2024/);

    const franklin = (await getCountyDetail('39049', 2024))!;
    assert.equal(franklin.shown.registered, 'No number');

    // Statewide-only state has no county-level offices, so it must NOT emit a false "Does not apply".
    const anchorage = (await getCountyDetail('02020', 2024))!;
    assert.equal(anchorage.shown.registered, 'No number');

    const milwaukeeCounty = (await getCountyDetail('55079', 2024))!;
    assert.equal(milwaukeeCounty.constituentVcus?.[0]?.shown.registered, 'Not available');

    const mke = (await getTownDetail('WI_53000', 2024))!;
    assert.equal(mke.shown.registered, 'Not available');
    assert.equal(mke.shown.ballots, 'Not available');
    assert.equal(mke.shown.mailReturned, 'Not available');
  });
});

test('table-corrections-meta merges both CSVs cleanly without collision and verifies every mapping and citation', async () => {
  const buildCsvPath = path.resolve(import.meta.dirname, '../../../answers/assets/table_corrections.csv');
  const buildRows = parseCsv(fs.readFileSync(buildCsvPath, 'utf-8'));
  const rawBuildTables = [...new Set(buildRows.map((r) => (r.table ?? '').trim()).filter(Boolean))];
  for (const rawTable of rawBuildTables) {
    assert.ok(
      Object.prototype.hasOwnProperty.call(BUILD_TABLE_TO_CATALOG_ALIAS, rawTable),
      `Unmapped answers/assets/table_corrections.csv table: ${rawTable}`,
    );
  }

  const catalog = makeCatalog([
    makeDataset('medsl-countypres-clean', 'Presidential election results by county'),
    makeDataset('law-in-force-elections', 'State voting laws in force'),
    makeDataset('verified-voting-audit-recount-laws', 'Audit and recount laws'),
    makeDataset('covi-raw-statutory-1996-2024', 'Cost of Voting Index components'),
    makeDataset('sentinel-churn-anomaly-scores', 'Voter removal anomaly scores'),
    makeDataset('uncorrected-example', 'Uncorrected example table'),
  ]);

  const summaries = allTableCorrectionSummaries(catalog.datasets);
  assert.equal(summaries.length, 10);
  const total = summaries.reduce((sum, s) => sum + s.count, 0);
  assert.equal(total, 1231);

  for (const s of summaries) {
    const info = tableCorrectionsForAlias(s.alias);
    assert.ok(info, `missing entries for ${s.alias}`);
    assert.equal(info.count, s.count);
    for (const e of info.entries) {
      assert.match(e.source, /^https:\/\//, `non-https source in ${s.alias}`);
      assert.ok(e.reason.trim().length > 0, `empty reason in ${s.alias}`);
    }
  }

  assert.equal(buildTableDetail(catalog, 'medsl-countypres-clean')?.tableCorrections?.count, 918);
  assert.equal(buildTableDetail(catalog, 'medsl-countypres-clean')?.tableCorrections?.scope, 'site_overlay');
  assert.equal(buildTableDetail(catalog, 'law-in-force-elections')?.tableCorrections?.count, 29);
  assert.equal(buildTableDetail(catalog, 'law-in-force-elections')?.tableCorrections?.scope, 'build_applied');
  assert.equal(buildTableDetail(catalog, 'verified-voting-audit-recount-laws')?.tableCorrections?.count, 15);
  assert.equal(buildTableDetail(catalog, 'covi-raw-statutory-1996-2024')?.tableCorrections?.count, 5);
  assert.equal(buildTableDetail(catalog, 'sentinel-churn-anomaly-scores')?.tableCorrections?.count, 43);
  assert.equal(buildTableDetail(catalog, 'uncorrected-example')?.tableCorrections, null);

  const store = buildCoreStoreFromTables({
    catalog,
    dimStates: [{ State_Abbr: 'NC', state_fips: '37', state_full: 'North Carolina', is_territory: false }],
    dimCounties: [],
    errataRows: [],
    ericTimeline: [],
  });
  await withCoreStoreForTest(store, async () => {
    const method = await getMethodPayload();
    assert.equal(method.tableCorrections.length, 10);
    assert.equal(method.tableCorrections.reduce((sum, s) => sum + s.count, 0), 1231);
  });
});

test('DataTablePage and MethodPage SSR render primary-source correction notices, safe links, and scope labels', () => {
  const catalog = makeCatalog([
    makeDataset('medsl-countypres-clean', 'Presidential election results by county'),
    makeDataset('sentinel-churn-anomaly-scores', 'Voter removal anomaly scores'),
    makeDataset('uncorrected-example', 'Uncorrected example table'),
  ]);

  const overlayDetail = buildTableDetail(catalog, 'medsl-countypres-clean')!;
  overlayDetail.tableCorrections = {
    count: 2,
    scope: 'site_overlay',
    scopes: ['site_overlay'],
    entries: [
      {
        key: 'medsl_join_fips=23999;year=2020',
        column: 'total_pres_votes',
        was: '(no row)',
        value: '5719',
        source: 'https://www.maine.gov/sos/example.xlsx',
        reason: 'Missing state overseas ballot row',
        scope: 'site_overlay',
      },
      {
        key: 'bad-url-row',
        column: 'total_pres_votes',
        was: '10',
        value: '11',
        source: 'javascript:alert(1)',
        reason: 'Unsafe URL must not render as link',
        scope: 'site_overlay',
      },
    ],
  };
  const overlayHtml = renderAt(<DataTablePage initialData={overlayDetail} />, '/data/medsl-countypres-clean', '/data/:alias');
  assert.match(overlayHtml, /Primary-source corrections \(2\)/);
  assert.match(overlayHtml, /before<\/strong> site corrections are applied/);
  assert.match(overlayHtml, /Parquet file, Excel CSV export, and row preview/);
  assert.match(overlayHtml, /\(missing row\)/);
  assert.match(overlayHtml, /https:\/\/www\.maine\.gov\/sos\/example\.xlsx/);
  assert.doesNotMatch(overlayHtml, /javascript:alert/);

  const buildDetail = buildTableDetail(catalog, 'sentinel-churn-anomaly-scores')!;
  const buildHtml = renderAt(<DataTablePage initialData={buildDetail} />, '/data/sentinel-churn-anomaly-scores', '/data/:alias');
  assert.match(buildHtml, /Primary-source corrections \(43\)/);
  assert.match(buildHtml, /already include them/);
  assert.match(buildHtml, /\(verified prior value\)/);
  assert.match(buildHtml, />blank</);
  assert.doesNotMatch(buildHtml, /before<\/strong> site corrections are applied/);

  const plainDetail = buildTableDetail(catalog, 'uncorrected-example')!;
  const plainHtml = renderAt(<DataTablePage initialData={plainDetail} />, '/data/uncorrected-example', '/data/:alias');
  assert.doesNotMatch(plainHtml, /Primary-source corrections/);

  const methodPayload: MethodPayload = {
    checkTest: null,
    stateFiles: null,
    catalogVersion: 'test',
    activeReleaseId: 'test-release',
    releaseManifestUrl: 'https://example.invalid/manifest.json',
    datasetCount: catalog.datasets.length,
    layerCounts: [{ layer: 'source', count: catalog.datasets.length }],
    datasets: catalog.datasets.map((d) => ({
      alias: d.alias,
      name: d.name,
      layer: d.layer,
      description: d.description,
      rows: d.rows,
      sizeKb: 10,
      columnCount: 2,
    })),
    errata: [],
    tableCorrections: allTableCorrectionSummaries(catalog.datasets),
    ericTimeline: [],
    measures: [],
    yearSpan: '2004 to 2024',
    latestYear: 2024,
    equipmentYear: 2024,
    waitYear: 2024,
    rules: {
      historyElections: 4,
      minYearCoverage: 0.8,
      minPatternChecks: 2,
      placeMinimums: { mailBallots: 100, registeredVoters: 1000, votesCast: 1000, pollingPlaces: 2 },
      lowReportingPct: 80,
      minWaitAnswers: 10,
      placesNow: 0,
      patternsNow: 0,
    },
  };
  const methodHtml = renderAt(<MethodPage initialData={methodPayload} />, '/how-we-know', '/how-we-know');
  assert.match(methodHtml, /Primary-source corrections to other tables/);
  assert.match(methodHtml, /1,231/);
  assert.match(methodHtml, /Applied on this site/);
  assert.match(methodHtml, /Baked into download/);
  assert.match(methodHtml, /\/data\/medsl-countypres-clean/);
  assert.match(methodHtml, /\/data\/law-in-force-elections/);
});
