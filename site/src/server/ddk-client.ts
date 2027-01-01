import { parquetMetadata, parquetReadObjects } from 'hyparquet';
import { compressors } from 'hyparquet-compressors';
import { catalogRecords, datasetLayer, tableKey, type CatalogDatasetMeta, type DdkCatalogState, type RowChoice } from './catalog.js';
import { createDiskParquetCache, verifySha256Hex, type ParquetByteCache } from './parquet-disk-cache.js';
import { rehearsalFetch } from './rehearsal.js';
import { correctionColumns, correctTable } from './table-corrections.js';

const CURRENT_POINTER_URL = 'https://dad.spicygov.ai/ddk-catalogs/eavs-clc/current.json';
const DAD_BASE_URL = 'https://dad.spicygov.ai/';
const CACHE_TTL_MS = 60 * 60 * 1000; // 1 hour

export interface LoadParquetOptions extends RowChoice {
  optionalColumns?: string[];
}

export interface DdkClientDeps {
  fetchFn?: typeof fetch;
  nowFn?: () => number;
  diskCache?: ParquetByteCache | null;
  retryWaitsMs?: readonly number[];
}

type RawRow = Record<string, unknown>;

let catalogCache: DdkCatalogState | null = null;
let catalogPromise: Promise<DdkCatalogState> | null = null;
let depsOverride: DdkClientDeps | null = null;
let envDiskCache: { dir: string; cache: ParquetByteCache } | null = null;
const tableCache = new Map<string, { releaseId: string; rawKey: string; fetchedAt: number; rows: RawRow[]; columns: string[] }>();
const tableInFlight = new Map<string, Promise<RawRow[]>>();
const downloadInFlight = new Map<string, Promise<ArrayBuffer>>();

/** What reads the tables' files. `DAD_REHEARSAL_DIR` is a folder with a release that isn't online yet. */
export function activeFetch(): typeof fetch {
  const rehearsed = process.env.DAD_REHEARSAL_DIR?.trim();
  return depsOverride?.fetchFn ?? (rehearsed ? rehearsalFetch(rehearsed, CURRENT_POINTER_URL) : fetch);
}

function activeNow(): number {
  return depsOverride?.nowFn ? depsOverride.nowFn() : Date.now();
}

function activeRetryWaits(): readonly number[] {
  return depsOverride?.retryWaitsMs ?? RETRY_WAITS_MS;
}

function activeDiskCache(): ParquetByteCache | null {
  if (depsOverride && 'diskCache' in depsOverride) {
    return depsOverride.diskCache ?? null;
  }
  const dir = process.env.DAD_PARQUET_CACHE_DIR?.trim() ?? '';
  if (!dir) {
    return null;
  }
  if (!envDiskCache || envDiskCache.dir !== dir) {
    envDiskCache = { dir, cache: createDiskParquetCache(dir) };
  }
  return envDiskCache.cache;
}

function sanitizeValue(v: unknown): unknown {
  if (typeof v === 'bigint') return Number(v);
  return v;
}

function sanitizeRows(rows: RawRow[]): RawRow[] {
  return rows.map((row) => {
    const out: RawRow = {};
    for (const [k, v] of Object.entries(row)) {
      out[k] = sanitizeValue(v);
    }
    return out;
  });
}

const RETRY_WAITS_MS = [500, 3_000];
const RETRY_JITTER_FRACTION = 0.25;
const RETRY_AFTER_CAP_MS = 30_000;

function isRetryableNetworkError(error: unknown): boolean {
  if (error instanceof TypeError) return true;
  if (typeof error === 'object' && error !== null && 'name' in error) {
    const name = String((error as { name?: unknown }).name);
    return name === 'TimeoutError' || name === 'AbortError';
  }
  return false;
}

function retryDelayMs(baseWaitMs: number, retryAfterHeader: string | null): number {
  let delay = baseWaitMs;
  if (retryAfterHeader) {
    const trimmed = retryAfterHeader.trim();
    const numeric = Number(trimmed);
    let parsedMs = 0;
    if (trimmed !== '' && Number.isFinite(numeric)) {
      parsedMs = numeric * 1000;
    } else {
      const dateMs = Date.parse(trimmed);
      if (Number.isFinite(dateMs)) {
        parsedMs = Math.max(0, dateMs - activeNow());
      }
    }
    if (parsedMs > 0) {
      delay = Math.max(delay, Math.min(parsedMs, RETRY_AFTER_CAP_MS));
    }
  }
  return delay + Math.random() * delay * RETRY_JITTER_FRACTION;
}

/** One file, whole. Asks again when the connection drops, times out, or the storage is too busy. */
async function download(url: string, timeoutMs: number, accept = '*/*'): Promise<ArrayBuffer> {
  const retryWaits = activeRetryWaits();
  const fetchFn = activeFetch();
  for (let attempt = 0; ; attempt++) {
    const wait = retryWaits[attempt];
    let retryAfter: string | null = null;
    try {
      const res = await fetchFn(url, {
        signal: AbortSignal.timeout(timeoutMs),
        headers: { Accept: accept, 'User-Agent': 'DataAndDemocracy-EAVS/1.0' },
      });
      if (res.ok) return await res.arrayBuffer();
      if (wait === undefined || (res.status !== 408 && res.status !== 429 && res.status < 500)) {
        throw new Error(`HTTP ${res.status} fetching ${url}`);
      }
      retryAfter = res.headers.get('retry-after');
    } catch (error) {
      if (wait === undefined || !isRetryableNetworkError(error)) throw error;
    }
    await new Promise((resolve) => setTimeout(resolve, retryDelayMs(wait, retryAfter)));
  }
}

async function fetchParquetBytes(
  releaseId: string,
  url: string,
  sha256: string | null,
): Promise<ArrayBuffer> {
  const flightKey = `${releaseId}::${url}::${sha256 ?? ''}`;
  const existing = downloadInFlight.get(flightKey);
  if (existing) {
    return existing;
  }

  const promise = (async () => {
    const cache = sha256 ? activeDiskCache() : null;
    if (cache && sha256) {
      try {
        const cached = await cache.get(releaseId, sha256);
        if (cached) {
          return cached;
        }
      } catch (err) {
        console.warn(
          'Parquet disk cache read failed; refetching from network:',
          err instanceof Error ? err.message : String(err),
        );
      }
    }
    const buffer = await download(url, 30_000);
    if (sha256 && !verifySha256Hex(buffer, sha256)) {
      throw new Error(
        `SHA-256 digest mismatch for ${url} (release ${releaseId}): downloaded bytes do not match manifest`,
      );
    }
    if (cache && sha256) {
      try {
        await cache.put(releaseId, sha256, buffer);
      } catch (err) {
        console.warn(
          'Parquet disk cache write failed:',
          err instanceof Error ? err.message : String(err),
        );
      }
    }
    return buffer;
  })();

  downloadInFlight.set(flightKey, promise);
  try {
    return await promise;
  } finally {
    if (downloadInFlight.get(flightKey) === promise) {
      downloadInFlight.delete(flightKey);
    }
  }
}

async function fetchJson<T>(url: string, timeoutMs = 20_000): Promise<T> {
  return JSON.parse(new TextDecoder().decode(await download(url, timeoutMs, 'application/json'))) as T;
}

export async function getDdkCatalog(): Promise<DdkCatalogState> {
  if (catalogCache && activeNow() - catalogCache.fetchedAt < CACHE_TTL_MS) {
    return catalogCache;
  }
  if (catalogPromise) return catalogPromise;

  catalogPromise = (async () => {
    const currentPtr = await fetchJson<Record<string, any>>(CURRENT_POINTER_URL);

    const manifestKey: string | undefined = currentPtr?.release_manifest?.remote_key;
    if (!manifestKey) {
      throw new Error('Missing release_manifest.remote_key in current.json');
    }
    const releaseManifestUrl = manifestKey.startsWith('http')
      ? manifestKey
      : `${DAD_BASE_URL}${manifestKey.replace(/^\/+/, '')}`;
    // The catalog in the same release as the files, so names and columns always match the numbers.
    const [manifest, catalog] = await Promise.all([
      fetchJson<Record<string, any>>(releaseManifestUrl),
      fetchJson<Record<string, any>>(new URL('catalog.ddk.json', releaseManifestUrl).href),
    ]);

    const tableMap = new Map<string, { url: string; rows: number; sizeBytes: number; sha256: string | null; memberCount: number }>();
    const filesByTable = new Map<string, CatalogDatasetMeta['files']>();
    const logicalTables: Array<Record<string, any>> = Array.isArray(manifest?.logical_tables)
      ? manifest.logical_tables
      : [];

    for (const lt of logicalTables) {
      const name = String(lt.table_name ?? '');
      const members: Array<Record<string, any>> = Array.isArray(lt.members) ? lt.members : [];
      if (!name || members.length === 0) continue;
      const firstUrl = String(members[0]?.url ?? '');
      const totalRows = members.reduce((sum, m) => sum + Number(m.row_count ?? m.rows ?? 0), 0);
      const totalBytes = members.reduce((sum, m) => sum + Number(m.size_bytes ?? m.size ?? 0), 0);
      const sha256 = members[0]?.sha256 ? String(members[0].sha256) : null;
      filesByTable.set(
        name,
        members
          .filter((m) => m.url)
          .map((m) => ({
            name: decodeURIComponent(String(m.url).split('/').pop() ?? ''),
            url: String(m.url),
            rows: Number(m.row_count ?? m.rows ?? 0),
            sizeBytes: Number(m.size_bytes ?? m.size ?? 0),
          })),
      );
      tableMap.set(name, { url: firstUrl, rows: totalRows, sizeBytes: totalBytes, sha256, memberCount: members.length });
    }

    const defs: Record<string, any> =
      catalog?.extensions?.['urn:ddk:catalog:assembly']?.datasetDefinitions ?? {};
    const metaByAlias = new Map<string, Record<string, any>>(
      (catalog?.datasets ?? []).map((ds: Record<string, any>) => [String(ds.alias), ds]),
    );

    const recordOf = catalogRecords(catalog);
    const datasets: CatalogDatasetMeta[] = [];
    for (const [alias, entry] of tableMap.entries()) {
      const meta = metaByAlias.get(alias);
      const rawProps = defs[alias]?.properties;
      const columnDetails = (Array.isArray(rawProps) ? rawProps : Object.values(rawProps ?? {}))
        .map((p: any) => ({
          name: String(p?.name ?? ''),
          type: String(p?.logicalType ?? ''),
          description: String(p?.description ?? ''),
        }))
        .filter((p) => p.name);
      datasets.push({
        alias,
        name: String(meta?.title ?? alias),
        layer: datasetLayer(meta),
        // Newer releases state the description once, in the table's contract.
        description: String(meta?.description ?? meta?.contract?.description?.purpose ?? ''),
        rows: entry.rows,
        sizeBytes: entry.sizeBytes,
        columns: columnDetails.map((c) => c.name),
        columnDetails,
        rowMeaning: String(meta?.rowMeaning ?? ''),
        ...recordOf(String(meta?.id ?? ''), alias, String(meta?.contract?.description?.limitations ?? '')),
        origin: String(meta?.origin ?? ''),
        subjects: Array.isArray(meta?.contract?.tags) ? meta.contract.tags.map(String) : [],
        files: filesByTable.get(alias) ?? [],
        sha256: entry.sha256,
        url: entry.url || null,
      });
    }

    datasets.sort((a, b) => a.alias.localeCompare(b.alias));

    const activeReleaseId = String(manifest?.release_id ?? 'unknown');
    if (catalogCache && catalogCache.activeReleaseId !== activeReleaseId) {
      for (const [key, entry] of tableCache) {
        if (entry.releaseId !== activeReleaseId) tableCache.delete(key);
      }
      tableInFlight.clear();
      downloadInFlight.clear();
    }
    const state: DdkCatalogState = {
      fetchedAt: activeNow(),
      // Short enough to cite, and it changes with every release.
      catalogVersion: activeReleaseId.slice(0, 12),
      activeReleaseId,
      releaseManifestUrl,
      datasets,
      tableMap,
    };
    catalogCache = state;
    return state;
  })();

  try {
    return await catalogPromise;
  } catch (error) {
    if (catalogCache) return catalogCache;
    throw error;
  } finally {
    catalogPromise = null;
  }
}

/** Every table read so far, by the name and columns it was asked for. The static build saves these. */
export function loadedTables(): Array<{ key: string; rows: RawRow[]; columns: string[] }> {
  return Array.from(tableCache.values(), ({ rawKey, rows, columns }) => ({ key: rawKey, rows, columns }));
}

/** Injects test dependencies without monkey-patching globals. */
export function configureDdkClientForTest(deps?: DdkClientDeps): void {
  depsOverride = deps ?? null;
}

/** Clears cached catalog, Parquet tables, and test dependency overrides (for isolated unit tests). */
export function clearDdkCacheForTest(): void {
  catalogCache = null;
  catalogPromise = null;
  depsOverride = null;
  envDiskCache = null;
  tableCache.clear();
  tableInFlight.clear();
  downloadInFlight.clear();
}

/**
 * Validates requested Parquet column projections against the schema, failing closed
 * when any required column (not listed in `options?.optionalColumns`) is missing.
 */
export function validateParquetColumns(
  tableName: string,
  availableColumns: Iterable<string>,
  requestedColumns?: string[],
  options?: LoadParquetOptions,
): string[] | undefined {
  if (!requestedColumns || requestedColumns.length === 0) return undefined;
  const available = new Set(availableColumns);
  const optional = new Set(options?.optionalColumns ?? []);
  const missing = requestedColumns.filter((c) => !available.has(c) && !optional.has(c));
  if (missing.length > 0) {
    throw new Error(
      `Parquet table "${tableName}" is missing required column(s): ${missing.join(', ')}`,
    );
  }
  return requestedColumns.filter((c) => available.has(c));
}

/**
 * Downloads and decodes a Parquet table from the active DDK release with optional
 * column projection and in-memory caching. Fails closed when any required column
 * is missing from the Parquet schema.
 */
export async function loadParquetTable<T extends RawRow = RawRow>(
  tableName: string,
  columns?: string[],
  options?: LoadParquetOptions,
): Promise<T[]> {
  const rawKey = tableKey(tableName, columns, options);
  const catalog = await getDdkCatalog();
  const releaseId = catalog.activeReleaseId;
  const cacheKey = `${releaseId}::${rawKey}`;
  const cached = tableCache.get(cacheKey);
  if (cached && activeNow() - cached.fetchedAt < CACHE_TTL_MS) {
    return cached.rows as T[];
  }
  const existing = tableInFlight.get(cacheKey);
  if (existing) {
    return (await existing) as T[];
  }

  const promise = (async () => {
    const info = catalog.tableMap.get(tableName);
    if (!info || !info.url) {
      throw new Error(`Table "${tableName}" not found in active DDK release manifest`);
    }
    if ((info.memberCount ?? 1) > 1) {
      throw new Error(
        `Table "${tableName}" has ${info.memberCount} Parquet shards; multi-shard loading is not supported`,
      );
    }
    const buffer = await fetchParquetBytes(releaseId, info.url, info.sha256);
    const meta = parquetMetadata(buffer);
    const schemaColumns = meta.schema.map((s) => s.name);
    const safeColumns = validateParquetColumns(tableName, schemaColumns, columns, options);
    const { year, questions, only } = options ?? {};
    const filterColumns: string[] = [];
    if (year !== undefined) {
      if (!schemaColumns.includes('Year')) {
        throw new Error(`Parquet table "${tableName}" is missing filter column "Year"`);
      }
      filterColumns.push('Year');
    }
    if (questions !== undefined) {
      if (!schemaColumns.includes('question')) {
        throw new Error(`Parquet table "${tableName}" is missing filter column "question"`);
      }
      filterColumns.push('question');
    }
    if (only) {
      const absent = only.needs.filter((c) => !schemaColumns.includes(c));
      if (absent.length) {
        throw new Error(`Parquet table "${tableName}" is missing filter column(s) "${absent.join('", "')}"`);
      }
      filterColumns.push(...only.needs);
    }
    if (columns && columns.length > 0 && safeColumns && safeColumns.length === 0 && filterColumns.length === 0) {
      const emptyRows = Array.from({ length: Number(meta.num_rows) }, () => ({}));
      tableCache.set(cacheKey, { releaseId, rawKey, fetchedAt: activeNow(), rows: emptyRows, columns: [] });
      return emptyRows;
    }
    const readColumns =
      safeColumns && safeColumns.length > 0
        ? [
            ...new Set([
              ...safeColumns,
              ...filterColumns,
              ...correctionColumns(tableName).filter((c) => schemaColumns.includes(c)),
            ]),
          ]
        : undefined;
    const rawRows = (await parquetReadObjects({
      file: buffer,
      compressors,
      ...(readColumns ? { columns: readColumns } : {}),
    })) as RawRow[];
    const read = sanitizeRows(rawRows);
    for (const c of correctTable(tableName, read)) {
      console.warn(`Correction to ${tableName} no longer matches, so remove it:`, JSON.stringify(c.key));
    }
    const filtered = read.filter(
      (r) =>
        (year === undefined || Number(r.Year) === year) &&
        (!questions || questions.includes(String(r.question))) &&
        (!only || only.keeps(r)),
    );
    const clean = safeColumns
      ? safeColumns.length > 0
        ? filtered.map((r) => Object.fromEntries(safeColumns.map((c) => [c, r[c]])))
        : filtered.map(() => ({}))
      : filtered;
    const savedColumns =
      safeColumns && safeColumns.length > 0
        ? safeColumns
        : Object.keys(clean[0] ?? {});
    tableCache.set(cacheKey, { releaseId, rawKey, fetchedAt: activeNow(), rows: clean, columns: savedColumns });
    return clean;
  })();

  tableInFlight.set(cacheKey, promise);
  try {
    return (await promise) as T[];
  } catch (error) {
    if (cached && cached.releaseId === releaseId) {
      return cached.rows as T[];
    }
    throw error;
  } finally {
    if (tableInFlight.get(cacheKey) === promise) {
      tableInFlight.delete(cacheKey);
    }
  }
}

/**
 * Loads an optional Parquet table from the active DDK release, returning `[]` cleanly
 * if the table is absent from the release manifest while still validating required columns
 * whenever the table is present.
 */
export async function loadOptionalParquetTable<T extends RawRow = RawRow>(
  tableName: string,
  columns?: string[],
  options?: LoadParquetOptions,
): Promise<T[]> {
  const catalog = await getDdkCatalog();
  if (!catalog.tableMap.has(tableName)) {
    return [];
  }
  return loadParquetTable<T>(tableName, columns, options);
}
