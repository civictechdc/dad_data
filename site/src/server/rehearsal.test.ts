import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { clearDdkCacheForTest, getDdkCatalog } from './ddk-client.js';
import { rehearsalFetch } from './rehearsal.js';

const SITE = 'https://dad.spicygov.ai';
const CATALOG = 'ddk-catalogs/eavs-clc';
const POINTER_URL = `${SITE}/${CATALOG}/current.json`;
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
  const read = async (url: string) => (await rehearsalFetch(dir, POINTER_URL, online)(url)).text();
  assert.equal(await read(POINTER_URL), '"new pointer"');
  assert.equal(await read(`${SITE}/data/a%20b.parquet`), '"new table"');
  assert.equal(await read(`${SITE}/data/unchanged.parquet`), `online ${SITE}/data/unchanged.parquet`);
  assert.equal(await read('https://example.org/data/a%20b.parquet'), 'online https://example.org/data/a%20b.parquet');
});

test('a folder without a release stops the tests', (t) => {
  assert.throws(() => rehearsalFetch(folder(t, {}), POINTER_URL, online), /no rehearsed release in .*publish\.py/);
});

test('nonexistent or non-directory DAD_REHEARSAL_DIR stops at startup', (t) => {
  const parent = mkdtempSync(path.join(tmpdir(), 'rehearsal-missing-'));
  t.after(() => rmSync(parent, { recursive: true, force: true }));
  const missingDir = path.join(parent, 'does-not-exist');
  assert.throws(() => rehearsalFetch(missingDir, POINTER_URL, online), /no rehearsed release in .*publish\.py/);

  const regularFile = path.join(parent, 'not-a-dir');
  writeFileSync(regularFile, 'plain file');
  assert.throws(() => rehearsalFetch(regularFile, POINTER_URL, online), /no rehearsed release in .*publish\.py/);
  assert.throws(() => rehearsalFetch('   ', POINTER_URL, online), /no rehearsed release in .*publish\.py/);
});

test('directory at current.json stops at startup and directory URLs do not crash with EISDIR', async (t) => {
  const dirWithDirPointer = folder(t, {});
  mkdirSync(path.join(dirWithDirPointer, CATALOG, 'current.json'), { recursive: true });
  assert.throws(() => rehearsalFetch(dirWithDirPointer, POINTER_URL, online), /no rehearsed release in .*publish\.py/);

  const validDir = folder(t, { [`${CATALOG}/current.json`]: 'new pointer' });
  const fetchFn = rehearsalFetch(validDir, POINTER_URL, online);
  assert.equal(await (await fetchFn(`${SITE}/`)).text(), `online ${SITE}/`);
  assert.equal(await (await fetchFn(`${SITE}/${CATALOG}`)).text(), `online ${SITE}/${CATALOG}`);
  assert.equal(await (await fetchFn(`${SITE}/${CATALOG}/`)).text(), `online ${SITE}/${CATALOG}/`);
});

test('path traversal, encoded slashes, backslashes, NUL bytes, query strings, and bad percent-encoding fail closed', async (t) => {
  const sandbox = mkdtempSync(path.join(tmpdir(), 'rehearsal-sec-'));
  t.after(() => rmSync(sandbox, { recursive: true, force: true }));
  writeFileSync(path.join(sandbox, 'secret.txt'), 'TOP-SECRET');

  const dir = path.join(sandbox, 'nested', 'rehearsal');
  mkdirSync(path.join(dir, CATALOG), { recursive: true });
  writeFileSync(path.join(dir, CATALOG, 'current.json'), '"pointer"');

  let onlineCalls = 0;
  const guardedOnline = (async (input: string) => {
    onlineCalls += 1;
    return new Response(`online ${input}`);
  }) as typeof fetch;

  const fetchFn = rehearsalFetch(dir, POINTER_URL, guardedOnline);
  const forbiddenUrls = [
    `${SITE}/%2e%2e%2f%2e%2e%2fsecret.txt`,
    `${SITE}/..%2f..%2fsecret.txt`,
    `${SITE}/%2e%2e/secret.txt`,
    `${SITE}/data/../secret.txt`,
    `${SITE}/%2e/current.json`,
    `${SITE}/data/./current.json`,
    `${SITE}/data/%5csecret.txt`,
    `${SITE}/data\\secret.txt`,
    `${SITE}/data/a%00b.parquet`,
    `${SITE}/%E0%A4%A`,
    `${SITE}/${CATALOG}/current.json?cachebust=1`,
    'not-a-valid-url',
  ];
  for (const url of forbiddenUrls) {
    await assert.rejects(() => fetchFn(url), /Refusing|Invalid rehearsal URL/, url);
  }
  assert.equal(onlineCalls, 0);
});

test('symlinks escaping DAD_REHEARSAL_DIR fail closed on pointer, data files, parent dirs, and dangling links', async (t) => {
  const outside = mkdtempSync(path.join(tmpdir(), 'rehearsal-outside-'));
  t.after(() => rmSync(outside, { recursive: true, force: true }));
  const outsideSecret = path.join(outside, 'secret.txt');
  writeFileSync(outsideSecret, 'TOP-SECRET-OUTSIDE');
  const outsideDir = path.join(outside, 'outside-data');
  mkdirSync(outsideDir);
  writeFileSync(path.join(outsideDir, 'leak.parquet'), 'OUTSIDE-PARQUET');

  // 1. Symlink on current.json pointer escaping root fails at startup.
  const symlinkPointerDir = folder(t, {});
  mkdirSync(path.join(symlinkPointerDir, CATALOG), { recursive: true });
  symlinkSync(outsideSecret, path.join(symlinkPointerDir, CATALOG, 'current.json'));
  assert.throws(() => rehearsalFetch(symlinkPointerDir, POINTER_URL, online), /Refusing/);

  // 2. Symlinked parent directory for current.json escaping root fails at startup.
  const symlinkPointerParentDir = folder(t, {});
  mkdirSync(path.join(symlinkPointerParentDir, 'ddk-catalogs'), { recursive: true });
  writeFileSync(path.join(outsideDir, 'current.json'), '"evil pointer"');
  symlinkSync(outsideDir, path.join(symlinkPointerParentDir, CATALOG));
  assert.throws(() => rehearsalFetch(symlinkPointerParentDir, POINTER_URL, online), /Refusing/);

  // 3. Symlink on fetched data file, symlinked parent directory, and dangling symlink all fail closed.
  const dir = folder(t, { [`${CATALOG}/current.json`]: 'new pointer' });
  mkdirSync(path.join(dir, 'data'), { recursive: true });
  symlinkSync(outsideSecret, path.join(dir, 'data', 'escape.parquet'));
  symlinkSync(path.join(outside, 'does-not-exist.parquet'), path.join(dir, 'data', 'dangling.parquet'));
  symlinkSync(outsideDir, path.join(dir, 'escaped-dir'));

  let onlineCalls = 0;
  const guardedOnline = (async (input: string) => {
    onlineCalls += 1;
    return new Response(`online ${input}`);
  }) as typeof fetch;

  const fetchFn = rehearsalFetch(dir, POINTER_URL, guardedOnline);
  await assert.rejects(() => fetchFn(`${SITE}/data/escape.parquet`), /Refusing/);
  await assert.rejects(() => fetchFn(`${SITE}/data/dangling.parquet`), /Refusing/);
  await assert.rejects(() => fetchFn(`${SITE}/escaped-dir/leak.parquet`), /Refusing/);
  await assert.rejects(() => fetchFn(`${SITE}/escaped-dir/missing.parquet`), /Refusing/);
  assert.equal(onlineCalls, 0);
});

test('aborted signal stops before reading disk or calling online', async (t) => {
  const dir = folder(t, { [`${CATALOG}/current.json`]: 'new pointer' });
  let onlineCalls = 0;
  const guardedOnline = (async (input: string) => {
    onlineCalls += 1;
    return new Response(`online ${input}`);
  }) as typeof fetch;
  const fetchFn = rehearsalFetch(dir, POINTER_URL, guardedOnline);
  const controller = new AbortController();
  controller.abort(new Error('cancelled'));
  await assert.rejects(() => fetchFn(POINTER_URL, { signal: controller.signal }), /cancelled/);
  assert.equal(onlineCalls, 0);
});

test('DAD_REHEARSAL_DIR makes the site read the rehearsed release', async (t) => {
  const release = `${CATALOG}/releases/next`;
  const prior = process.env.DAD_REHEARSAL_DIR;
  process.env.DAD_REHEARSAL_DIR = folder(t, {
    [`${CATALOG}/current.json`]: { release_manifest: { remote_key: `${release}/manifest.json` } },
    [`${release}/manifest.json`]: { release_id: 'next', logical_tables: [{ table_name: 'mart', members: [{ url: `${SITE}/data/mart.parquet` }] }] },
    [`${release}/catalog.ddk.json`]: { datasets: [] },
  });
  t.after(() => {
    if (prior === undefined) delete process.env.DAD_REHEARSAL_DIR;
    else process.env.DAD_REHEARSAL_DIR = prior;
    clearDdkCacheForTest();
  });
  clearDdkCacheForTest();
  const catalog = await getDdkCatalog();
  assert.equal(catalog.activeReleaseId, 'next');
  assert.deepEqual([...catalog.tableMap.keys()], ['mart']);
});
