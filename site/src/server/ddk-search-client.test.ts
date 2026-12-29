import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { StaticRouter } from 'react-router-dom';
import {
  createDdkSearchClient,
  DDK_SEARCH_SCHEMA_VERSION,
  defaultDdkSearchClient,
  EAVS_EXACT_KEY_TABLES,
  EAVS_ROW_SEARCH_TABLES,
  isLiveDdkSearchEnabled,
  MAX_RESPONSE_BYTES,
  validateDdkOrigin,
} from './ddk-search-client.js';
import type { SearchResponse } from './types.js';
import { SearchResultsView } from '../client/components/SearchResultsView.js';
import { createStaticTransport } from '../client/transport.js';
import { searchIndex, type SearchIndex } from './search.js';

function makeStaticResponse(query = 'purcell', totalCount = 1): SearchResponse {
  return {
    query,
    jargonNote: null,
    bestMatch:
      totalCount > 0
        ? {
            kind: 'Topic',
            title: 'Laws and courts',
            subtitle: 'Election law changes and court cases.',
            to: '/topics/laws',
            badge: 'Topic',
          }
        : null,
    groups: {
      places: [],
      topics:
        totalCount > 0
          ? [
              {
                slug: 'laws',
                name: 'Laws and courts',
                title: 'How rules change',
                shortDesc: 'Election law changes and court cases.',
                sources: 'State laws',
                to: '/topics/laws',
              },
            ]
          : [],
      findings: [],
      questions: [],
      measures: [],
      datasets: [],
    },
    totalCount,
  };
}

test('validateDdkOrigin accepts only canonical allowlisted HTTPS origin', () => {
  assert.equal(validateDdkOrigin('https://ddk.spicygov.ai'), 'https://ddk.spicygov.ai');
  assert.equal(validateDdkOrigin('https://ddk.spicygov.ai/'), 'https://ddk.spicygov.ai');

  for (const bad of [
    '',
    'http://ddk.spicygov.ai',
    'https://evil.example',
    'https://user:pass@ddk.spicygov.ai',
    'https://ddk.spicygov.ai/api/search',
    'https://ddk.spicygov.ai?catalogId=eavs-clc',
    'https://ddk.spicygov.ai#frag',
    'https://localhost',
    'https://127.0.0.1',
    'https://[::1]',
    'javascript:alert(1)',
    'file:///etc/passwd',
  ]) {
    assert.throws(() => validateDdkOrigin(bad), `expected rejection for ${bad}`);
  }
});

test('EAVS_ROW_SEARCH_TABLES covers all 12 indexed tables and exact-key allowlist covers 13', () => {
  assert.equal(Object.keys(EAVS_ROW_SEARCH_TABLES).length, 12);
  for (const alias of [
    'dim-state',
    'dim-county-2022',
    'dim-county-2020',
    'dim-cd-119',
    'timeseries',
    'verified-voting-2024',
    'purcell-litigation-cases',
    'law-in-force-events',
    'irs-990-funder-filings-summary',
    'irs-990-election-grants-2021-2025',
    'usps-fast-facility-routing-2026',
    'verified-voting-audit-recount-laws',
  ]) {
    assert.ok(EAVS_ROW_SEARCH_TABLES[alias], `missing rowSearch table ${alias}`);
  }
  assert.equal(Object.keys(EAVS_EXACT_KEY_TABLES).length, 13);
});

test('Live search requires an explicit opt-in and makes no requests by default', async () => {
  assert.equal(isLiveDdkSearchEnabled({}), false);
  assert.equal(isLiveDdkSearchEnabled({ DDK_LIVE_SEARCH: '0' }), false);
  assert.equal(isLiveDdkSearchEnabled({ DDK_LIVE_SEARCH: '1' }), true);
  assert.equal(isLiveDdkSearchEnabled({ DDK_LIVE_SEARCH: 'true' }), true);
  assert.equal(defaultDdkSearchClient({}).enabled, false);

  let called = 0;
  const client = createDdkSearchClient({
    fetchImpl: (async () => {
      called += 1;
      throw new Error('should not be called');
    }) as typeof fetch,
  });

  const base = makeStaticResponse();
  const merged = await client.searchWithFallback(base, { query: 'purcell' });
  assert.equal(called, 0);
  assert.deepEqual(merged, base);
  assert.equal(merged.liveRows, undefined);
});

const savedIndex: SearchIndex = {
  yearSpan: '2020 to 2024',
  states: [{ name: 'Georgia', abbr: 'GA' }],
  counties: [], findings: [], questions: [],
  datasets: [{ alias: 'dim-state', name: 'States and territories', layer: 'linked', rows: 56, description: '' }],
};
const liveHit = {
  dataset: 'dim-state', key: ['GA'], title: 'Georgia', source_url: 'https://example.org/ga',
  snippet: 'A state record', metadata: { State_Abbr: 'GA', extra: 'unlisted' },
};

test('Static transport uses only the saved index by default, including when the configured origin is invalid', async () => {
  for (const env of [{}, { VITE_DDK_LIVE_SEARCH: '1', VITE_DDK_SEARCH_API_BASE: 'https://unknown.example' }]) {
    const calls: string[] = [];
    const get = createStaticTransport({ env, fetchImpl: async (url) => {
      calls.push(String(url));
      return Response.json(savedIndex);
    } });
    assert.deepEqual(await get('/api/search?q=Georgia'), searchIndex(savedIndex, 'Georgia'));
    for (const [route, field] of [['search', 'rows'], ['resolve', 'matches'], ['graph', 'neighbors']] as const) {
      const result = await get<Record<string, unknown>>(`/api/ddk/${route}?dataset=dim-state&key=GA&q=Georgia`);
      assert.equal(result.reason, 'disabled');
      assert.deepEqual(result[field], []);
    }
    assert.deepEqual(calls, ['/api/search-index.json']);
  }
});

test('Opted-in static search uses the public origin for a blank or explicit API base', async () => {
  for (const base of ['', '   ', '  https://ddk.spicygov.ai/  ']) {
    const calls: string[] = [];
    const get = createStaticTransport({
      env: { VITE_DDK_LIVE_SEARCH: '1', VITE_DDK_SEARCH_API_BASE: base },
      fetchImpl: async (url) => {
        calls.push(String(url).split('?')[0]!);
        return Response.json(String(url) === '/api/search-index.json' ? savedIndex : { results: [liveHit] });
      },
    });
    const result = await get<SearchResponse>('/api/search?q=Georgia');
    assert.deepEqual(calls, ['/api/search-index.json', 'https://ddk.spicygov.ai/api/search'], JSON.stringify(base));
    assert.equal(result.liveRows?.rows[0]?.title, 'Georgia');
  }
});

test('Static search preserves local ranking, caches the index, and dispatches filtered pages, exact keys and neighbors', async () => {
  const requests: Array<{ url: string; init?: RequestInit }> = [];
  const get = createStaticTransport({
    env: { VITE_DDK_LIVE_SEARCH: 'true', VITE_DDK_SEARCH_API_BASE: 'https://ddk.spicygov.ai/' },
    fetchImpl: async (url, init) => {
      requests.push({ url: String(url), init });
      if (String(url) === '/api/search-index.json') return Response.json(savedIndex);
      if (String(url).endsWith('/resolve')) return Response.json({
        matches: [{ dataset: 'dim-state', matchedKey: ['GA'], payload: { state_full: 'Georgia' } }],
      });
      if (String(url).endsWith('/graph')) return Response.json({
        neighbors: [{ edgeId: 'county', direction: 'in', target: { dataset: 'dim-county-2022', key: ['13001'] }, edgeState: { current: true } }],
      });
      return Response.json({ results: [liveHit, { ...liveHit, metadata: { cell_count: 7 } }], hasMore: true });
    },
  });
  const { liveRows, ...base } = await get<SearchResponse>('/api/search?q=Georgia&dataset=dim-state&limit=5');
  assert.deepEqual(base, searchIndex(savedIndex, 'Georgia'));
  assert.equal(liveRows?.rows.length, 1);
  assert.deepEqual(liveRows?.rows[0]?.metadata, { State_Abbr: 'GA' });
  assert.equal(liveRows?.more, true);
  const searchUrl = new URL(requests[1]!.url);
  assert.equal(searchUrl.origin + searchUrl.pathname, 'https://ddk.spicygov.ai/api/search');
  assert.equal(searchUrl.searchParams.get('dataset'), 'dim-state');
  assert.equal(searchUrl.searchParams.get('limit'), '5');
  assert.equal(new Headers(requests[1]!.init?.headers).has('User-Agent'), false);
  await get('/api/search?q=');
  await get('/api/ddk/search?q=Georgia&page=2&dataset=dim-state');
  assert.equal(new URL(requests[2]!.url).searchParams.get('page'), '2');
  const resolved = await get<{ matches: unknown[] }>('/api/ddk/resolve?dataset=dim-state&indexName=by_State_Abbr&key=GA');
  assert.equal(resolved.matches.length, 1);
  assert.equal(JSON.parse(String(requests[3]!.init?.body)).key, 'GA');
  const graph = await get<{ neighbors: unknown[] }>('/api/ddk/graph?dataset=timeseries&key=01&key=2024&currentOnly=1&limit=5');
  assert.equal(graph.neighbors.length, 1);
  assert.deepEqual(JSON.parse(String(requests[4]!.init?.body)), {
    catalogId: 'eavs-clc', action: 'neighbors', node: { dataset: 'timeseries', key: ['01', '2024'] },
    currentOnly: true, limit: 5, cursor: null,
  });
  assert.equal(requests.length, 5);
});

test('Offline, non-200, malformed and timed-out live requests preserve static search results', async () => {
  let aborted = false;
  const failures: Array<() => Promise<Response>> = [
    async () => { throw new TypeError('offline'); },
    async () => new Response('unavailable', { status: 503 }),
    async () => Response.json({ results: [liveHit] }, { status: 206 }),
    async () => new Response('invalid json'),
    async () => Response.json({ results: {} }),
  ];
  for (const fail of [...failures, null]) {
    const get = createStaticTransport({
      env: { VITE_DDK_LIVE_SEARCH: '1' }, timeoutMs: 10,
      fetchImpl: async (url, init) => {
        if (String(url) === '/api/search-index.json') return Response.json(savedIndex);
        if (fail) return fail();
        return new Promise<Response>((_, reject) => {
          const guard = setTimeout(() => reject(new Error('missing timeout')), 500);
          init?.signal?.addEventListener('abort', () => {
            clearTimeout(guard);
            aborted = true;
            reject(init.signal?.reason);
          });
        });
      },
    });
    assert.deepEqual(await get('/api/search?q=Georgia'), searchIndex(savedIndex, 'Georgia'));
  }
  assert.equal(aborted, true);
});

test('The same deadline covers a stalled response body, and failed lookups are distinct from empty results', async () => {
  const get = createStaticTransport({
    env: { VITE_DDK_LIVE_SEARCH: '1' }, timeoutMs: 10,
    fetchImpl: async (url) => {
      if (String(url).endsWith('/resolve')) return Response.json({ matches: [] });
      if (String(url).endsWith('/graph')) return new Response('not JSON');
      return new Response(new ReadableStream({ start() { /* The service never completes the body. */ } }));
    },
  });
  const timeout = await get<{ reason: string }>('/api/ddk/search?q=Georgia');
  assert.equal(timeout.reason, 'timeout');
  const valid = await get<{ ok: boolean; matches: unknown[] }>('/api/ddk/resolve?dataset=dim-state&indexName=by_State_Abbr&key=AA');
  assert.ok(valid.ok);
  assert.deepEqual(valid.matches, []);
  const failed = await get<{ ok: boolean; neighbors: unknown[] }>('/api/ddk/graph?dataset=dim-state&key=GA');
  assert.equal(failed.ok, false);
  assert.deepEqual(failed.neighbors, []);
});

test('Overfull graph and exact-key responses stay bounded and cannot pass for a unique local match', async () => {
  const target = { dataset: 'dim-state', key: ['GA'], externalCatalog: 'other' };
  const link = { edgeId: 'state', direction: 'out', target, edgeState: { current: true } };
  const match = { dataset: 'dim-state', matchedKey: ['GA'], payload: { state_full: 'Georgia' } };
  const client = createDdkSearchClient({
    enabled: true,
    fetchImpl: async () => Response.json({ neighbors: [link, link], matches: [match, match] }),
  });
  const graph = await client.graphNeighbors({ node: { dataset: 'dim-county-2022', key: ['13001'] }, limit: 1 });
  assert.equal(graph.neighbors.length, 1);
  assert.equal(graph.neighbors[0]?.target.external, true);
  assert.equal(graph.more, true);
  const resolved = await client.resolveExactKey({ dataset: 'dim-state', indexName: 'by_State_Abbr', key: 'GA', limit: 1 });
  assert.equal(resolved.matches.length, 1);
  assert.equal(resolved.more, true);
});

test('searchRows matches live ddk.spicygov.ai/api/search wire shape, maps dateRange, and filters PII or k<11 signals', async () => {
  const requests: Array<{ url: string; method: string; body?: string; redirect?: string; ua: string | null }> = [];
  const client = createDdkSearchClient({
    enabled: true,
    fetchImpl: (async (input: string | URL | Request, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
      const headers = new Headers(init?.headers);
      requests.push({
        url,
        method: init?.method ?? 'GET',
        body: typeof init?.body === 'string' ? init.body : undefined,
        redirect: init?.redirect,
        ua: headers.get('User-Agent'),
      });
      return new Response(
        JSON.stringify({
          results: [
            {
              locator: { dataset: 'purcell-litigation-cases', primaryKey: { case_uid: 'case-001' } },
              title: 'Sample Election Case',
              publication_date: '2024-09-10',
              source_url: 'https://www.courtlistener.com/opinion/123/',
              score: 0.92,
              snippet: { text: 'Cites Purcell principle before early voting.' },
              facets: { State_Abbr: 'GA', court_level: 'federal', secret_facet: 'drop-me' },
              metadata: { case_uid: 'case-001', State_Abbr: 'GA', Year: 2024, extra_field: 'drop-me' },
            },
            {
              locator: { dataset: 'usps-fast-facility-routing-2026', primaryKey: { zip5: '20001' } },
              title: 'Washington DC P&DC',
              source_url: 'javascript:alert(1)',
              snippet: 'Routing facility summary.',
              facets: { state_abbr: 'DC' },
              metadata: { zip5: '20001', processing_facility_tier: 'LPC' },
            },
            // Planted negative controls that MUST be dropped:
            {
              locator: { dataset: 'nonexistent-private-table', primaryKey: { id: 'v1' } },
              title: 'Unlisted table row',
            },
            {
              locator: { dataset: 'irs-990-election-grants-2021-2025', primaryKey: { grant_uid: 'g1' } },
              title: 'Leaked PII row',
              metadata: { grant_uid: 'g1', voter_id: '123456' },
            },
            {
              locator: { dataset: 'law-in-force-events', primaryKey: { event_id: 'e1' } },
              title: 'Suppressed row',
              metadata: { event_id: 'e1', suppressed: true },
            },
            {
              locator: { dataset: 'verified-voting-2024', primaryKey: { id: 'vv1' } },
              title: 'ALL_SUPPRESSED',
              metadata: { State_Abbr: 'NC' },
            },
            {
              locator: { dataset: 'timeseries', primaryKey: { eavs_row_id: 'ts1' } },
              title: 'Small cell numeric leak',
              metadata: { eavs_row_id: 'ts1', cell_count: 7 },
            },
            {
              locator: { dataset: 'timeseries', primaryKey: { eavs_row_id: 'ts2' } },
              title: 'Small cell numeric string leak',
              metadata: { eavs_row_id: 'ts2', cell_count: '10.0' },
            },
          ],
          hasMore: true,
          page: 1,
          limit: 15,
          nextCursor: 'v2:abc:10',
          degraded: false,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }) as typeof fetch,
  });

  const getRes = await client.searchRows({
    query: 'Purcell',
    limit: 15,
    dateRange: { field: 'date_filed', from: '2024-01-01', to: '2024-12-31' },
  });
  assert.equal(getRes.mode, 'live');
  assert.equal(getRes.ok, true);
  assert.equal(getRes.more, true);
  assert.equal(getRes.rows.length, 2);
  assert.equal(requests[0]!.method, 'GET');
  assert.equal(requests[0]!.redirect, 'error');
  assert.equal(requests[0]!.ua, 'DataAndDemocracy-EAVS/1.0');
  const parsedUrl = new URL(requests[0]!.url);
  assert.equal(parsedUrl.origin + parsedUrl.pathname, 'https://ddk.spicygov.ai/api/search');
  assert.equal(parsedUrl.searchParams.get('catalogId'), 'eavs-clc');
  assert.equal(parsedUrl.searchParams.get('q'), 'Purcell');
  assert.equal(parsedUrl.searchParams.get('date_field'), 'date_filed');
  assert.equal(parsedUrl.searchParams.get('date_from'), '2024-01-01');
  assert.equal(parsedUrl.searchParams.get('date_to'), '2024-12-31');
  assert.deepEqual(getRes.rows[0]!.dataset, 'purcell-litigation-cases');
  assert.deepEqual(getRes.rows[0]!.key, ['case-001']);
  assert.equal(getRes.rows[0]!.date, '2024-09-10');
  assert.equal(getRes.rows[0]!.link, 'https://www.courtlistener.com/opinion/123/');
  assert.deepEqual(getRes.rows[0]!.metadata, { case_uid: 'case-001', State_Abbr: 'GA', Year: 2024 });
  assert.deepEqual(getRes.rows[0]!.facets, { State_Abbr: 'GA', court_level: 'federal' });
  assert.equal(getRes.rows[1]!.link, null);

  const postRes = await client.searchRows({
    query: 'Purcell',
    dataset: 'purcell-litigation-cases',
    filters: { State_Abbr: ['GA'] },
    dateRange: { field: 'date_filed', from: '2024-01-01', to: '2024-12-31' },
    method: 'POST',
  });
  assert.equal(postRes.ok, true);
  assert.equal(requests[1]!.method, 'POST');
  assert.equal(requests[1]!.redirect, 'error');
  assert.deepEqual(JSON.parse(requests[1]!.body!), {
    catalogId: 'eavs-clc',
    query: 'Purcell',
    dataset: 'purcell-litigation-cases',
    limit: 10,
    filters: { State_Abbr: ['GA'] },
    date_field: 'date_filed',
    date_from: '2024-01-01',
    date_to: '2024-12-31',
  });

  // Unknown dataset fails closed without hitting the network.
  const badDs = await client.searchRows({ query: 'test', dataset: 'nc_voter_raw' });
  assert.equal(badDs.mode, 'static_fallback');
  assert.equal(badDs.reason, 'invalid_dataset');
  assert.equal(requests.length, 2);
});

test('resolveExactKey and graphNeighbors enforce bounds, enums, and neighbor privacy guards', async () => {
  const bodies: Array<{ url: string; body: Record<string, unknown> }> = [];
  const client = createDdkSearchClient({
    enabled: true,
    fetchImpl: (async (input: string | URL | Request, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString();
      assert.equal(init?.redirect, 'error');
      bodies.push({ url, body: JSON.parse(String(init?.body)) });
      if (url.endsWith('/api/resolve')) {
        return new Response(
          JSON.stringify({
            matches: [
              {
                dataset: 'usps-fast-facility-routing-2026',
                matchedKey: ['20001'],
                recordStatus: 'active',
                ambiguous: false,
                successorKey: null,
                payload: { zip5: '20001', state_abbr: 'DC', processing_facility_name: 'Washington P&DC', secret: 'x' },
              },
            ],
            more: false,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      return new Response(
        JSON.stringify({
          neighbors: [
            {
              edgeId: 'urn:eavs-clc:rel:county:cases',
              direction: 'out',
              target: { dataset: 'purcell-litigation-cases', key: ['case-001'], external: false },
              edgeState: { current: true, asserted: true, conflict: false, quarantined: false },
              startYear: 2024,
              endYear: null,
              weight: 1,
            },
            // Planted privacy negative controls in graph neighbors:
            {
              edgeId: 'urn:eavs-clc:rel:leak:suppressed',
              direction: 'out',
              target: { dataset: 'purcell-litigation-cases', key: ['ALL_SUPPRESSED'], external: false },
              edgeState: { current: true, asserted: true, conflict: false, quarantined: false },
            },
            {
              edgeId: 'urn:eavs-clc:rel:leak:cell',
              direction: 'out',
              target: { dataset: 'timeseries', key: ['ts-1'], cell_count: '5', external: false },
              edgeState: { current: true, asserted: true, conflict: false, quarantined: false },
            },
          ],
          more: false,
          nextCursor: null,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }) as typeof fetch,
  });

  // Input bound & enum negative controls (zero network calls):
  assert.equal((await client.searchRows({ query: 'x'.repeat(513) })).reason, 'query_too_long');
  assert.equal((await client.searchRows({ query: 'ok', page: 1001 })).reason, 'invalid_page');
  assert.equal((await client.searchRows({ query: 'ok', page: Number.NaN })).reason, 'invalid_page');
  assert.equal((await client.searchRows({ query: 'ok', matching: 'regex' })).reason, 'invalid_matching');
  assert.equal(
    (await client.resolveExactKey({
      dataset: 'usps-fast-facility-routing-2026',
      indexName: 'by_zip5',
      key: Array.from({ length: 17 }, (_, i) => `k${i}`),
    })).reason,
    'invalid_key',
  );
  assert.equal(
    (await client.resolveExactKey({
      dataset: 'usps-fast-facility-routing-2026',
      indexName: 'by_zip5',
      key: 'x'.repeat(257),
    })).reason,
    'invalid_key',
  );
  assert.equal(
    (await client.resolveExactKey({
      dataset: 'usps-fast-facility-routing-2026',
      indexName: 'by_zip5',
      key: '20001',
      keyEncoding: 'bogus',
    })).reason,
    'invalid_key_encoding',
  );
  assert.equal(
    (await client.graphNeighbors({
      node: { dataset: 'dim-county-2022', key: ['13121'] },
      direction: 'sideways',
    })).reason,
    'invalid_direction',
  );
  assert.equal(
    (await client.graphNeighbors({
      node: { dataset: 'dim-county-2022', key: ['13121'] },
      edgeIds: Array.from({ length: 33 }, (_, i) => `e${i}`),
    })).reason,
    'invalid_edge_ids',
  );
  assert.equal(
    (await client.graphNeighbors({
      node: { dataset: 'dim-county-2022', key: ['13121'] },
      asOfYear: 2024.5,
    })).reason,
    'invalid_as_of_year',
  );
  assert.equal(
    (await client.graphNeighbors({
      node: { dataset: 'dim-county-2022', key: ['13121'] },
      cursor: 'c'.repeat(513),
    })).reason,
    'invalid_cursor',
  );
  assert.equal(bodies.length, 0);

  const resolved = await client.resolveExactKey({
    dataset: 'usps-fast-facility-routing-2026',
    indexName: 'by_zip5',
    key: '20001',
    keyEncoding: 'raw',
  });
  assert.equal(resolved.mode, 'live');
  assert.equal(resolved.matches.length, 1);
  assert.deepEqual(resolved.matches[0]!.payload, {
    zip5: '20001',
    state_abbr: 'DC',
    processing_facility_name: 'Washington P&DC',
  });

  const neighbors = await client.graphNeighbors({
    node: { dataset: 'dim-county-2022', key: ['13121'] },
    direction: 'out',
    currentOnly: true,
    asOfYear: 2024,
    limit: 5,
  });
  assert.equal(neighbors.mode, 'live');
  assert.equal(neighbors.neighbors.length, 1);
  assert.equal(neighbors.neighbors[0]!.target.dataset, 'purcell-litigation-cases');
  assert.equal(bodies[1]!.body.action, 'neighbors');
});

test('Timeout, 503, 429, oversized body, and invalid JSON gracefully fall back to static search results', async () => {
  const base = makeStaticResponse('mail');
  const scenarios: Array<{ label: string; impl: typeof fetch; expectedReason: string }> = [
    {
      label: 'timeout',
      expectedReason: 'timeout',
      impl: (async () => {
        const err = new Error('aborted');
        err.name = 'TimeoutError';
        throw err;
      }) as typeof fetch,
    },
    {
      label: 'http_503',
      expectedReason: 'http_503',
      impl: (async () => new Response('unavailable', { status: 503 })) as typeof fetch,
    },
    {
      label: 'http_429',
      expectedReason: 'http_429',
      impl: (async () => new Response('rate limited', { status: 429 })) as typeof fetch,
    },
    {
      label: 'bad_json',
      expectedReason: 'network_error',
      impl: (async () => new Response('not-json', { status: 200 })) as typeof fetch,
    },
    {
      label: 'bad_shape',
      expectedReason: 'invalid_results_field',
      impl: (async () => new Response(JSON.stringify({ ok: true }), { status: 200 })) as typeof fetch,
    },
    {
      label: 'oversized',
      expectedReason: 'response_too_large',
      impl: (async () =>
        new Response('x', {
          status: 200,
          headers: { 'content-length': String(MAX_RESPONSE_BYTES + 1) },
        })) as typeof fetch,
    },
  ];

  for (const sc of scenarios) {
    const client = createDdkSearchClient({ enabled: true, fetchImpl: sc.impl });
    const rowRes = await client.searchRows({ query: 'mail' });
    assert.equal(rowRes.mode, 'static_fallback', sc.label);
    assert.equal(rowRes.degraded, true, sc.label);
    assert.equal(rowRes.reason, sc.expectedReason, sc.label);

    const merged = await client.searchWithFallback(base, { query: 'mail' });
    assert.deepEqual(merged, base, sc.label);
    assert.equal(merged.liveRows, undefined, sc.label);
  }
});

test('Matching records offers a table filter, paging and a clearly marked, touch-sized source link without internal IDs', async () => {
  const client = createDdkSearchClient({
    enabled: true,
    fetchImpl: async () => Response.json({
      results: [{ ...liveHit, key: ['urn:internal:record'], snippet: 'Georgia records · sha256:' + 'a'.repeat(64) }],
      hasMore: true,
    }),
  });
  const data = await client.searchWithFallback(makeStaticResponse('Georgia', 0), { query: 'Georgia' });
  const html = renderToStaticMarkup(
    React.createElement(StaticRouter, { location: '/' }, React.createElement(SearchResultsView, { data })),
  );
  assert.match(html, /<details[^>]*>[\s\S]*?<summary[^>]*>Matching records/);
  assert.match(html, /<select/);
  assert.match(html, /Next/);
  const source = html.match(/<a [^>]*href="https:\/\/example.org\/ga"[^>]*>Source record ↗<\/a>/)?.[0];
  assert.ok(source);
  for (const token of ['target="_blank"', 'rel="noopener noreferrer"', 'inline-flex', 'items-center', 'min-h-[44px]']) {
    assert.ok(source.includes(token), token);
  }
  assert.doesNotMatch(html, /urn:internal|sha256:|a{64}/);
});

test('SearchResultsView omits Nothing matched when liveRows exist, encodes dataset, and blocks javascript: links', () => {
  const base = makeStaticResponse();
  const baseHtml = renderToStaticMarkup(
    React.createElement(StaticRouter, { location: '/' }, React.createElement(SearchResultsView, { data: base })),
  );
  assert.doesNotMatch(baseHtml, /Matching records/);

  const zeroStaticWithLive: SearchResponse = {
    ...makeStaticResponse('courtlistener', 0),
    liveRows: {
      source: DDK_SEARCH_SCHEMA_VERSION,
      catalogId: 'eavs-clc',
      rows: [
        {
          dataset: 'purcell/litigation cases',
          key: ['case-001'],
          title: 'Unsafe Link Case',
          date: '2024-09-10',
          link: 'javascript:alert(1)',
          score: 0.9,
          snippet: 'Purcell principle cited.',
          facets: {},
          metadata: {},
        },
      ],
      more: false,
      nextCursor: null,
      degraded: false,
    },
  };
  const liveHtml = renderToStaticMarkup(
    React.createElement(
      StaticRouter,
      { location: '/' },
      React.createElement(SearchResultsView, { data: zeroStaticWithLive }),
    ),
  );
  assert.doesNotMatch(liveHtml, /Nothing matched/);
  assert.match(liveHtml, /Matching records \(1\)/);
  assert.match(liveHtml, /\/data\/purcell%2Flitigation%20cases/);
  assert.doesNotMatch(liveHtml, /javascript:/i);
  assert.doesNotMatch(liveHtml, /Source record/);
});
