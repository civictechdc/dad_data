import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import catalogSettings from '../../../catalog.json' with { type: 'json' };
import wording from '../../../wording.json' with { type: 'json' };
import { ANALYTICAL_MARTS } from '../csv-data.js';
import { ddkDatasetUrl, type CatalogDatasetMeta, type DdkCatalogState } from './catalog.js';
import { buildDataLibrary, buildTableDetail, companionTablesFor, loadCompanionCoverage, tablesForTopic } from './data-library.js';
import {
  buildCoreStoreFromTables,
  getCountyDetail,
  getStateDetail,
  getWaitTimesPayload,
  withCoreStoreForTest,
} from './data-service.js';
import { buildTopicDetail } from './topic-pages.js';
import {
  companionAliasesForCounty,
  companionAliasesForState,
  DATA_LIBRARY_THEMES,
  TOPIC_COMPANION_TABLES,
  WAIT_TIME_COMPANION_TABLES,
} from './topics.js';
import { CompanionDatasets, formatFileSize, TableCards } from '../client/components/DataPanels.js';
import { DataLibraryPage } from '../client/pages/DataLibraryPage.js';
import { DataTablePage } from '../client/pages/DataTablePage.js';
import { MethodPage } from '../client/pages/MethodPage.js';
import type { MethodPayload } from '../client/api.js';

function renderAt(element: React.ReactElement, initialEntry = '/', path = '*') {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[initialEntry]}>
      <Routes>
        <Route path={path} element={element} />
      </Routes>
    </MemoryRouter>,
  );
}

function makeDataset(overrides: Partial<CatalogDatasetMeta> & Pick<CatalogDatasetMeta, 'alias' | 'name' | 'layer' | 'subjects'>): CatalogDatasetMeta {
  const url = `https://dad.spicygov.ai/data/objects/test/${overrides.alias}.parquet`;
  return {
    description: `Plain description for ${overrides.alias}.`,
    rows: 100,
    sizeBytes: 50_000,
    columns: ['State_Abbr', 'Year'],
    columnDetails: [
      { name: 'State_Abbr', type: 'Utf8', description: 'Two-letter state code.' },
      { name: 'Year', type: 'Int64', description: 'Election year.' },
    ],
    rowMeaning: 'One state in one year.',
    warnings: [`Watch out for partial reporting in ${overrides.alias}.`],
    technicalNotes: 'Technical note.',
    publishers: [{ name: 'Official Publisher' }],
    madeFrom: [],
    geography: '50 U.S. states and District of Columbia',
    years: '2020 to 2024',
    citation: 'Test citation.',
    origin: 'publisher',
    files: [{ name: `${overrides.alias}.parquet`, url, rows: overrides.rows ?? 100, sizeBytes: overrides.sizeBytes ?? 50_000 }],
    url,
    ...overrides,
  };
}

function makeCatalog(datasets: CatalogDatasetMeta[]): DdkCatalogState {
  return {
    fetchedAt: Date.now(),
    catalogVersion: 'abc123def456',
    activeReleaseId: 'abc123def4567890',
    releaseManifestUrl: 'https://dad.spicygov.ai/release.manifest.json',
    datasets,
    tableMap: new Map(
      datasets.map((d) => [d.alias, { url: d.url ?? '', rows: d.rows, sizeBytes: d.sizeBytes, sha256: null, memberCount: d.files.length }]),
    ),
  };
}

const HIGHLIGHTED_DATASETS = [
  'courtlistener-purcell-citations',
  'eric-exit-multistate-panel-2009-2026',
  'usps-rto-county-exposure-2026',
  'usps-spm-county-rollup',
  'verified-voting-dre-audit-2024-jurisdiction',
  'verified-voting-dre-audit-2024-state',
  'county-election-budgets-harmonized',
  'irs-990-funder-filings-summary',
  'chen-2016-county-wait-times',
  'polling-wait-times-mrp-county',
  'law-in-force-elections',
  'covi-raw-statutory-1996-2024',
  'transparency-scorecard-state',
  'transparency-scorecard-jurisdiction',
] as const;

// Use the publisher's real aliases and subject tags, independently of the site's curated lists.
// Of the added tables, only these have a title of their own in `wording.json`.
const electionRecords = Object.entries(catalogSettings.added)
  .filter(([key]) => 'title' in wording[key as keyof typeof wording])
  .map(([key, spec]) => {
    const words = wording[key as keyof typeof wording];
    return makeDataset({
      alias: key.replaceAll('_', '-'),
      name: 'title' in words ? words.title : '',
      description: 'description' in words ? words.description : '',
      rowMeaning: 'row_meaning' in words ? words.row_meaning : '',
      warnings: words.limitations,
      subjects: spec.topics,
      layer: 'answers',
    });
  });

test('Election records appear once in the library and under their published topics, including partial releases', () => {
  assert.equal(electionRecords.length, 5);
  for (const datasets of [electionRecords, ...electionRecords.map((table) => [table]), []]) {
    const catalog = makeCatalog(datasets);
    const expected = datasets.map((d) => d.alias).sort();
    const library = buildDataLibrary(catalog);
    assert.deepEqual(library.themes.flatMap((theme) => theme.aliases).sort(), expected);
    for (const slug of ['votes', 'machines', 'records']) {
      const cards = companionTablesFor(catalog, TOPIC_COMPANION_TABLES[slug]!);
      assert.deepEqual(cards.map((d) => d.alias).sort(), tablesForTopic(catalog, slug).map((d) => d.alias).sort(), slug);
      const html = renderAt(<CompanionDatasets tables={cards} />);
      for (const { alias } of electionRecords) {
        assert.equal(html.includes(`href="/data/${alias}"`), cards.some((card) => card.alias === alias));
      }
    }
    for (const aliases of [companionAliasesForState('NC'), companionAliasesForCounty('NC', '37183')]) {
      assert.deepEqual(companionTablesFor(catalog, aliases).map((d) => d.alias).sort(), expected);
    }
    for (const { alias } of electionRecords) {
      assert.equal(buildTableDetail(catalog, alias)?.alias ?? null, expected.includes(alias) ? alias : null);
    }
  }
});

test('Election record links follow each published table’s place keys without treating statewide rows as county data', async () => {
  const catalog = makeCatalog(electionRecords);
  const aliases = electionRecords.map((d) => d.alias);
  const requests: string[] = [];
  const read = async (alias: string, columns: string[]) => {
    requests.push(alias);
    assert.deepEqual(columns, ['State_Abbr', 'county_fips_2022']);
    return [
      { State_Abbr: 'NC', county_fips_2022: alias === aliases[0] ? '37183' : null },
      { State_Abbr: 'OH', county_fips_2022: null },
    ];
  };
  const empty = await loadCompanionCoverage(makeCatalog([]), read);
  assert.deepEqual(requests, []);
  const coverage = await loadCompanionCoverage(catalog, read);
  assert.deepEqual(requests.sort(), [...aliases].sort());
  const linked = (list: string[]) => companionTablesFor(catalog, list).map((d) => d.alias).sort();
  assert.deepEqual(linked(companionAliasesForState('NC', empty)), []);
  assert.deepEqual(linked(companionAliasesForState('nc', coverage)), [...aliases].sort());
  assert.deepEqual(linked(companionAliasesForState('TX', coverage)), []);
  assert.deepEqual(linked(companionAliasesForCounty('NC', '37183', coverage)), [aliases[0]]);
  assert.deepEqual(linked(companionAliasesForCounty('NC', '37001', coverage)), []);
  assert.deepEqual(linked(companionAliasesForCounty('OH', '39049', coverage)), []);
  assert.deepEqual(linked(companionAliasesForCounty('OH', '37183', coverage)), []);
});

test('Election record titles, row descriptions and warnings use reader language and keep machine names in links', () => {
  const internal = /forensics|[a-z0-9]+_[a-z0-9_]+/i;
  for (const planted of ['CVR Forensics', 'trust_lane', 'partial_cvr_coverage', 'all_precincts_reported']) {
    assert.match(planted, internal);
  }
  for (const table of electionRecords) {
    const key = table.alias.replaceAll('-', '_');
    const path = new URL(`../../../answers/contracts/${key}.json`, import.meta.url);
    const contract = JSON.parse(readFileSync(path, 'utf8'));
    // The publisher resolves shared columns and moves the original limitations to technical notes.
    const columns: { description?: string }[] = contract.schema[0].properties;
    const descriptions = columns.flatMap((column) => column.description ?? []);
    assert.ok(descriptions.length, table.alias);
    for (const text of [
      table.name, table.description, table.rowMeaning, ...table.warnings,
      ...descriptions, contract.description.limitations,
    ]) {
      assert.ok(text.trim(), table.alias);
      assert.doesNotMatch(text, internal);
      assert.doesNotMatch(text, /marked certified|uncertified snapshots/i);
    }
  }
  const mart = ANALYTICAL_MARTS.find((m) => m.id === 'mart_8')!;
  assert.equal(mart.domain, 'District estimates & ballot records');
  assert.doesNotMatch(mart.description, internal);
  assert.equal(wording.cvr_county_forensics_summary.title, 'Blank and over-marked ballots');
});

test('Election record notes explain missing votes, partial coverage, privacy and certification limits', () => {
  const blank = wording.cvr_county_forensics_summary.limitations.join(' ');
  const methods = wording.cvr_county_ballot_method_summary.limitations.join(' ');
  for (const text of [blank, methods]) {
    assert.match(text, /35 (?:U\.S\. )?states/i);
    assert.match(text, /nation|whole country/i);
    assert.match(text, /official county records.*civic references.*third-party mirrors/i);
    assert.match(text, /never add|never sum/i);
  }
  assert.match(blank, /skip.*(?:purpose|intentionally)|choose to skip/i);
  assert.match(blank, /mail.*scanner.*warn/i);
  assert.match(blank, /incomplete|partial/i);
  assert.match(methods, /under 11|fewer than 11/i);
  assert.match(methods, /below 100|fewer than 100/i);
  const results = wording.enr_ballot_mode_county_summary.limitations.join(' ');
  assert.match(results, /precincts?.*report/i);
  assert.match(results, /(?:county or state|officials certified).*canvass/i);
  assert.match(results, /votes.*contests/i);
  assert.match(wording.silver_election_data_coverage.limitations.join(' '), /missing|absence/i);
});

test('ddkDatasetUrl builds live viewer URLs and encodes dataset aliases', () => {
  assert.equal(
    ddkDatasetUrl('courtlistener-purcell-citations'),
    'https://ddk.spicygov.ai/dataset?catalog=eavs-clc&dataset=courtlistener-purcell-citations',
  );
  assert.equal(
    ddkDatasetUrl('weird alias/1'),
    'https://ddk.spicygov.ai/dataset?catalog=eavs-clc&dataset=weird%20alias%2F1',
  );
  assert.equal(formatFileSize(0), '—');
  assert.equal(formatFileSize(400), '1 KB');
  assert.equal(formatFileSize(2_500_000), '2.5 MB');
});

test('All 14 highlighted datasets belong to curated themes and buildDataLibrary populates real metadata without orphans', () => {
  const themedAliases = new Set(DATA_LIBRARY_THEMES.flatMap((t) => t.aliases));
  for (const alias of HIGHLIGHTED_DATASETS) {
    assert.ok(themedAliases.has(alias), `highlighted dataset ${alias} missing from DATA_LIBRARY_THEMES`);
  }

  const catalog = makeCatalog([
    makeDataset({
      alias: 'courtlistener-purcell-citations',
      name: 'Court opinions citing major voting rights cases',
      layer: 'source',
      subjects: ['election-laws-litigation'],
      rows: 13544,
      sizeBytes: 3_400_000,
    }),
    makeDataset({
      alias: 'eric-exit-multistate-panel-2009-2026',
      name: 'Voter roll changes after leaving ERIC',
      layer: 'source',
      subjects: ['voter-rolls-eric'],
      rows: 11310,
      geography: '4 states (CO, FL, MD, VA)',
      years: '2017 to 2026',
    }),
    makeDataset({
      alias: 'mail-lifecycle-birdie-disparities-k11',
      name: 'Mail ballots rejected, late or fixed, by race',
      layer: 'linked',
      subjects: ['mail-voting-usps'],
      rows: 5079,
      warnings: [
        'Only North Carolina, Florida and South Carolina are covered.',
        'No modeled race estimates (such as BISG or BIRDiE) are included; every group uses self-reported race from state voter files.',
      ],
    }),
    makeDataset({
      alias: 'polling-wait-times-mrp-county',
      name: 'Direct 2024 SPAE polling wait times by county',
      layer: 'linked',
      subjects: ['polling-access-waits'],
      rows: 3144,
      origin: 'model',
      warnings: [],
    }),
    makeDataset({
      alias: 'precinct-crosswalk-2024',
      name: 'Voting precincts in the 2024 election',
      layer: 'linked',
      subjects: ['precincts-redistricting'],
      rows: 199705,
      sizeBytes: 18_200_000,
      files: [
        { name: 'state=AL.parquet', url: 'https://dad.spicygov.ai/a.parquet', rows: 1000, sizeBytes: 10_000 },
        { name: 'state=AK.parquet', url: 'https://dad.spicygov.ai/b.parquet', rows: 500, sizeBytes: 8_000 },
      ],
    }),
    makeDataset({
      alias: 'nv-ballots-by-county',
      name: 'Nevada ballots by county',
      layer: 'source',
      subjects: ['turnout-benchmarks'],
      rows: 17,
      warnings: [],
    }),
  ]);

  const lib = buildDataLibrary(catalog);
  assert.equal(lib.tables.length, catalog.datasets.length);
  assert.equal(lib.themes.some((t) => t.slug === 'machines-and-audits'), false, 'empty themes are omitted');

  const court = lib.tables.find((t) => t.alias === 'courtlistener-purcell-citations')!;
  assert.equal(court.rows, 13544);
  assert.equal(court.fileCount, 1);
  assert.equal(court.parquetUrl, 'https://dad.spicygov.ai/data/objects/test/courtlistener-purcell-citations.parquet');
  assert.equal(court.ddkViewerUrl, ddkDatasetUrl('courtlistener-purcell-citations'));

  const multi = lib.tables.find((t) => t.alias === 'precinct-crosswalk-2024')!;
  assert.equal(multi.fileCount, 2);
  assert.equal(multi.parquetUrl, null, 'multi-shard tables must not link only shard 0');

  const waits = lib.tables.find((t) => t.alias === 'polling-wait-times-mrp-county')!;
  assert.equal(waits.origin, 'Direct weighted averages from a voter survey');
  assert.ok(waits.warnings.some((w) => /not statistical-model estimates/i.test(w)));

  const nv = lib.tables.find((t) => t.alias === 'nv-ballots-by-county')!;
  assert.ok(nv.warnings.some((w) => /Confidential/.test(w) && /public release/i.test(w)));

  // Unfiltered renders every catalog table, curated collections, DDK/Parquet/multi-file links, and critical caveats
  const allHtml = renderAt(<DataLibraryPage initialData={lib} />, '/data', '/data');
  assert.equal((allHtml.match(/data-table-card="/g) ?? []).length, catalog.datasets.length);
  for (const ds of catalog.datasets) {
    assert.ok(allHtml.includes(`data-table-card="${ds.alias}"`), `missing data-table-card for ${ds.alias}`);
    assert.ok(allHtml.includes(`/data/${ds.alias}`), `missing ${ds.alias}`);
    assert.ok(allHtml.includes(ds.alias), `missing alias ${ds.alias}`);
  }
  assert.match(allHtml, /Start with a collection/);
  assert.match(allHtml, /6 of 6 tables/);
  assert.match(allHtml, /No modeled race estimates \(such as BISG or BIRDiE\)/);
  assert.match(allHtml, /not statistical-model estimates/);
  assert.match(allHtml, /2 files \(18\.2 MB\)/);
  assert.match(allHtml, /View in DDK/);
  assert.match(allHtml, /Parquet \(3\.4 MB\)/);
  assert.doesNotMatch(allHtml, /\bNaN\b/);

  // Theme filter
  const lawsHtml = renderAt(<DataLibraryPage initialData={lib} />, '/data?theme=laws-and-courts', '/data');
  assert.match(lawsHtml, /1 of 6 tables/);
  assert.match(lawsHtml, /courtlistener-purcell-citations/);
  assert.doesNotMatch(lawsHtml, /eric-exit-multistate-panel-2009-2026/);
  assert.match(lawsHtml, /Show all/);

  // Layer + caveat search (matches BISG inside warnings, not just title/description)
  const bisgHtml = renderAt(<DataLibraryPage initialData={lib} />, '/data?layer=linked&q=BISG', '/data');
  assert.match(bisgHtml, /1 of 6 tables/);
  assert.match(bisgHtml, /mail-lifecycle-birdie-disparities-k11/);

  // Sort by rows puts 199,705 before 17
  const sortedHtml = renderAt(<DataLibraryPage initialData={lib} />, '/data?sort=rows', '/data');
  assert.ok(sortedHtml.indexOf('precinct-crosswalk-2024') < sortedHtml.indexOf('nv-ballots-by-county'));

  // Sort by name puts Court opinions before Direct 2024
  const nameHtml = renderAt(<DataLibraryPage initialData={lib} />, '/data?sort=name', '/data');
  assert.ok(nameHtml.indexOf('courtlistener-purcell-citations') < nameHtml.indexOf('polling-wait-times-mrp-county'));

  // Empty search shows plain-English fallback
  const noneHtml = renderAt(<DataLibraryPage initialData={lib} />, '/data?q=no-such-dataset-xyz', '/data');
  assert.match(noneHtml, /0 of 6 tables/);
  assert.match(noneHtml, /No table matches/);

  // DataTablePage includes direct DDK viewer link
  const detail = buildTableDetail(catalog, 'courtlistener-purcell-citations')!;
  const detailHtml = renderAt(<DataTablePage initialData={detail} />, '/data/courtlistener-purcell-citations', '/data/:alias');
  assert.match(detailHtml, /Open in DDK data viewer/);
  assert.ok(detailHtml.includes(detail.ddkViewerUrl.replace(/&/g, '&amp;')));

  // Empty CompanionDatasets renders nothing
  assert.equal(renderAt(<CompanionDatasets tables={[]} />), '');
});

test('State and county companion lists scope narrow multi-state tables honestly and producers wire every prop', async () => {
  assert.ok(companionAliasesForState('CO').includes('eric-exit-multistate-panel-2009-2026'));
  assert.ok(companionAliasesForState('VA').includes('eric-exit-multistate-panel-2009-2026'));
  assert.ok(!companionAliasesForState('OH').includes('eric-exit-multistate-panel-2009-2026'));
  assert.ok(companionAliasesForState('DC').includes('law-in-force-elections'));
  assert.ok(!companionAliasesForState('DC').includes('covi-raw-statutory-1996-2024'));
  assert.ok(!companionAliasesForState('PR').includes('law-in-force-elections'));
  assert.ok(!companionAliasesForState('PR').includes('covi-raw-statutory-1996-2024'));
  assert.ok(!companionAliasesForState('PR').includes('verified-voting-audit-recount-laws'));
  assert.ok(companionAliasesForState('VI').includes('verified-voting-audit-recount-laws'));
  assert.ok(companionAliasesForState('PR').includes('courtlistener-purcell-citations'));
  assert.ok(!companionAliasesForState('AS').includes('courtlistener-purcell-citations'));
  assert.ok(companionAliasesForState('TX').includes('tx-sb1-mail-rejections-county'));
  assert.ok(!companionAliasesForState('NC').includes('tx-sb1-mail-rejections-county'));
  assert.ok(companionAliasesForState('NC').includes('nc-mail-arrival-county-race-k11'));
  assert.ok(companionAliasesForState('WA').includes('wa-signature-late-rejections'));
  assert.ok(companionAliasesForCounty('FL', '12086').includes('mail-lifecycle-birdie-disparities-k11'));
  assert.ok(!companionAliasesForCounty('OH', '39049').includes('mail-lifecycle-birdie-disparities-k11'));
  // County-level scoping matches live Parquet grain
  assert.ok(!companionAliasesForCounty('AK', '02020').includes('county-election-budgets-harmonized'));
  assert.ok(!companionAliasesForCounty('MA', '25017').includes('county-election-budgets-harmonized'));
  assert.ok(!companionAliasesForCounty('PR', '72127').includes('county-election-budgets-harmonized'));
  assert.ok(!companionAliasesForCounty('PR', '72127').includes('polling-wait-times-mrp-county'));
  assert.ok(!companionAliasesForCounty('AK', '02020').includes('chen-2016-county-wait-times'));
  assert.ok(!companionAliasesForCounty('CO', '08031').includes('chen-2016-county-wait-times'));
  assert.ok(!companionAliasesForCounty('VA', '51059').includes('eric-exit-multistate-panel-2009-2026'));
  assert.ok(companionAliasesForCounty('CO', '08031').includes('eric-exit-multistate-panel-2009-2026'));
  assert.ok(companionAliasesForCounty('NV', '32031').includes('sentinel-voter-churn-k11'));
  assert.ok(!companionAliasesForCounty('NV', '32003').includes('sentinel-voter-churn-k11'));
  assert.ok(companionAliasesForCounty('NC', '37183').includes('sentinel-voter-churn-k11'));

  const catalog = makeCatalog(
    [
      ...new Set([
        ...Object.values(TOPIC_COMPANION_TABLES).flat(),
        ...WAIT_TIME_COMPANION_TABLES,
        ...companionAliasesForState('CO'),
        ...companionAliasesForState('TX'),
        ...companionAliasesForState('NC'),
        ...companionAliasesForCounty('NC', '37183'),
      ]),
    ].map((alias) =>
      makeDataset({
        alias,
        name: `Table ${alias}`,
        layer: alias.startsWith('mart-') ? 'answers' : 'source',
        subjects: ['data-transparency'],
      }),
    ),
  );

  // companionTablesFor omits missing aliases cleanly without fabricating placeholders
  const subset = companionTablesFor(catalog, ['courtlistener-purcell-citations', 'nonexistent-alias', 'courtlistener-purcell-citations']);
  assert.deepEqual(subset.map((t) => t.alias), ['courtlistener-purcell-citations']);

  const store = buildCoreStoreFromTables({
    catalog,
    companionCoverage: await loadCompanionCoverage(catalog, async () => [{ State_Abbr: 'NC', county_fips_2022: '37183' }]),
    dimStates: [
      { State_Abbr: 'NC', state_fips: '37', state_full: 'North Carolina', is_territory: false },
      { State_Abbr: 'OH', state_fips: '39', state_full: 'Ohio', is_territory: false },
    ],
    dimCounties: [
      { county_fips_2022: '37183', State_Abbr: 'NC', county_name: 'WAKE COUNTY' },
      { county_fips_2022: '39049', State_Abbr: 'OH', county_name: 'FRANKLIN COUNTY' },
    ],
    errataRows: [],
    ericTimeline: [],
  });

  await withCoreStoreForTest(store, async () => {
    const mailTopic = (await buildTopicDetail(store, 'mail-voting'))!;
    assert.ok(mailTopic.companionTables.some((t) => t.alias === 'usps-rto-county-exposure-2026'));

    const nc = (await getStateDetail('NC', 2024))!;
    assert.ok(nc.companionTables.some((t) => t.alias === 'nc-mail-arrival-county-race-k11'));
    assert.ok(!nc.companionTables.some((t) => t.alias === 'eric-exit-multistate-panel-2009-2026'));

    const wake = (await getCountyDetail('37183', 2024))!;
    assert.ok(wake.companionTables.some((t) => t.alias === 'usps-rto-county-exposure-2026'));
    assert.ok(wake.companionTables.some((t) => t.alias === 'mail-lifecycle-birdie-disparities-k11'));

    const franklin = (await getCountyDetail('39049', 2024))!;
    assert.ok(!franklin.companionTables.some((t) => t.alias === 'mail-lifecycle-birdie-disparities-k11'));
    for (const { alias } of electionRecords) {
      assert.ok(nc.companionTables.some((t) => t.alias === alias), alias);
      assert.ok(wake.companionTables.some((t) => t.alias === alias), alias);
      assert.ok(!franklin.companionTables.some((t) => t.alias === alias), alias);
    }

    const waits = await getWaitTimesPayload();
    assert.ok(waits.companionTables.some((t) => t.alias === 'chen-2016-county-wait-times'));
    assert.ok(waits.companionTables.some((t) => t.alias === 'polling-wait-times-mrp-county'));

    const html = renderAt(<CompanionDatasets tables={waits.companionTables} heading="Wait tables" />);
    assert.match(html, /Wait tables/);
    assert.match(html, /chen-2016-county-wait-times/);
    assert.match(html, /ddk\.spicygov\.ai\/dataset\?catalog=eavs-clc&amp;dataset=chen-2016-county-wait-times/);
  });
});

test('Stripped static catalogs preserve single-file Parquet links and multi-shard counts, and CompanionDatasets preserves k<11 + BISG + more notes', () => {
  const strippedCatalog = makeCatalog([
    makeDataset({
      alias: 'single-static',
      name: 'Single Static Table',
      layer: 'source',
      subjects: ['data-transparency'],
      files: [],
      fileCount: 1,
      url: 'https://dad.spicygov.ai/data/objects/test/single-static.parquet',
    }),
    makeDataset({
      alias: 'multi-static',
      name: 'Multi Static Table',
      layer: 'linked',
      subjects: ['precincts-redistricting'],
      files: [],
      fileCount: 51,
      url: 'https://dad.spicygov.ai/data/objects/test/shard0.parquet',
    }),
    makeDataset({
      alias: 'legacy-static',
      name: 'Legacy Static Table',
      layer: 'source',
      subjects: ['data-transparency'],
      files: [],
      url: 'https://dad.spicygov.ai/data/objects/test/unknown.parquet',
    }),
    makeDataset({
      alias: 'mail-lifecycle-birdie-disparities-k11',
      name: 'Mail ballots rejected, late or fixed, by race',
      layer: 'linked',
      subjects: ['mail-voting-usps'],
      warnings: [
        'Only North Carolina, Florida and South Carolina are covered.',
        'No modeled race estimates (such as BISG or BIRDiE) are included; every group uses self-reported race from state voter files.',
        'Groups under 11 people are hidden, so the visible groups may not add up to the total.',
        'Florida figures come from presidential primaries.',
      ],
    }),
  ]);
  const lib = buildDataLibrary(strippedCatalog);
  const single = lib.tables.find((t) => t.alias === 'single-static')!;
  assert.equal(single.fileCount, 1);
  assert.equal(single.parquetUrl, 'https://dad.spicygov.ai/data/objects/test/single-static.parquet');

  const multi = lib.tables.find((t) => t.alias === 'multi-static')!;
  assert.equal(multi.fileCount, 51);
  assert.equal(multi.parquetUrl, null);

  const legacy = lib.tables.find((t) => t.alias === 'legacy-static')!;
  assert.equal(legacy.fileCount, 0);
  assert.equal(legacy.parquetUrl, null);

  const k11 = lib.tables.find((t) => t.alias === 'mail-lifecycle-birdie-disparities-k11')!;
  const html = renderAt(<CompanionDatasets tables={[k11]} heading="Race disclosures" />);
  assert.match(html, /No modeled race estimates \(such as BISG or BIRDiE\)/);
  assert.match(html, /Groups under 11 people are hidden/);
  assert.match(html, /\+1 more note/);
  assert.match(html, /\/data\/mail-lifecycle-birdie-disparities-k11#limits-heading/);
  assert.doesNotMatch(html, /line-clamp-3/);
});

test('DataPanels preserves privacy-noise and territory caveats and prioritizes privacy notices within the 3-warning cap', () => {
  const fromWording = (alias: keyof typeof wording) =>
    makeDataset({
      alias: alias.replaceAll('_', '-'),
      name: alias,
      layer: 'linked',
      subjects: ['data-transparency'],
      warnings: wording[alias].limitations,
    });
  const precinct = fromWording('precinct_block_weights_2024');
  const legislation = fromWording('state_election_legislation');
  const cdRollups = fromWording('mart_8_cd_rollups_cvr_forensics');
  const forensics = fromWording('cvr_county_forensics_summary');
  const birdie = fromWording('mail_lifecycle_birdie_disparities_k11');
  const ersTypology = fromWording('ers_county_typology_2025');
  const mailTotals = fromWording('mail_ballot_state_totals');
  const mailFunnel = fromWording('mail_lifecycle_funnel_7state');
  const mailLost = fromWording('mart_2_mail_rejection_lost_votes');
  const reconciliation = fromWording('stage_reconciliation_county');
  const excludedTerritories = makeDataset({
    alias: 'synthetic-territories',
    name: 'Synthetic territories',
    layer: 'linked',
    subjects: ['data-transparency'],
    warnings: ['Lead note.', 'Middle note.', "Territories aren't included in this rollup."],
  });
  const starvedPrivacy = makeDataset({
    alias: 'synthetic-priority',
    name: 'Synthetic priority',
    layer: 'linked',
    subjects: ['data-transparency'],
    warnings: [
      'Lead summary note.',
      'Never add these rows together.',
      'No modeled race estimates (such as BISG or BIRDiE) are included.',
      'Groups under 11 people are hidden.',
    ],
  });
  const suppressedAndDedup = makeDataset({
    alias: 'synthetic-three-privacy',
    name: 'Synthetic three privacy',
    layer: 'linked',
    subjects: ['data-transparency'],
    warnings: [
      'Lead generic note.',
      'Lead generic note.',
      'Cells are suppressed for small counts.',
      'Groups under 11 people are hidden.',
      'Confidential microdata excluded.',
    ],
  });

  const summaries = buildDataLibrary(
    makeCatalog([
      precinct,
      legislation,
      cdRollups,
      forensics,
      birdie,
      ersTypology,
      mailTotals,
      mailFunnel,
      mailLost,
      reconciliation,
      excludedTerritories,
      starvedPrivacy,
      suppressedAndDedup,
    ]),
  ).tables;
  const html = renderAt(<TableCards tables={summaries} />);
  assert.match(html, /changes small numbers slightly to protect privacy/);
  assert.match(html, /An introduced bill is not enacted law/);
  assert.match(html, /Non-voting delegate districts in the territories are included/);
  assert.match(html, /hides a total for privacy/);
  assert.match(html, /protects privacy and does not indicate a mismatch/);
  assert.match(html, /No modeled race estimates \(such as BISG or BIRDiE\)/);
  assert.match(html, /Groups under 11 people are hidden\. We also leave out a measure/);
  assert.match(html, /Covers the 50 states and D\.C\. only, not U\.S\. territories\./);
  assert.match(html, /Pennsylvania&#x27;s file already hides its small groups/);
  assert.match(html, /hide its 2026 totals because they could reveal groups of 1 to 10 ballots/);
  assert.match(html, /empty because they could reveal a group of 1 to 10 ballots/);
  assert.match(html, /small random changes to precinct reports to protect voters/);
  assert.match(html, /Territories aren&#x27;t included in this rollup\./);

  const prioritySummary = summaries.find((t) => t.alias === 'synthetic-priority')!;
  const priorityHtml = renderAt(<CompanionDatasets tables={[prioritySummary]} heading="Priority check" />);
  assert.match(priorityHtml, /Lead summary note\./);
  assert.match(priorityHtml, /Groups under 11 people are hidden\./);
  assert.match(priorityHtml, /Never add these rows together\./);
  assert.match(priorityHtml, /\+1 more note/);
  assert.doesNotMatch(priorityHtml, /BISG or BIRDiE/);

  const threePrivacySummary = summaries.find((t) => t.alias === 'synthetic-three-privacy')!;
  const threePrivacyHtml = renderAt(<CompanionDatasets tables={[threePrivacySummary]} heading="Privacy cap" />);
  assert.match(threePrivacyHtml, /Cells are suppressed for small counts\./);
  assert.match(threePrivacyHtml, /Groups under 11 people are hidden\./);
  assert.match(threePrivacyHtml, /Confidential microdata excluded\./);
  assert.doesNotMatch(threePrivacyHtml, /Lead generic note\./);
  assert.match(threePrivacyHtml, /\+1 more note(?![s])/);
});

test('MethodPage links transparency scorecards when present in data.datasets', () => {
  const payload: MethodPayload = {
    checkTest: null,
    stateFiles: null,
    catalogVersion: 'test12345678',
    activeReleaseId: 'test1234567890',
    releaseManifestUrl: 'https://example.invalid/manifest.json',
    datasetCount: 2,
    layerCounts: [{ layer: 'linked', count: 2 }],
    datasets: [
      { alias: 'transparency-scorecard-state', name: 'State scorecard', layer: 'linked', description: '', rows: 167, sizeKb: 20, columnCount: 8 },
      { alias: 'transparency-scorecard-jurisdiction', name: 'Local scorecard', layer: 'linked', description: '', rows: 19375, sizeKb: 500, columnCount: 8 },
    ],
    errata: [],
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
      maxPlacesPerQuestion: 2,
      placeMinimums: { mailBallots: 100, registeredVoters: 1000, votesCast: 1000, pollingPlaces: 2 },
      lowReportingPct: 80,
      minWaitAnswers: 10,
      minCases: 30,
      placesNow: 0,
      patternsNow: 0,
    },
  };
  const html = renderAt(<MethodPage initialData={payload} />, '/how-we-know', '/how-we-know');
  assert.match(html, /\/data\/transparency-scorecard-state/);
  assert.match(html, /State reporting scorecard \(167\)/);
  // The list of known errors comes in two parts. The counts are those of the whole list.
  const first = renderAt(<MethodPage initialData={{ ...payload, errata: [{ erratum_id: 'A', basis: 'judgment' }], errataCount: { all: 1234, judged: 56 } }} />, '/how-we-know', '/how-we-know');
  assert.match(first, /1,234 documented issues so far/);
  assert.match(first, /Of the 1,234 problems in our public list, 56 rest on a judgment call/);
  assert.match(first, /Loading the other 1,233/);
  assert.doesNotMatch(html, /Loading the other/);
  assert.match(html, /\/data\/transparency-scorecard-jurisdiction/);
  assert.match(html, /Local office scorecard \(19,375\)/);
});
