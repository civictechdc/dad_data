import assert from 'node:assert/strict';
import { test } from 'node:test';
import { toCsv } from '../client/parquet.js';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { StaticRouter } from 'react-router-dom';
import { DataTablePage } from '../client/pages/DataTablePage.js';
import { catalogRecords, type CatalogDatasetMeta, type DdkCatalogState } from './catalog.js';
import { buildDataLibrary, buildTableDetail, sentences } from './data-library.js';
import type { TableDetailResponse } from './types.js';

const MAKER = 'https://github.com/example/catalog';

function catalogWith(record: object, derivations: object[] = []) {
  const extensions = {
    'urn:ddk:publisher:discovery': { guides: [{ author: { url: MAKER } }], records: [{ target: { datasetId: 'id:a' }, ...record }] },
    'urn:ddk:lineage:derivations': derivations,
  };
  return { extensions: { 'urn:ddk:catalog:assembly': { projectExtensions: [{ extensions }] } } };
}

test('Plain warnings, sources and licenses come from the catalog', () => {
  const publishers = [{ name: 'Census Bureau', url: 'https://www.census.gov/', license: { name: 'Public domain' } }];
  const catalog = catalogWith(
    { publishers, technicalNotes: 'Uses E89.', citation: { text: 'Cite me.' }, coverage: { geography: 'Ohio', period: { start: '2012-01-01', end: '2023-12-31' } } },
    [{ upstream: 'b', downstream: 'a' }, { upstream: 'c', downstream: 'b' }],
  );
  assert.deepEqual(catalogRecords(catalog)('id:a', 'a', 'First.\nSecond.'), {
    warnings: ['First.', 'Second.'],
    technicalNotes: 'Uses E89.',
    publishers,
    madeFrom: ['b'],
    geography: 'Ohio',
    years: '2012 to 2023',
    citation: 'Cite me.',
  });
});

test('D36 keeps source licenses, overflow credits, citations and scoped warnings visible', () => {
  const record = {
    publishers: [{ name: 'Office' }],
    citation: { text: 'Cite the office.' },
    cautions: [
      { summary: 'Publisher technical notes, part 1.', details: 'Method ' },
      { summary: 'Publisher technical notes, part 2.', details: 'notes.' },
      { summary: 'Source terms for publishers 1–2. Check each source before reuse.',
        details: 'Office — Credit required https://example.org/terms\nArchive — Ask first',
        evidence: [{ label: 'Archive', url: 'https://example.org/archive' }] },
    ],
  };
  const catalog = catalogWith(record);
  const discovery = catalog.extensions['urn:ddk:catalog:assembly'].projectExtensions[0]!.extensions['urn:ddk:publisher:discovery'];
  Object.assign(discovery, { defaults: { terms: [{ scope: 'data', label: 'Check before reusing.' }] } });
  const read = catalogRecords(catalog);
  const entry = read('id:a', 'a', 'Limited coverage.');
  assert.deepEqual(entry.warnings, ['Limited coverage.', 'Check before reusing.']);
  assert.equal(entry.technicalNotes, 'Method notes.');
  assert.equal(entry.citation, 'Cite the office.');
  assert.deepEqual(entry.publishers, [
    { name: 'Office', license: { name: 'Credit required', url: 'https://example.org/terms' } },
    { name: 'Archive', url: 'https://example.org/archive', license: { name: 'Ask first' } },
  ]);
  Object.assign(discovery.records[0]!, { terms: [
    { scope: 'data', label: 'Noncommercial only.' }, { scope: 'derivedView', label: 'Credit the compiler.' },
  ] });
  assert.deepEqual(read('id:a', 'a', '').warnings, ['Noncommercial only.']);
});

test('An older release keeps its analyst text apart, and never names the catalog makers as the publisher', () => {
  const catalog = catalogWith({ publishers: [{ name: 'Us', url: MAKER }, { name: 'State records' }], citation: { text: 'Old.' } });
  const record = catalogRecords(catalog)('id:a', 'a', 'Uses E89.');
  assert.deepEqual(record.warnings, []);
  assert.equal(record.technicalNotes, 'Uses E89.');
  assert.deepEqual(record.publishers, [{ name: 'State records' }]);
  assert.equal(record.citation, '');
  assert.deepEqual(catalogRecords({})('id:a', 'a', '').publishers, []);
});

test('A long note splits into sentences, but not inside a name', () => {
  assert.deepEqual(sentences('From the U.S. Census Bureau. Cites Purcell v. Gonzalez (549 U.S. 1). Use year_2020'), [
    'From the U.S. Census Bureau.',
    'Cites Purcell v. Gonzalez (549 U.S. 1).',
    'Use year_2020.',
  ]);
  assert.deepEqual(sentences(''), []);
});

test('CSV keeps commas, quotes, dates and empty values', () => {
  const rows = [{ a: 'x, "y"', b: null, c: 5n }, { a: '01001', b: new Date('2024-11-05'), c: 0 }];
  assert.equal(toCsv(['a', 'b', 'c'], rows), 'a,b,c\r\n"x, ""y""",,5\r\n01001,2024-11-05,0');
});

function renderTable(initialData: TableDetailResponse) {
  const page = React.createElement<{ initialData: TableDetailResponse }>(DataTablePage, { initialData });
  return renderToStaticMarkup(React.createElement(StaticRouter, { location: '/data' }, page));
}

function makeCatalog(datasets: CatalogDatasetMeta[]): DdkCatalogState {
  return { fetchedAt: 0, catalogVersion: 'test', activeReleaseId: 'test', releaseManifestUrl: '', datasets, tableMap: new Map() };
}

function makeDataset(fields: Partial<CatalogDatasetMeta> & { alias: string; name: string }): CatalogDatasetMeta {
  return {
    layer: 'answers', rows: 100, sizeBytes: 500, description: 'Election records by county.', columns: [], columnDetails: [],
    rowMeaning: 'One county.', warnings: [], technicalNotes: '', publishers: [], madeFrom: [], geography: '', years: '',
    citation: '', origin: 'publisher', files: [], url: null, subjects: [], ...fields,
  };
}

const endpoint = (dataset: string, ...fields: string[]) => ({
  dataset, paths: fields.map((field) => [{ field }]),
});

function catalogWithJoins(relationships?: unknown) {
  const record = catalogRecords({ relationships });
  return makeCatalog(['reports', 'places'].map((alias) => makeDataset({
    alias, name: alias === 'reports' ? 'Election reports' : 'County names',
    layer: 'answers', subjects: [], ...record(alias, alias, ''),
  })));
}

test('Table details preserve both sides of a conditional compound join without adding it to the static engine catalog', () => {
  const catalog = catalogWithJoins([{
    source: { ...endpoint('reports', 'origin', 'Year'), when: { field: 'is_statewide', equals: false } },
    target: endpoint('places', 'county_code', 'vintage'),
    cardinality: 'many_to_one', meaning: 'The county that sent the report.',
  }]);
  for (const [alias, other, direction] of [['reports', 'places', 'outgoing'], ['places', 'reports', 'incoming']] as const) {
    const detail = buildTableDetail(catalog, alias)!;
    assert.equal(detail.joins?.length, 1);
    const join = detail.joins![0]!;
    assert.equal(join.direction, direction);
    assert.equal(join.alias, other);
    assert.deepEqual(join.columns, alias === 'reports' ? ['origin', 'Year'] : ['county_code', 'vintage']);
    assert.deepEqual(join.otherColumns, alias === 'reports' ? ['county_code', 'vintage'] : ['origin', 'Year']);
    assert.equal(join.cardinality, alias === 'reports' ? 'many_to_one' : 'one_to_many');
    const html = renderTable(JSON.parse(JSON.stringify(detail)));
    assert.match(html, /Tables that join to this one/);
    assert.match(html, /The county that sent the report\./);
    assert.match(html, /is_statewide.*false/);
    assert.match(html, alias === 'reports' ? /origin.*county_code/ : /county_code.*origin/);
    const link = html.match(new RegExp(`<a [^>]*href="/data/${other}"[^>]*>[^<]+</a>`))?.[0];
    assert.ok(link && link.includes('min-h-[44px]'));
    assert.ok(link.includes(alias === 'reports' ? 'County names' : 'Election reports'));
  }
  const stripped = catalog.datasets.map((d) => ({ ...d, columnDetails: [], files: [], fileCount: d.files.length }));
  assert.doesNotMatch(JSON.stringify(stripped), /"joins"|The county that sent the report/);
  assert.doesNotMatch(JSON.stringify(buildDataLibrary(catalog)), /"joins"/);
});

test('External and missing join targets never link to a local table, even when aliases collide', () => {
  const source = endpoint('reports', 'code');
  const catalog = catalogWithJoins([
    { source, target: { ...endpoint('places', 'district_id'), catalog: 'district-guide' }, meaning: 'The district for this report.' },
    { source, target: { external: 'urn:ddk:catalog:postal-service', externalDataset: 'routes', externalKeyFields: ['zip3'] } },
    { source, target: { external: 'urn:ddk:catalog:state-archives' } },
    { source, target: endpoint('retired', 'old_code') },
  ]);
  const detail = buildTableDetail(catalog, 'reports')!;
  assert.equal(detail.joins?.length, 4);
  assert.deepEqual(buildTableDetail(catalog, 'places')!.joins, []);
  const html = renderTable(detail);
  assert.match(html, /District guide catalog/i);
  assert.match(html, /Postal service catalog/i);
  assert.match(html, /State archives catalog/i);
  assert.match(html, /does not list its columns/);
  assert.match(html, /zip3/);
  assert.match(html, /old_code/);
  assert.doesNotMatch(html, /urn:ddk|href="\/data\/(places|routes|retired)"/);
});

test('Older catalogs and malformed or mismatched paths do not invent joins or render an empty section', () => {
  const source = endpoint('reports', 'code');
  for (const bad of [undefined, null, {}, [], [
    null, {}, { source, target: { dataset: 'places', paths: [[{}]] } },
    { source, target: { ...endpoint('places', 'a'), catalog: {} } },
    { source, target: endpoint('places', 'a', 'b') },
    { source: { ...source, when: { field: 'state' } }, target: endpoint('places', 'a') },
  ]]) {
    const detail = buildTableDetail(catalogWithJoins(bad), 'reports')!;
    assert.deepEqual(detail.joins, []);
    assert.doesNotMatch(renderTable(detail), /Tables that join/);
  }
});

test('TABLE_EXTRA_WARNINGS does not duplicate warnings already present in catalog metadata', () => {
  const catalog = makeCatalog([
    makeDataset({
      alias: 'me-absentee-panel-cohorts',
      name: 'Maine absentee cohorts',
      warnings: ['Never add these counts to Maine’s official county absentee totals, because both track the same ballots.'],
    }),
    makeDataset({
      alias: 'federated-cisa-dotgov-coverage',
      name: 'Verified .gov domains',
      warnings: ['Counts registered .gov domains only and does not measure website security or official standing.'],
    }),
    makeDataset({
      alias: 'state-election-legislation',
      name: 'State election legislation',
      warnings: ['LegiScan and NCSL choose election bills with different rules.'],
    }),
  ]);
  assert.equal(buildTableDetail(catalog, 'me-absentee-panel-cohorts')!.warnings.length, 1);
  assert.equal(buildTableDetail(catalog, 'federated-cisa-dotgov-coverage')!.warnings.length, 1);
  // Existing LegiScan/NCSL note lacks proposed-vs-enacted separation, so the extra warning is appended.
  assert.equal(buildTableDetail(catalog, 'state-election-legislation')!.warnings.length, 2);
  assert.match(buildTableDetail(catalog, 'state-election-legislation')!.warnings[1]!, /Proposed bills and enacted laws stay strictly separate/);
});
