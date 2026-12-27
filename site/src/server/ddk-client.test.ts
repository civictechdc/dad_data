import test from 'node:test';
import assert from 'node:assert/strict';
import {
  clearDdkCacheForTest,
  getDdkCatalog,
  loadedTables,
  loadOptionalParquetTable,
  loadParquetTable,
  validateParquetColumns,
} from './ddk-client.js';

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
