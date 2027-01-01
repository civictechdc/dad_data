import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import {
  classifyOutboundLink,
  classifyReferrer,
  classifyVoteRoute,
  createTelemetry,
  extractVoteTargetId,
  newSearchId,
  PROD_HOSTNAME,
  sanitizeItemId,
  sanitizePublicSlug,
  scrubVoteQuery,
  TELEMETRY_ENDPOINT,
  trackAction,
  trackClientError,
  trackDataPerf,
  trackResultClick,
  trackSearch,
  trackViewOpen,
} from './telemetry.js';

interface CapturedBeacon {
  url: string;
  body: string;
  json: Record<string, unknown>;
}

function makeHarness(overrides: {
  hostname?: string | null;
  pathname?: string;
  referrer?: string;
  sendBeaconImpl?: (url: string, body: string) => boolean;
} = {}) {
  const sent: CapturedBeacon[] = [];
  const telemetry = createTelemetry({
    getHostname: () => ('hostname' in overrides ? overrides.hostname ?? null : PROD_HOSTNAME),
    getPathname: () => overrides.pathname ?? '/',
    getReferrer: () => overrides.referrer ?? '',
    sendBeacon: (url, body) => {
      if (overrides.sendBeaconImpl) return overrides.sendBeaconImpl(url, body);
      sent.push({ url, body, json: JSON.parse(body) as Record<string, unknown> });
      return true;
    },
  });
  return { telemetry, sent };
}

test('telemetry.ts stays browser-safe with zero node: imports', () => {
  const src = fs.readFileSync(path.resolve('src/client/telemetry.ts'), 'utf-8');
  assert.doesNotMatch(src, /from\s+['"]node:/);
  assert.doesNotMatch(src, /require\(['"]node:/);
});

test('strict vote.civictechdc.org hostname gate blocks localhost, previews, and spoofs', () => {
  for (const blocked of [
    null,
    '',
    'localhost',
    '127.0.0.1',
    'preview.vote.civictechdc.org',
    'vote.civictechdc.org.evil.example',
    'VOTE.CIVICTECHDC.ORG',
    'spicygov.ai',
  ]) {
    const { telemetry, sent } = makeHarness({ hostname: blocked, pathname: '/places/tx/48201' });
    assert.equal(telemetry.trackViewOpen(), false, `must block ${String(blocked)}`);
    assert.equal(
      telemetry.trackSearch({
        surface: 'search',
        query: 'mail',
        engine_path: 'static-index',
        status: 'ok',
        result_count: 3,
      }),
      false,
      `must block search on ${String(blocked)}`,
    );
    assert.deepEqual(sent, [], `must send zero beacons on ${String(blocked)}`);
  }

  // Exact production host emits a single plain JSON string beacon to https://spicygov.ai/api/e.
  const { telemetry, sent } = makeHarness({
    hostname: 'vote.civictechdc.org',
    pathname: '/places/tx/48201',
    referrer: 'https://www.google.com/search?q=harris+county+mail+ballots',
  });
  assert.equal(telemetry.trackViewOpen(), true);
  assert.equal(sent.length, 1);
  assert.equal(sent[0]!.url, TELEMETRY_ENDPOINT);
  assert.equal(typeof sent[0]!.body, 'string');
  assert.deepEqual(sent[0]!.json, {
    event: 'view_open',
    surface: 'county',
    route_template: '/places/:state/:fips',
    item_id: '48201',
    referrer_kind: 'search',
  });
});

test('default telemetry helpers fail closed safely in SSR / Node without window or navigator', () => {
  assert.equal(trackViewOpen('/places/tx'), false);
  assert.equal(
    trackSearch({
      surface: 'search',
      query: 'mail',
      engine_path: 'static-index',
      status: 'ok',
      result_count: 1,
    }),
    false,
  );
  assert.equal(trackResultClick({ rank: 1, result_kind: 'place', item_id: '48201' }), false);
  assert.equal(trackAction({ surface: 'explore', action_name: 'export_csv', item_id: 'purge_rate' }), false);
  assert.equal(trackDataPerf({ surface: 'parquet_preview', engine_path: 'hyparquet', latency_ms: 42 }), false);
  assert.equal(trackClientError({ surface: 'data_fetch', status: 'fetch_error' }), false);
});

test('sendBeacon throwing or returning false is completely silent and never throws', () => {
  const { telemetry: throwing } = makeHarness({
    sendBeaconImpl: () => {
      throw new Error('blocked by extension');
    },
  });
  assert.equal(throwing.trackViewOpen('/'), false);

  const { telemetry: rejected } = makeHarness({
    sendBeaconImpl: () => false,
  });
  assert.equal(rejected.trackAction({ surface: 'explore', action_name: 'export_csv' }), false);
});

test('classifyVoteRoute parameterizes every vote.civictechdc.org route and strips queries/PII', () => {
  const cases: Array<[string, { route_template: string; item_id: string; surface: string }]> = [
    ['/', { route_template: '/', item_id: '', surface: 'home' }],
    ['/index.html', { route_template: '/', item_id: '', surface: 'home' }],
    ['/places', { route_template: '/places', item_id: '', surface: 'places' }],
    ['/places/zip', { route_template: '/places/zip', item_id: '', surface: 'places_zip' }],
    ['/places/zip?code=20001', { route_template: '/places/zip', item_id: '', surface: 'places_zip' }],
    ['/places/compare?p=PA,06037', { route_template: '/places/compare', item_id: '', surface: 'places_compare' }],
    ['/places/tx', { route_template: '/places/:state', item_id: 'tx', surface: 'state' }],
    ['/places/TX/', { route_template: '/places/:state', item_id: 'tx', surface: 'state' }],
    ['/places/tx/index.html', { route_template: '/places/:state', item_id: 'tx', surface: 'state' }],
    ['/places/dc/11001?zip=20001#zip-heading', { route_template: '/places/:state/:fips', item_id: '11001', surface: 'county' }],
    ['/places/tx/48201.html', { route_template: '/places/:state/:fips', item_id: '48201', surface: 'county' }],
    ['/places/ca/districts/12', { route_template: '/places/:state/districts/:code', item_id: 'ca-12', surface: 'district' }],
    ['/places/ak/districts/at-large', { route_template: '/places/:state/districts/:code', item_id: 'ak-at-large', surface: 'district' }],
    ['/places/ma/towns/2501711000', { route_template: '/places/:state/towns/:id', item_id: '2501711000', surface: 'town' }],
    ['/places/wi/towns/WI_53000', { route_template: '/places/:state/towns/:id', item_id: 'WI_53000', surface: 'town' }],
    ['/findings', { route_template: '/findings', item_id: '', surface: 'findings' }],
    ['/findings/pattern-eric-removals-2024', { route_template: '/findings/:id', item_id: 'pattern-eric-removals-2024', surface: 'finding' }],
    ['/topics', { route_template: '/topics', item_id: '', surface: 'topics' }],
    ['/topics/mail-voting', { route_template: '/topics/:slug', item_id: 'mail-voting', surface: 'topic' }],
    ['/questions/MAIL', { route_template: '/questions/:slug', item_id: 'mail', surface: 'question' }],
    ['/data', { route_template: '/data', item_id: '', surface: 'data_library' }],
    ['/data/mart-1-mail-voting', { route_template: '/data/:alias', item_id: 'mart-1-mail-voting', surface: 'data_table' }],
    ['/explore?measure=purge_rate&q=Boston', { route_template: '/explore', item_id: '', surface: 'explore' }],
    ['/wait-times', { route_template: '/wait-times', item_id: '', surface: 'wait_times' }],
    ['/search?q=20001', { route_template: '/search', item_id: '', surface: 'search' }],
    ['/how-we-know#errata', { route_template: '/how-we-know', item_id: '', surface: 'method' }],
    ['/about#ai', { route_template: '/about', item_id: '', surface: 'about' }],
    ['/no-such-secret-page/alice@example.com', { route_template: '/not-found', item_id: '', surface: 'not_found' }],
    // Invalid / PII-like dynamic segments are dropped from item_id.
    ['/places/tx/alice@example.com', { route_template: '/places/:state/:fips', item_id: '', surface: 'county' }],
    ['/findings/secret@example.com', { route_template: '/findings/:id', item_id: '', surface: 'finding' }],
  ];
  for (const [pathname, expected] of cases) {
    assert.deepEqual(classifyVoteRoute(pathname), expected, pathname);
  }
});

test('scrubVoteQuery redacts ZIPs, URLs, emails, phones, SSNs, and street addresses while keeping civic queries', () => {
  // Standalone 5-digit and delimited 9-digit ZIPs collapse to 3-digit prefix.
  assert.equal(scrubVoteQuery('20001'), 'zip:200xx');
  assert.equal(scrubVoteQuery('  20001-1234 '), 'zip:200xx');
  assert.equal(scrubVoteQuery('75287 4321'), 'zip:752xx');
  assert.equal(scrubVoteQuery('zip=20001'), 'zip=200xx');
  assert.equal(scrubVoteQuery('mail near 20001-1234'), 'mail near zip:200xx');

  // URLs keep only safe hostname (dropping credentials, path, query, fragment, raw IPs).
  assert.equal(scrubVoteQuery('https://user:pass@vote.civictechdc.org/places/tx?zip=75287#top'), 'url:vote.civictechdc.org');
  assert.equal(scrubVoteQuery('http://192.168.1.5/private'), '[redacted]');

  // PII redaction.
  assert.equal(scrubVoteQuery('jane.doe@example.com'), '[redacted]');
  assert.equal(scrubVoteQuery('contact jane@example.com mail'), 'contact [redacted] mail');
  assert.equal(scrubVoteQuery('123-45-6789'), '[redacted]');
  assert.equal(scrubVoteQuery('123456789'), '[redacted]');
  assert.equal(scrubVoteQuery('(202) 555-0199'), '[redacted]');
  assert.equal(scrubVoteQuery('+1 202-555-0199'), '[redacted]');
  assert.equal(scrubVoteQuery('2025550199'), '[redacted]');
  assert.equal(scrubVoteQuery('1600 Pennsylvania Ave'), '[redacted]');
  assert.equal(scrubVoteQuery('123 Main Street'), '[redacted]');
  assert.equal(scrubVoteQuery('42 Oak Place'), '[redacted]');

  // Civic phrases and place names stay intact.
  assert.equal(scrubVoteQuery('2024 polling place'), '2024 polling place');
  assert.equal(scrubVoteQuery('2024 voter registration drive'), '2024 voter registration drive');
  assert.equal(scrubVoteQuery('2024 supreme court'), '2024 supreme court');
  assert.equal(scrubVoteQuery('Fulton County, GA'), 'fulton county, ga');
  assert.equal(scrubVoteQuery('Harris County Texas'), 'harris county texas');
  assert.equal(scrubVoteQuery('mail_rejection_rate'), 'mail_rejection_rate');
});

test('search_id links search and result_click without leaking query_norm onto clicks', () => {
  const sid = newSearchId();
  assert.match(sid, /^[A-Za-z0-9-]{8,16}$/);

  const { telemetry, sent } = makeHarness({ pathname: '/search' });
  telemetry.trackSearch({
    surface: 'search',
    route_template: '/search',
    query_norm: '20001',
    engine_path: 'static-index',
    status: 'ok',
    result_count: 4,
    latency_ms: 18.4,
    search_id: sid,
  });
  telemetry.trackResultClick({
    surface: 'search',
    route_template: '/search',
    search_id: sid,
    rank: 2,
    result_kind: 'place',
    item_id: '11001',
    engine_path: 'static-index',
    latency_ms: 1420,
  });

  assert.equal(sent.length, 2);
  assert.deepEqual(sent[0]!.json, {
    event: 'search',
    surface: 'search',
    route_template: '/search',
    query_norm: 'zip:200xx',
    engine_path: 'static-index',
    status: 'ok',
    result_count: 4,
    latency_ms: 18,
    search_id: sid,
  });
  assert.deepEqual(sent[1]!.json, {
    event: 'result_click',
    surface: 'search',
    route_template: '/search',
    search_id: sid,
    rank: 2,
    result_kind: 'place',
    item_id: '11001',
    engine_path: 'static-index',
    latency_ms: 1420,
  });
  assert.equal('query_norm' in sent[1]!.json, false);
});

test('classifyOutboundLink and classifyReferrer separate sister sites from external sources', () => {
  assert.deepEqual(classifyOutboundLink('https://ddk.spicygov.ai/dataset?catalog=eavs-clc'), {
    action_name: 'cross_site',
    item_id: 'ddk.spicygov.ai',
  });
  assert.deepEqual(classifyOutboundLink('https://spicygov.ai/entity/123'), {
    action_name: 'cross_site',
    item_id: 'spicygov.ai',
  });
  assert.deepEqual(classifyOutboundLink('https://ref.formspec.org/'), {
    action_name: 'cross_site',
    item_id: 'ref.formspec.org',
  });
  assert.deepEqual(classifyOutboundLink('https://www.eac.gov/research-and-data'), {
    action_name: 'outbound_source',
    item_id: 'www.eac.gov',
  });
  assert.equal(classifyOutboundLink('https://vote.civictechdc.org/places/tx'), null);
  assert.equal(classifyOutboundLink('http://127.0.0.1:4173/test'), null);
  assert.equal(classifyOutboundLink('javascript:alert(1)'), null);

  assert.equal(classifyReferrer(''), 'direct');
  assert.equal(classifyReferrer('https://vote.civictechdc.org/places'), 'internal');
  assert.equal(classifyReferrer('https://spicygov.ai/'), 'sister');
  assert.equal(classifyReferrer('https://duckduckgo.com/?q=eavs'), 'search');
  assert.equal(classifyReferrer('https://www.nytimes.com/article'), 'external');
});

test('data_perf and client_error inherit parameterized current route and bound numeric fields', () => {
  const { telemetry, sent } = makeHarness({ pathname: '/data/mart-1-mail-voting' });
  telemetry.trackDataPerf({
    surface: 'parquet_preview',
    engine_path: 'hyparquet',
    latency_ms: 123.7,
    bytes: 45000,
  });
  telemetry.trackClientError({
    surface: 'data_fetch',
    action_name: 'use_latest',
    status: 'http_error',
    http_status: 503,
  });
  assert.deepEqual(sent[0]!.json, {
    event: 'data_perf',
    surface: 'parquet_preview',
    route_template: '/data/:alias',
    item_id: 'mart-1-mail-voting',
    engine_path: 'hyparquet',
    status: 'ok',
    latency_ms: 124,
    bytes: 45000,
  });
  assert.deepEqual(sent[1]!.json, {
    event: 'client_error',
    surface: 'data_fetch',
    route_template: '/data/:alias',
    item_id: 'mart-1-mail-voting',
    action_name: 'use_latest',
    status: 'http_error',
    http_status: 503,
  });
});

test('sanitizeItemId scrubs URLs, queries, and PII before 96-char truncation while preserving public IDs', () => {
  // Valid public identifiers stay intact.
  assert.equal(sanitizeItemId('tx/48201'), 'tx/48201');
  assert.equal(sanitizeItemId('48201'), '48201');
  assert.equal(sanitizeItemId('mail_rejection_rate'), 'mail_rejection_rate');
  assert.equal(sanitizeItemId('value:desc'), 'value:desc');
  assert.equal(sanitizeItemId('ddk.spicygov.ai'), 'ddk.spicygov.ai');
  assert.equal(sanitizeItemId('WI_53000'), 'WI_53000');

  // Leading and embedded URLs (even past char 96) are reduced to host-only or dropped for invalid/IP hosts.
  assert.equal(
    sanitizeItemId('https://alice:s3cr3t@vote.civictechdc.org/places/tx?zip=75287#top'),
    'url:vote.civictechdc.org',
  );
  assert.equal(
    sanitizeItemId(`${'prefix_'.repeat(16)} https://user:pw@example.org/private?token=abc`),
    'url:example.org',
  );
  assert.equal(sanitizeItemId('http://192.168.1.10/secret'), '');

  // Query strings, fragments, emails, SSNs, phones, street addresses, and embedded ZIP+4 are sanitized.
  assert.equal(sanitizeItemId('/explore?measure=mail_rejection_rate&q=alice@example.com'), '/explore');
  assert.equal(sanitizeItemId('alice@example.com'), '[redacted]');
  assert.equal(sanitizeItemId('123-45-6789'), '[redacted]');
  assert.equal(sanitizeItemId('123456789'), '[redacted]');
  assert.equal(sanitizeItemId('(202) 555-0199'), '[redacted]');
  assert.equal(sanitizeItemId('1600 Pennsylvania Ave'), '[redacted]');
  assert.equal(sanitizeItemId('area 20001-1234'), 'area zip:200xx');

  // emit() enforces sanitizeItemId before truncation on action and result_click beacons.
  const { telemetry, sent } = makeHarness({ pathname: '/explore' });
  telemetry.trackAction({
    surface: 'explore',
    action_name: 'export_csv',
    item_id: 'https://user:secret@evil.example/leak?zip=20001',
  });
  telemetry.trackResultClick({
    surface: 'search',
    rank: 1,
    result_kind: 'best',
    item_id: 'alice@example.com',
  });
  assert.equal(sent[0]!.json.item_id, 'url:evil.example');
  assert.equal(sent[1]!.json.item_id, '[redacted]');

  // extractVoteTargetId and sanitizePublicSlug validate /explore?measure=... and drop raw paths/PII.
  assert.equal(extractVoteTargetId('/explore?measure=mail_rejection_rate&q=alice@example.com'), 'mail_rejection_rate');
  assert.equal(extractVoteTargetId('/explore?measure=https://evil.example/x'), '');
  assert.equal(extractVoteTargetId('/places/zip?code=20001'), '');
  assert.equal(extractVoteTargetId('/places/tx/48201?zip=20001'), '48201');
  assert.equal(sanitizePublicSlug('mail_rejection_rate'), 'mail_rejection_rate');
  assert.equal(sanitizePublicSlug('alice@example.com'), '');
});

test('50k-char dot-run hostnames run in linear time (<20ms) and are rejected across all URL/host parsers', () => {
  const dotRunUrl = `https://${'.'.repeat(50_000)}a`;
  const trailingDotRunUrl = `https://example.com${'.'.repeat(50_000)}`;
  const start = performance.now();

  assert.equal(scrubVoteQuery(dotRunUrl), '[redacted]');
  assert.equal(classifyOutboundLink(dotRunUrl), null);
  assert.equal(classifyReferrer(dotRunUrl), 'unknown');
  assert.equal(sanitizeItemId(dotRunUrl), '');

  // Rejects inner dot runs and handles long trailing dot runs in linear time.
  assert.equal(classifyOutboundLink(`https://a${'.'.repeat(50_000)}b`), null);
  assert.equal(scrubVoteQuery(`https://a${'.'.repeat(50_000)}b`), '[redacted]');
  assert.equal(classifyOutboundLink(trailingDotRunUrl), null);
  assert.equal(classifyReferrer(trailingDotRunUrl), 'unknown');

  const elapsedMs = performance.now() - start;
  assert.ok(elapsedMs < 20, `dot-run inputs took ${elapsedMs.toFixed(2)}ms (expected <20ms)`);
});
