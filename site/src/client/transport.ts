// How the site gets its answers. With a server, it asks the server. The static site has none, so it
// reads a file saved at build time, or works the answer out in the browser.

import { useSyncExternalStore } from 'react';
import type { ApiResult } from '../server/api-routes';
import { createDdkSearchClient, isLiveDdkSearchEnabled } from '../server/ddk-search-client';
import type { SearchIndex } from '../server/search';
import type { createExploreFiles } from '../static/explore-files';
import { fits, savedAnswer, type SavedAnswer } from '../static/files';
import { answerFrom, pastYearsFile, readPastYears } from '../static/past-years';
import { trackDataPerf } from './telemetry';

export const IS_STATIC = import.meta.env?.MODE === 'static';

async function fromServer<T>(url: string): Promise<T> {
  const res = await fetch(url, { headers: { Accept: 'application/json' } });
  if (!res.ok) {
    let message = `Request failed (${res.status})`;
    try {
      const body = (await res.json()) as { error?: string };
      if (body?.error) message = body.error;
    } catch {
      // ignore non-JSON error bodies
    }
    throw new Error(message);
  }
  return (await res.json()) as T;
}

/** A saved file, or null when there isn't one. */
async function savedFile<T>(file: string, fetchImpl: typeof fetch): Promise<T | null> {
  const res = await fetchImpl(file);
  if (res.status === 404) return null;
  if (!res.ok) throw new Error(`Request failed (${res.status})`);
  return (await res.json()) as T;
}

/** A place's answer for an earlier election, or null when it has to be worked out. */
async function savedPastYear(saved: SavedAnswer, fetchImpl: typeof fetch): Promise<unknown> {
  const file = pastYearsFile(saved);
  if (!file) return null;
  try {
    const res = await fetchImpl(file);
    return res.ok ? answerFrom(await readPastYears(new Uint8Array(await res.arrayBuffer())), saved.mustMatch) : null;
  } catch {
    // An older browser can't unpack it. The tables give the same answer, only slower.
    return null;
  }
}

const exploreFiles = new WeakMap<typeof fetch, Promise<ReturnType<typeof createExploreFiles>>>();

/** Reads "Chart and compare" once something is chosen there. Its code loads only then. */
function openExplore(fetchImpl: typeof fetch) {
  const files =
    exploreFiles.get(fetchImpl) ??
    import('../static/explore-files')
      .then((m) => m.createExploreFiles(fetchImpl))
      .catch((e) => {
        exploreFiles.delete(fetchImpl);
        throw e;
      });
  exploreFiles.set(fetchImpl, files);
  return files;
}

let working = 0;
const listeners = new Set<() => void>();
const setWorking = (change: number) => {
  working += change;
  for (const tell of listeners) tell();
};

/** Whether an answer is being worked out right now. The first one can take a few seconds. */
export function useIsWorking(): boolean {
  return useSyncExternalStore(
    (tell) => {
      listeners.add(tell);
      return () => listeners.delete(tell);
    },
    () => working > 0,
  );
}

// Only static builds substitute the file-backed sources for Node's server dependencies.
const loadEngine = IS_STATIC ? () => import('../server/api-routes') : null;
let engineBootReported = false;

/** Runs the same code as the server, here in the browser. It downloads the data on first use. */
async function workOut(url: URL): Promise<ApiResult> {
  if (!loadEngine) throw new Error('The browser data engine is only available on the static site.');
  const reportBoot = !engineBootReported;
  if (reportBoot) engineBootReported = true;
  const startedAt = reportBoot && typeof performance !== 'undefined' ? performance.now() : 0;
  setWorking(1);
  try {
    const { handleApi } = await loadEngine();
    const result = await handleApi(url.pathname, url.searchParams);
    if (reportBoot) {
      trackDataPerf({
        surface: 'browser_engine',
        engine_path: 'static-engine-boot',
        status: result ? 'ok' : 'not_found',
        latency_ms: typeof performance !== 'undefined' ? Math.max(0, Math.round(performance.now() - startedAt)) : 0,
      });
    }
    return result ?? { status: 404, error: 'Not found' };
  } catch (error) {
    if (reportBoot) {
      trackDataPerf({
        surface: 'browser_engine',
        engine_path: 'static-engine-boot',
        status: 'error',
        latency_ms: typeof performance !== 'undefined' ? Math.max(0, Math.round(performance.now() - startedAt)) : 0,
      });
    }
    throw error;
  } finally {
    setWorking(-1);
  }
}

interface StaticOptions {
  env?: { VITE_DDK_LIVE_SEARCH?: string; VITE_DDK_SEARCH_API_BASE?: string };
  fetchImpl?: typeof fetch;
  timeoutMs?: number;
}

/** Only an explicit build flag may send queries to the allowlisted public search service. */
function browserSearch({ env, fetchImpl, timeoutMs }: StaticOptions) {
  const enabled = isLiveDdkSearchEnabled({ DDK_LIVE_SEARCH: env?.VITE_DDK_LIVE_SEARCH });
  const options = { enabled, fetchImpl, timeoutMs, userAgent: null };
  try {
    return createDdkSearchClient({ ...options, origin: env?.VITE_DDK_SEARCH_API_BASE?.trim() || undefined });
  } catch {
    // A bad optional origin must neither break the site nor send queries to another host.
    return createDdkSearchClient({ ...options, enabled: false });
  }
}

/** Keep the index cache local to this build. Record requests never need the full data engine. */
export function createStaticTransport(options: StaticOptions = {}) {
  const client = browserSearch(options);
  const fetchImpl = options.fetchImpl ?? globalThis.fetch;
  let searchIndexFile: Promise<SearchIndex | null> | null = null;

  return async function fromFiles<T>(address: string): Promise<T> {
    // Only the path and query string are used, including in offline tests.
    const url = new URL(address, 'https://static.invalid');
    const { pathname, searchParams: q } = url;
    const text = (name: string) => q.get(name)?.trim() || undefined;
    const integer = (name: string) => {
      const value = text(name);
      return value === undefined ? undefined : /^-?\d+$/.test(value) ? Number(value) : NaN;
    };
    const dataset = text('dataset');
    const limit = integer('limit');
    const query = q.get('q') ?? '';
    if (pathname === '/api/search') {
      searchIndexFile ??= savedFile<SearchIndex>('/api/search-index.json', fetchImpl);
      const [{ searchIndex }, index] = await Promise.all([import('../server/search'), searchIndexFile]).catch((e) => {
        searchIndexFile = null;
        throw e;
      });
      if (index) return client.searchWithFallback(searchIndex(index, query), { query, dataset, limit }) as Promise<T>;
    }
    if (pathname === '/api/ddk/search') {
      const field = text('date_field'), from = text('date_from'), to = text('date_to');
      return client.searchRows({
        query, dataset, limit, page: integer('page'), matching: text('matching'),
        dateRange: field || from || to ? { field, from, to } : undefined,
        method: text('method')?.toUpperCase() === 'POST' ? 'POST' : 'GET',
      }) as Promise<T>;
    }
    if (pathname === '/api/ddk/resolve') {
      const keys = q.getAll('key').filter(Boolean);
      return client.resolveExactKey({
        dataset: dataset ?? '', limit, indexName: text('indexName'), keyEncoding: text('keyEncoding'),
        key: keys.length > 1 ? keys : keys[0] ?? '',
      }) as Promise<T>;
    }
    if (pathname === '/api/ddk/graph') {
      const edgeIds = q.getAll('edgeId').filter(Boolean);
      return client.graphNeighbors({
        node: { dataset: dataset ?? '', key: q.getAll('key').filter(Boolean) },
        direction: text('direction'), edgeIds: edgeIds.length ? edgeIds : undefined,
        currentOnly: q.has('currentOnly') ? ['1', 'true', 'yes'].includes(q.get('currentOnly')!) : undefined,
        asOfYear: integer('asOfYear'), limit, cursor: text('cursor') ?? null,
      }) as Promise<T>;
    }

    const saved = savedAnswer(pathname, q);
    if (saved) {
      const answer = await savedFile<T>(saved.file, fetchImpl);
      if (answer && fits(answer, saved.mustMatch)) return answer;
      // Every place, topic, finding and table has a file, so one without a file doesn't exist.
      if (!answer && url.search === '') throw new Error('Not found');
      const past = await savedPastYear(saved, fetchImpl);
      if (past) return past as T;
    } else if (pathname === '/api/explore') {
      const answer = await (await openExplore(fetchImpl)).answer(q);
      if (answer) return answer as T;
    }

    const result = await workOut(url);
    if (!('json' in result)) throw new Error('error' in result ? result.error : 'Not found');
    return result.json as T;
  };
}

export const fetchJson = IS_STATIC
  ? createStaticTransport({ env: {
      VITE_DDK_LIVE_SEARCH: import.meta.env.VITE_DDK_LIVE_SEARCH,
      VITE_DDK_SEARCH_API_BASE: import.meta.env.VITE_DDK_SEARCH_API_BASE,
    } })
  : fromServer;

/** Makes a download the server would have sent, and saves it to the reader's device. */
export async function saveDownload(address: string): Promise<void> {
  const url = new URL(address, window.location.origin);
  let blob: Blob;
  let name: string;
  if (url.pathname.endsWith('.csv')) {
    const saved = url.pathname === '/api/explore/export.csv' ? await (await openExplore(globalThis.fetch)).csv(url.searchParams) : null;
    const result = saved ?? (await workOut(url));
    if (!('csv' in result)) throw new Error('error' in result ? result.error : 'Not found');
    blob = new Blob([result.csv], { type: 'text/csv;charset=utf-8' });
    name = result.filename;
  } else {
    blob = new Blob([JSON.stringify(await fetchJson(address), null, 2)], { type: 'application/json' });
    name = `${url.pathname.replace(/^\/api\//, '').replace(/\//g, '-')}.json`;
  }
  const href = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = href;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(href), 60_000);
}
