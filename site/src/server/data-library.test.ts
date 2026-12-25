import assert from 'node:assert/strict';
import { test } from 'node:test';
import { toCsv } from '../client/parquet.js';
import { catalogRecords } from './catalog.js';
import { sentences } from './data-library.js';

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
