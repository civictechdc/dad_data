import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { clearDdkCacheForTest, getDdkCatalog } from './ddk-client.js';
import { rehearsalFetch } from './rehearsal.js';

const SITE = 'https://dad.spicygov.ai';
const CATALOG = 'ddk-catalogs/eavs-clc';
const online = (async (input: string) => new Response(`online ${input}`)) as typeof fetch;

/** A folder as `publish.py` leaves it: each file under its public address, and only the new ones. */
function folder(t: test.TestContext, files: Record<string, unknown>): string {
  const dir = mkdtempSync(path.join(tmpdir(), 'rehearsal-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  for (const [name, body] of Object.entries(files)) {
    mkdirSync(path.dirname(path.join(dir, name)), { recursive: true });
    writeFileSync(path.join(dir, name), JSON.stringify(body));
  }
  return dir;
}

test('a rehearsed file stands in for the public one, and the rest comes from online', async (t) => {
  const dir = folder(t, { [`${CATALOG}/current.json`]: 'new pointer', 'data/a b.parquet': 'new table' });
  const read = async (url: string) => (await rehearsalFetch(dir, `${SITE}/${CATALOG}/current.json`, online)(url)).text();
  assert.equal(await read(`${SITE}/${CATALOG}/current.json`), '"new pointer"');
  assert.equal(await read(`${SITE}/data/a%20b.parquet`), '"new table"');
  assert.equal(await read(`${SITE}/data/unchanged.parquet`), `online ${SITE}/data/unchanged.parquet`);
  assert.equal(await read('https://example.org/data/a%20b.parquet'), 'online https://example.org/data/a%20b.parquet');
});

test('a folder without a release stops the tests', (t) => {
  assert.throws(() => rehearsalFetch(folder(t, {}), `${SITE}/${CATALOG}/current.json`, online), /no rehearsed release in .*publish\.py/);
});

test('DAD_REHEARSAL_DIR makes the site read the rehearsed release', async (t) => {
  const release = `${CATALOG}/releases/next`;
  process.env.DAD_REHEARSAL_DIR = folder(t, {
    [`${CATALOG}/current.json`]: { release_manifest: { remote_key: `${release}/manifest.json` } },
    [`${release}/manifest.json`]: { release_id: 'next', logical_tables: [{ table_name: 'mart', members: [{ url: `${SITE}/data/mart.parquet` }] }] },
    [`${release}/catalog.ddk.json`]: { datasets: [] },
  });
  t.after(() => {
    delete process.env.DAD_REHEARSAL_DIR;
    clearDdkCacheForTest();
  });
  clearDdkCacheForTest();
  const catalog = await getDdkCatalog();
  assert.equal(catalog.activeReleaseId, 'next');
  assert.deepEqual([...catalog.tableMap.keys()], ['mart']);
});
