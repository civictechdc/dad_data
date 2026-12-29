import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdir, mkdtemp, readdir, readFile, rm, symlink, utimes, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import {
  clearDdkCacheForTest,
  configureDdkClientForTest,
  getDdkCatalog,
  loadedTables,
  loadOptionalParquetTable,
  loadParquetTable,
  validateParquetColumns,
} from './ddk-client.js';
import { createDiskParquetCache, verifySha256Hex } from './parquet-disk-cache.js';

// Generated via pyarrow: columns Year (int64), question (string), State_Abbr (string), value (int64)
// Rows: (2022, 'mail_ret', 'OH', 10), (2024, 'mail_ret', 'PA', 20), (2024, 'turnout_tot', 'MI', 30)
const SAMPLE_PARQUET_B64 =
  'UEFSMRUEFSAVJEwVBBUAEgAAEDzmBwAAAAAAAOgHAAAAAAAAFQYVChUKXBUGFQAVBhUQFQQVABIcGAjoBwAAAAAAABgI5gcAAAAAAAAWACgI6AcAAAAAAAAYCOYHAAAAAAAAEREAAAAGAQEDBhUEFTYVOkwVBBUAEgAAG2gIAAAAbWFpbF9yZXQLAAAAdHVybm91dF90b3QVBhUKFQpcFQYVABUGFRAVBBUAEhw2ACgLdHVybm91dF90b3QYCG1haWxfcmV0EREAAAAGAQEDBBUEFSQVKEwVBhUAEgAAEkQCAAAAT0gCAAAAUEECAAAATUkVBhUMFQxcFQYVABUGFRAVBBUAEhw2ACgCUEEYAk1JEREAAAAGAQIDJAAVBBUwFS5MFQYVABIAABgECgAJATwUAAAAAAAAAB4AAAAAAAAAFQYVDBUMXBUGFQAVBhUQFQQVABIcGAgeAAAAAAAAABgICgAAAAAAAAAWACgIHgAAAAAAAAAYCAoAAAAAAAAAEREAAAAGAQIDJAAVBBlcNQAYBnNjaGVtYRUIABUEJQIYBFllYXIAFQwlAhgIcXVlc3Rpb24lAEwcAAAAFQwlAhgKU3RhdGVfQWJiciUATBwAAAAVBCUCGAV2YWx1ZQAWBhkcGUwmABwVBBk1AAYQGRgEWWVhchUCFgYWzgEW0gEmSCYIHBgI6AcAAAAAAAAYCOYHAAAAAAAAFgAoCOgHAAAAAAAAGAjmBwAAAAAAABERABksFQQVABUCABUAFRAVAgA8KQYZJgAGAAAAJgAcFQwZNQAGEBkYCHF1ZXN0aW9uFQIWBhbCARbGASawAibaARw2ACgLdHVybm91dF90b3QYCG1haWxfcmV0EREAGSwVBBUAFQIAFQAVEBUCADwWNhkGGSYABgAAACYAHBUMGTUABhAZGApTdGF0ZV9BYmJyFQIWBhaUARaYASbkAyagAxw2ACgCUEEYAk1JEREAGSwVBBUAFQIAFQAVEBUCADwWDBkGGSYABgAAACYAHBUEGTUABhAZGAV2YWx1ZRUCFgYW4AEW3gEmggUmuAQcGAgeAAAAAAAAABgICgAAAAAAAAAWACgIHgAAAAAAAAAYCAoAAAAAAAAAEREAGSwVBBUAFQIAFQAVEBUCADwpBhkmAAYAAAAWhAYWBiYIFo4GABkcGAxBUlJPVzpzY2hlbWEYgAMvLy8vL3hnQkFBQVFBQUFBQUFBS0FBd0FCZ0FGQUFnQUNnQUFBQUFCQkFBTUFBQUFDQUFJQUFBQUJBQUlBQUFBQkFBQUFBUUFBQUNzQUFBQWFBQUFBRGdBQUFBRUFBQUFkUC8vL3dBQUFRSVFBQUFBR0FBQUFBUUFBQUFBQUFBQUJRQUFBSFpoYkhWbEFBQUFaUC8vL3dBQUFBRkFBQUFBcFAvLy93QUFBUVVRQUFBQUhBQUFBQVFBQUFBQUFBQUFDZ0FBQUZOMFlYUmxYMEZpWW5JQUFOVC8vLy9RLy8vL0FBQUJCUkFBQUFBZ0FBQUFCQUFBQUFBQUFBQUlBQUFBY1hWbGMzUnBiMjRBQUFBQUJBQUVBQVFBQUFBUUFCUUFDQUFHQUFjQURBQUFBQkFBRUFBQUFBQUFBUUlRQUFBQUlBQUFBQVFBQUFBQUFBQUFCQUFBQUZsbFlYSUFBQUFBQ0FBTUFBZ0FCd0FJQUFBQUFBQUFBVUFBQUFBQUFBQUEAGCBwYXJxdWV0LWNwcC1hcnJvdyB2ZXJzaW9uIDI3LjAuMBlMHAAAHAAAHAAAHAAAAKoDAABQQVIx';

function sampleParquetBytes(): ArrayBuffer {
  const buf = Buffer.from(SAMPLE_PARQUET_B64, 'base64');
  return buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength);
}

function makeManifest(releaseId: string, tables: Array<{ table_name: string; members: Array<Record<string, unknown>> }>) {
  return { release_id: releaseId, logical_tables: tables };
}

function makeFetchRouter(options: {
  releaseId?: () => string;
  tables?: () => Array<{ table_name: string; members: Array<Record<string, unknown>> }>;
  onRequest?: (url: string, attempt: number) => Response | Promise<Response> | Error | null;
}) {
  const counts = new Map<string, number>();
  return async (input: string | URL | Request) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
    const attempt = (counts.get(url) ?? 0) + 1;
    counts.set(url, attempt);
    const override = options.onRequest?.(url, attempt);
    if (override instanceof Error) throw override;
    if (override) return override;
    const rel = options.releaseId?.() ?? 'release-aaa111';
    if (url.includes('current.json')) {
      return new Response(JSON.stringify({ release_manifest: { remote_key: `https://example.invalid/${rel}/manifest.json` } }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    if (url.endsWith('/catalog.ddk.json')) {
      return new Response(JSON.stringify({ datasets: [], extensions: {} }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    if (url.endsWith('/manifest.json')) {
      const tables = options.tables?.() ?? [
        {
          table_name: 'sample-metrics',
          members: [{ url: `https://example.invalid/${rel}/sample.parquet`, row_count: 3, size_bytes: 500 }],
        },
        {
          table_name: 'multi-shard-table',
          members: [
            { url: `https://example.invalid/${rel}/shard-0.parquet`, row_count: 10, size_bytes: 100 },
            { url: `https://example.invalid/${rel}/shard-1.parquet`, row_count: 10, size_bytes: 100 },
          ],
        },
      ];
      return new Response(JSON.stringify(makeManifest(rel, tables)), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    if (url.endsWith('.parquet')) {
      return new Response(sampleParquetBytes(), {
        status: 200,
        headers: { 'Content-Type': 'application/octet-stream' },
      });
    }
    throw new Error(`Unexpected mocked fetch URL: ${url}`);
  };
}

test('validateParquetColumns fails closed when a required column is missing', () => {
  assert.throws(
    () => validateParquetColumns('mart-9-vcu-jurisdictions', ['Year', 'State_Abbr'], ['Year', 'nonexistent_col']),
    (err: unknown) =>
      err instanceof Error &&
      err.message.includes('mart-9-vcu-jurisdictions') &&
      err.message.includes('nonexistent_col'),
  );
});

test('validateParquetColumns allows missing columns explicitly marked optional and returns present projection', () => {
  const cols = validateParquetColumns(
    'mart-9-vcu-jurisdictions',
    ['Year', 'State_Abbr'],
    ['Year', 'optional_future_col'],
    { optionalColumns: ['optional_future_col'] },
  );
  assert.deepEqual(cols, ['Year']);
});

test('loadOptionalParquetTable returns [] cleanly when table is absent from manifest', async (t) => {
  const originalFetch = globalThis.fetch;
  t.after(() => {
    globalThis.fetch = originalFetch;
    clearDdkCacheForTest();
  });
  clearDdkCacheForTest();
  const fetchedUrls: string[] = [];
  const router = makeFetchRouter({
    onRequest: (url) => {
      fetchedUrls.push(url);
      return null;
    },
  });
  globalThis.fetch = router as typeof fetch;

  const rows = await loadOptionalParquetTable('state-rates', ['Year', 'State_Abbr']);
  assert.deepEqual(rows, []);
  assert.equal(fetchedUrls.some((u) => u.endsWith('.parquet')), false, 'must not fetch absent optional table');
});

test('loadParquetTable and loadOptionalParquetTable fail closed on missing columns (mocked)', async (t) => {
  const originalFetch = globalThis.fetch;
  t.after(() => {
    globalThis.fetch = originalFetch;
    clearDdkCacheForTest();
  });
  clearDdkCacheForTest();
  globalThis.fetch = makeFetchRouter({}) as typeof fetch;

  await assert.rejects(
    () => loadParquetTable('sample-metrics', ['State_Abbr', 'definitely_missing_column_xyz']),
    (err: unknown) =>
      err instanceof Error &&
      err.message.includes('sample-metrics') &&
      err.message.includes('definitely_missing_column_xyz'),
  );

  await assert.rejects(
    () => loadOptionalParquetTable('sample-metrics', ['State_Abbr', 'another_missing_column_xyz']),
    (err: unknown) =>
      err instanceof Error &&
      err.message.includes('sample-metrics') &&
      err.message.includes('another_missing_column_xyz'),
  );

  const rows = await loadParquetTable('sample-metrics', ['State_Abbr', 'optional_missing_xyz'], {
    optionalColumns: ['optional_missing_xyz'],
  });
  assert.equal(rows.length, 3);
  assert.ok('State_Abbr' in rows[0]!);
});

test('retries TypeError, DOMException TimeoutError, AbortError, 408, 429 Retry-After, and 503; does not retry 404', async (t) => {
  const originalFetch = globalThis.fetch;
  t.after(() => {
    globalThis.fetch = originalFetch;
    clearDdkCacheForTest();
  });

  // 1) TimeoutError + 429 Retry-After: 0
  clearDdkCacheForTest();
  const seq1: Array<Error | Response> = [
    new DOMException('timed out', 'TimeoutError'),
    new Response('', { status: 429, headers: { 'Retry-After': '0' } }),
  ];
  let pointerAttempts = 0;
  globalThis.fetch = makeFetchRouter({
    onRequest: (url) => {
      if (url.includes('current.json')) {
        pointerAttempts += 1;
        return seq1.shift() ?? null;
      }
      return null;
    },
  }) as typeof fetch;
  assert.equal((await getDdkCatalog()).activeReleaseId, 'release-aaa111');
  assert.equal(pointerAttempts, 3);

  // 2) AbortError + 408 Request Timeout
  clearDdkCacheForTest();
  const seq2: Array<Error | Response> = [
    new DOMException('aborted', 'AbortError'),
    new Response('', { status: 408 }),
  ];
  pointerAttempts = 0;
  globalThis.fetch = makeFetchRouter({
    onRequest: (url) => {
      if (url.includes('current.json')) {
        pointerAttempts += 1;
        return seq2.shift() ?? null;
      }
      return null;
    },
  }) as typeof fetch;
  assert.equal((await getDdkCatalog()).activeReleaseId, 'release-aaa111');
  assert.equal(pointerAttempts, 3);

  // 3) TypeError + 503 Service Unavailable
  clearDdkCacheForTest();
  const seq3: Array<Error | Response> = [
    new TypeError('terminated'),
    new Response('', { status: 503 }),
  ];
  pointerAttempts = 0;
  globalThis.fetch = makeFetchRouter({
    onRequest: (url) => {
      if (url.includes('current.json')) {
        pointerAttempts += 1;
        return seq3.shift() ?? null;
      }
      return null;
    },
  }) as typeof fetch;
  assert.equal((await getDdkCatalog()).activeReleaseId, 'release-aaa111');
  assert.equal(pointerAttempts, 3);

  // 4) 404 fails immediately on attempt 1
  clearDdkCacheForTest();
  pointerAttempts = 0;
  globalThis.fetch = (async () => {
    pointerAttempts += 1;
    return new Response('', { status: 404 });
  }) as typeof fetch;
  await assert.rejects(getDdkCatalog(), /HTTP 404/);
  assert.equal(pointerAttempts, 1);
});

test('filters options.year and options.questions before projecting safeColumns', async (t) => {
  const originalFetch = globalThis.fetch;
  t.after(() => {
    globalThis.fetch = originalFetch;
    clearDdkCacheForTest();
  });
  clearDdkCacheForTest();
  globalThis.fetch = makeFetchRouter({}) as typeof fetch;

  const rows = await loadParquetTable('sample-metrics', ['State_Abbr', 'value'], {
    year: 2024,
    questions: ['mail_ret'],
  });
  assert.deepEqual(rows, [{ State_Abbr: 'PA', value: 20 }]);
  assert.deepEqual(Object.keys(rows[0]!).sort(), ['State_Abbr', 'value']);
});

test('options.only keeps the rows that pass its test, which can look at columns that nobody asked for', async (t) => {
  const originalFetch = globalThis.fetch;
  t.after(() => {
    globalThis.fetch = originalFetch;
    clearDdkCacheForTest();
  });
  clearDdkCacheForTest();
  globalThis.fetch = makeFetchRouter({}) as typeof fetch;

  const read = (name: string, needs: string[], keeps: (r: Record<string, unknown>) => boolean) => loadParquetTable('sample-metrics', ['State_Abbr'], { only: { name, needs, keeps } });
  assert.deepEqual(await read('all', ['value'], (r) => Number(r.value) > 0), [{ State_Abbr: 'OH' }, { State_Abbr: 'PA' }, { State_Abbr: 'MI' }]);
  // Its name keeps it apart from the read before.
  assert.deepEqual(await read('none', ['value'], () => false), []);
  await assert.rejects(read('newer', ['newer_column'], () => true), /missing filter column\(s\) "newer_column"/);
});

test('namespaces tableCache by activeReleaseId, invalidates on rotation, and serves stale-while-error', async (t) => {
  const originalFetch = globalThis.fetch;
  const realDateNow = Date.now;
  let fakeNow = realDateNow();
  Date.now = () => fakeNow;
  t.after(() => {
    Date.now = realDateNow;
    globalThis.fetch = originalFetch;
    clearDdkCacheForTest();
  });
  clearDdkCacheForTest();

  let currentRelease = 'release-v1';
  let failParquet = false;
  let failCurrent = false;
  let parquetFetches = 0;
  globalThis.fetch = makeFetchRouter({
    releaseId: () => currentRelease,
    onRequest: (url) => {
      if (url.includes('current.json') && failCurrent) return new Response('', { status: 404 });
      if (url.endsWith('.parquet')) {
        parquetFetches += 1;
        if (failParquet) return new Response('', { status: 404 });
      }
      return null;
    },
  }) as typeof fetch;

  const r1 = await loadParquetTable('sample-metrics', ['State_Abbr', 'value']);
  assert.equal(r1.length, 3);
  assert.equal(parquetFetches, 1);
  assert.equal(loadedTables().length, 1);

  // Expire TTL and fail refresh -> stale-while-error returns cached rows for same release and catalog
  fakeNow += 2 * 60 * 60 * 1000;
  failCurrent = true;
  failParquet = true;
  const staleCatalog = await getDdkCatalog();
  assert.equal(staleCatalog.activeReleaseId, 'release-v1');
  const staleRows = await loadParquetTable('sample-metrics', ['State_Abbr', 'value']);
  assert.equal(staleRows.length, 3);

  // Rotate release -> cache invalidated and refetched cleanly
  fakeNow += 2 * 60 * 60 * 1000;
  failCurrent = false;
  failParquet = false;
  currentRelease = 'release-v2';
  const rotatedCatalog = await getDdkCatalog();
  assert.equal(rotatedCatalog.activeReleaseId, 'release-v2');
  assert.equal(loadedTables().length, 0, 'release rotation must evict stale release table cache');
  const r2 = await loadParquetTable('sample-metrics', ['State_Abbr', 'value']);
  assert.equal(r2.length, 3);
  assert.equal(parquetFetches, 3);
});

test('throws explicitly when attempting to load a multi-shard table', async (t) => {
  const originalFetch = globalThis.fetch;
  t.after(() => {
    globalThis.fetch = originalFetch;
    clearDdkCacheForTest();
  });
  clearDdkCacheForTest();
  globalThis.fetch = makeFetchRouter({}) as typeof fetch;

  const catalog = await getDdkCatalog();
  assert.ok(catalog.tableMap.has('multi-shard-table'));
  await assert.rejects(
    () => loadParquetTable('multi-shard-table', ['State_Abbr']),
    /2 Parquet shards; multi-shard loading is not supported/,
  );
});

function sha256Hex(bytes: ArrayBuffer): string {
  return createHash('sha256').update(Buffer.from(bytes)).digest('hex');
}

async function listAllFiles(dir: string): Promise<string[]> {
  const out: string[] = [];
  const entries = await readdir(dir, { withFileTypes: true }).catch(() => []);
  for (const entry of entries) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      out.push(...(await listAllFiles(full)));
    } else {
      out.push(full);
    }
  }
  return out;
}

test('sedi8dd-xy8s: disk cache is disabled by default and writes nothing when unset', async (t) => {
  const savedEnv = process.env.DAD_PARQUET_CACHE_DIR;
  delete process.env.DAD_PARQUET_CACHE_DIR;
  const cacheDir = await mkdtemp(path.join(os.tmpdir(), 'dad-parquet-disabled-'));
  t.after(async () => {
    if (savedEnv !== undefined) process.env.DAD_PARQUET_CACHE_DIR = savedEnv;
    else delete process.env.DAD_PARQUET_CACHE_DIR;
    clearDdkCacheForTest();
    await rm(cacheDir, { recursive: true, force: true });
  });
  clearDdkCacheForTest();
  const sample = sampleParquetBytes();
  const digest = sha256Hex(sample);
  configureDdkClientForTest({
    fetchFn: makeFetchRouter({
      tables: () => [
        {
          table_name: 'sample-metrics',
          members: [{ url: 'https://example.invalid/release-aaa111/sample.parquet', row_count: 3, size_bytes: sample.byteLength, sha256: digest }],
        },
      ],
    }) as typeof fetch,
    retryWaitsMs: [0],
  });

  const rows = await loadParquetTable('sample-metrics', ['State_Abbr', 'value']);
  assert.equal(rows.length, 3);
  assert.deepEqual(await listAllFiles(cacheDir), []);

  // Even when disk cache is disabled, manifest SHA-256 mismatch still fails closed
  clearDdkCacheForTest();
  configureDdkClientForTest({
    fetchFn: makeFetchRouter({
      tables: () => [
        {
          table_name: 'sample-metrics',
          members: [{ url: 'https://example.invalid/release-aaa111/sample.parquet', row_count: 3, size_bytes: sample.byteLength, sha256: 'f'.repeat(64) }],
        },
      ],
    }) as typeof fetch,
    retryWaitsMs: [0],
  });
  await assert.rejects(() => loadParquetTable('sample-metrics', ['State_Abbr']), /SHA-256 digest mismatch/);

  // Enabling DAD_PARQUET_CACHE_DIR activates disk caching end-to-end across in-memory resets
  process.env.DAD_PARQUET_CACHE_DIR = cacheDir;
  let envFetches = 0;
  const envFetch = makeFetchRouter({
    tables: () => [
      {
        table_name: 'sample-metrics',
        members: [{ url: 'https://example.invalid/release-aaa111/sample.parquet', row_count: 3, size_bytes: sample.byteLength, sha256: digest }],
      },
    ],
    onRequest: (url) => {
      if (url.endsWith('.parquet')) envFetches += 1;
      return null;
    },
  }) as typeof fetch;
  clearDdkCacheForTest();
  configureDdkClientForTest({ fetchFn: envFetch, retryWaitsMs: [0] });
  assert.equal((await loadParquetTable('sample-metrics', ['State_Abbr'])).length, 3);
  assert.equal(envFetches, 1);
  clearDdkCacheForTest();
  configureDdkClientForTest({ fetchFn: envFetch, retryWaitsMs: [0] });
  assert.equal((await loadParquetTable('sample-metrics', ['State_Abbr'])).length, 3);
  assert.equal(envFetches, 1);
});

test('sedi8dd-xy8s: content-addressed disk cache serves hits, recovers from corruption, rejects bad network digests, skips absent sha256, and blocks traversal', async (t) => {
  const cacheDir = await mkdtemp(path.join(os.tmpdir(), 'dad-parquet-cache-'));
  const outsideDir = await mkdtemp(path.join(os.tmpdir(), 'dad-parquet-outside-'));
  t.after(async () => {
    clearDdkCacheForTest();
    await rm(cacheDir, { recursive: true, force: true });
    await rm(outsideDir, { recursive: true, force: true });
  });

  const sample = sampleParquetBytes();
  const digest = sha256Hex(sample);
  assert.equal(verifySha256Hex(sample, digest), true);
  assert.equal(verifySha256Hex(sample, digest.toUpperCase()), true);
  assert.equal(verifySha256Hex(sample, 'not-a-hex-digest'), false);

  const diskCache = createDiskParquetCache(cacheDir);
  let parquetFetches = 0;
  const makeConfiguredFetch = (releaseId: string, memberSha: string | null) =>
    makeFetchRouter({
      releaseId: () => releaseId,
      tables: () => [
        {
          table_name: 'sample-metrics',
          members: [
            {
              url: `https://example.invalid/${releaseId}/sample.parquet`,
              row_count: 3,
              size_bytes: sample.byteLength,
              ...(memberSha ? { sha256: memberSha } : {}),
            },
          ],
        },
      ],
      onRequest: (url) => {
        if (url.endsWith('.parquet')) parquetFetches += 1;
        return null;
      },
    }) as typeof fetch;

  // 1) Cache miss writes content-addressed file atomically
  clearDdkCacheForTest();
  configureDdkClientForTest({ fetchFn: makeConfiguredFetch('rel-1', digest), diskCache, retryWaitsMs: [0] });
  const r1 = await loadParquetTable('sample-metrics', ['State_Abbr', 'value']);
  assert.equal(r1.length, 3);
  assert.equal(parquetFetches, 1);
  const expectedPath = path.join(cacheDir, 'rel-1', `${digest}.parquet`);
  assert.equal((await readFile(expectedPath)).byteLength, sample.byteLength);

  // 2) After clearing in-memory caches, disk cache hit performs ZERO parquet fetches
  clearDdkCacheForTest();
  configureDdkClientForTest({ fetchFn: makeConfiguredFetch('rel-1', digest), diskCache, retryWaitsMs: [0] });
  const r2 = await loadParquetTable('sample-metrics', ['State_Abbr', 'value']);
  assert.deepEqual(r2, r1);
  assert.equal(parquetFetches, 1);

  // 3) Tampered cached file fails closed, gets unlinked, refetches fresh bytes, and repopulates valid cache
  await writeFile(expectedPath, Buffer.from('corrupted-bytes'));
  clearDdkCacheForTest();
  configureDdkClientForTest({ fetchFn: makeConfiguredFetch('rel-1', digest), diskCache, retryWaitsMs: [0] });
  const r3 = await loadParquetTable('sample-metrics', ['State_Abbr', 'value']);
  assert.deepEqual(r3, r1);
  assert.equal(parquetFetches, 2);
  const reloaded = await readFile(expectedPath);
  assert.equal(
    sha256Hex(reloaded.buffer.slice(reloaded.byteOffset, reloaded.byteOffset + reloaded.byteLength) as ArrayBuffer),
    digest,
  );

  // 4) Bad manifest sha256 on downloaded payload throws explicitly and writes zero cache files
  const badDigest = '0'.repeat(64);
  clearDdkCacheForTest();
  configureDdkClientForTest({ fetchFn: makeConfiguredFetch('rel-bad', badDigest), diskCache, retryWaitsMs: [0] });
  await assert.rejects(() => loadParquetTable('sample-metrics', ['State_Abbr']), /SHA-256 digest mismatch/);
  assert.equal((await listAllFiles(cacheDir)).some((p) => p.includes('rel-bad')), false);

  // 5) Absent sha256 in manifest never writes to disk cache
  clearDdkCacheForTest();
  configureDdkClientForTest({ fetchFn: makeConfiguredFetch('rel-nosha', null), diskCache, retryWaitsMs: [0] });
  const rNoSha = await loadParquetTable('sample-metrics', ['State_Abbr']);
  assert.equal(rNoSha.length, 3);
  assert.equal((await listAllFiles(cacheDir)).some((p) => p.includes('rel-nosha')), false);

  // 6) Path traversal releaseId and malformed sha256 fail closed without touching outside cacheDir
  await diskCache.put('../../escape', digest, sample);
  assert.equal(await diskCache.get('../../escape', digest), null);
  await diskCache.put('rel-ok', 'bad-sha', sample);
  assert.equal(await diskCache.get('rel-ok', 'bad-sha'), null);
  assert.deepEqual(await listAllFiles(outsideDir), []);
  assert.equal((await listAllFiles(cacheDir)).some((p) => p.includes('escape')), false);
});

test('sedi8dd-xy8s: concurrent loadParquetTable calls for different projections deduplicate into one parquet download', async (t) => {
  t.after(() => {
    clearDdkCacheForTest();
  });
  clearDdkCacheForTest();
  let parquetFetches = 0;
  let releaseDownload!: () => void;
  const gate = new Promise<void>((resolve) => {
    releaseDownload = resolve;
  });
  configureDdkClientForTest({
    fetchFn: makeFetchRouter({
      onRequest: (url) => {
        if (url.endsWith('.parquet')) {
          parquetFetches += 1;
          return gate.then(
            () =>
              new Response(sampleParquetBytes(), {
                status: 200,
                headers: { 'Content-Type': 'application/octet-stream' },
              }),
          );
        }
        return null;
      },
    }) as typeof fetch,
    retryWaitsMs: [0],
  });

  await getDdkCatalog();
  const p1 = loadParquetTable('sample-metrics', ['State_Abbr']);
  const p2 = loadParquetTable('sample-metrics', ['Year', 'value']);
  await new Promise((r) => setTimeout(r, 10));
  releaseDownload();
  const [rows1, rows2] = await Promise.all([p1, p2]);
  assert.equal(parquetFetches, 1);
  assert.deepEqual(
    rows1.map((r) => r.State_Abbr),
    ['OH', 'PA', 'MI'],
  );
  assert.deepEqual(
    rows2.map((r) => r.value),
    [10, 20, 30],
  );
});

test('sedi8dd-xy8s: disk cache prunes oldest entries by count/bytes and refuses symlinked entries', async (t) => {
  const cacheDir = await mkdtemp(path.join(os.tmpdir(), 'dad-parquet-prune-'));
  const outsideDir = await mkdtemp(path.join(os.tmpdir(), 'dad-parquet-sym-'));
  t.after(async () => {
    await rm(cacheDir, { recursive: true, force: true });
    await rm(outsideDir, { recursive: true, force: true });
  });

  const b1 = new TextEncoder().encode('parquet-payload-1').buffer as ArrayBuffer;
  const b2 = new TextEncoder().encode('parquet-payload-2').buffer as ArrayBuffer;
  const b3 = new TextEncoder().encode('parquet-payload-3').buffer as ArrayBuffer;
  const h1 = sha256Hex(b1);
  const h2 = sha256Hex(b2);
  const h3 = sha256Hex(b3);

  const bounded = createDiskParquetCache(cacheDir, { maxEntries: 2, maxTotalBytes: 1024 });
  await bounded.put('rel-p', h1, b1);
  await utimes(path.join(cacheDir, 'rel-p', `${h1}.parquet`), new Date(1_000), new Date(1_000));
  await bounded.put('rel-p', h2, b2);
  await utimes(path.join(cacheDir, 'rel-p', `${h2}.parquet`), new Date(2_000), new Date(2_000));
  await bounded.put('rel-p', h3, b3);

  assert.equal(await bounded.get('rel-p', h1), null, 'oldest entry should be pruned');
  assert.notEqual(await bounded.get('rel-p', h2), null);
  assert.notEqual(await bounded.get('rel-p', h3), null);

  // Byte-cap eviction drops oldest files until total bytes fit maxTotalBytes
  const byteCacheDir = await mkdtemp(path.join(os.tmpdir(), 'dad-parquet-bytes-'));
  t.after(async () => {
    await rm(byteCacheDir, { recursive: true, force: true });
  });
  const byteBounded = createDiskParquetCache(byteCacheDir, {
    maxEntries: 10,
    maxTotalBytes: b1.byteLength + b2.byteLength,
  });
  await byteBounded.put('rel-b', h1, b1);
  await utimes(path.join(byteCacheDir, 'rel-b', `${h1}.parquet`), new Date(1_000), new Date(1_000));
  await byteBounded.put('rel-b', h2, b2);
  await utimes(path.join(byteCacheDir, 'rel-b', `${h2}.parquet`), new Date(2_000), new Date(2_000));
  await byteBounded.put('rel-b', h3, b3);
  assert.equal(await byteBounded.get('rel-b', h1), null, 'oldest entry should be evicted by byte cap');
  assert.notEqual(await byteBounded.get('rel-b', h2), null);
  assert.notEqual(await byteBounded.get('rel-b', h3), null);

  // Symlinked cache file must fail closed without reading outside target
  const outsideFile = path.join(outsideDir, 'secret.parquet');
  await writeFile(outsideFile, Buffer.from(b1));
  const symDir = path.join(cacheDir, 'rel-sym');
  await mkdir(symDir, { recursive: true });
  await symlink(outsideFile, path.join(symDir, `${h1}.parquet`));
  assert.equal(await bounded.get('rel-sym', h1), null);

  // Symlinked <releaseId> subdirectory must fail closed on put(), get(), and mismatch unlink
  const outsideTampered = path.join(outsideDir, `${h2}.parquet`);
  await writeFile(outsideTampered, Buffer.from('outside-untouched'));
  const outsideValid = path.join(outsideDir, `${h1}.parquet`);
  await writeFile(outsideValid, Buffer.from(b1));
  await symlink(outsideDir, path.join(cacheDir, 'rel-dir-link'));
  await bounded.put('rel-dir-link', h3, b3);
  assert.equal(await bounded.get('rel-dir-link', h1), null, 'must not read via symlinked release dir');
  assert.equal(await bounded.get('rel-dir-link', h2), null, 'must not read/unlink via symlinked release dir');
  assert.equal((await readFile(outsideTampered, 'utf8')), 'outside-untouched', 'outside file must survive mismatch');
  assert.equal((await listAllFiles(outsideDir)).some((p) => p.includes(`${h3}.parquet`)), false, 'must not write outside');
});
