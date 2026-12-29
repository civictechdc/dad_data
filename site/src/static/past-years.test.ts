import assert from 'node:assert/strict';
import test from 'node:test';
import { gzipSync } from 'node:zlib';
import { createStaticTransport } from '../client/transport.js';
import { savedAnswer } from './files.js';
import { answerFrom, packYears, pastYearsFile, readPastYears } from './past-years.js';

const ANSWERS = new Map<number, Record<string, unknown>>([
  [2022, { year: 2022, name: 'Example', history: [1, 2], unusual: { total: 3 }, note: null }],
  [2016, { year: 2016, name: 'Example', history: [1, 2], note: undefined }],
]);
const packed = () => gzipSync(JSON.stringify(packYears(ANSWERS)));
const fileOf = (address: string) => {
  const url = new URL(address, 'http://localhost');
  return pastYearsFile(savedAnswer(url.pathname, url.searchParams)!);
};

test('Each year comes back exactly as it was saved, and repeated parts are kept once', async () => {
  const past = await readPastYears(new Uint8Array(packed()));
  assert.deepEqual(Object.keys(past.shared).sort(), ['history', 'name']);
  for (const [year, answer] of ANSWERS) {
    assert.deepEqual(answerFrom(past, { year: String(year) }), JSON.parse(JSON.stringify(answer)));
  }
  // A part that only one year has must not turn up in another.
  assert.equal('unusual' in answerFrom(past, { year: '2016' })!, false);
});

test('A year or measure that is not in the file gives no answer', () => {
  const past = packYears(ANSWERS);
  assert.equal(answerFrom(past, { year: '2018' }), null);
  assert.equal(answerFrom(past, { year: 'constructor' }), null);
  assert.equal(answerFrom(past, { year: '2016', measure: 'purge_rate' }), null);
});

test('A host that unpacks the file on the way is fine too', async () => {
  const bytes = new TextEncoder().encode(JSON.stringify(packYears(ANSWERS)));
  assert.equal(answerFrom(await readPastYears(bytes), { year: '2022' })?.name, 'Example');
});

test('Only a place in a given year has such a file', () => {
  assert.equal(fileOf('/api/places/county/1001?year=2016'), '/api/places/county/01001~past.json.gz');
  assert.equal(fileOf('/api/places/state/TX?year=2016'), '/api/places/state/tx~past.json.gz');
  assert.equal(fileOf('/api/places/county/01001'), null);
  assert.equal(fileOf('/api/places/states?year=2016'), null);
});

test('The site reads the file for a past year, and works the page out when the file is missing or broken', async () => {
  const asked: string[] = [];
  const get = (past: () => Response) =>
    createStaticTransport({
      fetchImpl: async (file) => {
        asked.push(String(file));
        return String(file).endsWith('.gz') ? past() : Response.json({ year: 2024, name: 'Example' });
      },
    });
  const address = '/api/places/county/48157?year=2016';
  assert.equal((await get(() => new Response(new Uint8Array(packed())))<{ year: number }>(address)).year, 2016);
  assert.deepEqual(asked, ['/api/places/county/48157.json', '/api/places/county/48157~past.json.gz']);
  // This test isn't a static build, so reaching the data engine shows as this error.
  const engine = /browser data engine/;
  await assert.rejects(get(() => new Response('', { status: 404 }))(address), engine);
  await assert.rejects(get(() => new Response(new Uint8Array([0x1f, 0x8b, 1, 2])))(address), engine);
  await assert.rejects(get(() => new Response(new Uint8Array(packed())))('/api/places/county/48157?year=2018'), engine);
});
