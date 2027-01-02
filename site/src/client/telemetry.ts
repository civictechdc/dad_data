// Cookie-free, privacy-preserving product telemetry for vote.civictechdc.org.
// Browser-safe (zero Node imports, zero dependencies, zero cookies/storage, silent fail-closed).

export const TELEMETRY_ENDPOINT = 'https://spicygov.ai/api/e';
export const PROD_HOSTNAME = 'vote.civictechdc.org';

export type TelemetryEventName =
  | 'view_open'
  | 'search'
  | 'result_click'
  | 'action'
  | 'data_perf'
  | 'client_error';

export type VoteResultKind =
  | 'best'
  | 'place'
  | 'topic'
  | 'finding'
  | 'question'
  | 'measure'
  | 'dataset'
  | 'answer'
  | 'live_record';

export interface TelemetryEventPayload {
  event: TelemetryEventName;
  surface?: string;
  route_template?: string;
  item_id?: string;
  query_norm?: string;
  engine_path?: string;
  result_kind?: string;
  action_name?: string;
  status?: string;
  search_id?: string;
  filters?: string;
  referrer_kind?: string;
  latency_ms?: number;
  result_count?: number;
  rank?: number;
  bytes?: number;
  http_status?: number;
}

export interface RouteClassification {
  route_template: string;
  item_id: string;
  surface: string;
}

export interface OutboundClassification {
  action_name: 'cross_site' | 'outbound_source';
  item_id: string;
}

export interface TelemetryDeps {
  endpoint?: string;
  prodHostname?: string;
  getHostname?: () => string | null;
  getPathname?: () => string;
  getReferrer?: () => string;
  sendBeacon?: (url: string, body: string) => boolean;
  newId?: () => string;
}

const CONTROL_CHARS_RE = /[\u0000-\u001f\u007f]+/g;
const URL_IN_TEXT_RE = /https?:\/\/\S+/i;
const STANDALONE_ZIP_RE = /^(\d{3})\d{2}(?:[-\s]\d{4})?$/;
const KEYED_ZIP_RE = /\b(zip(?:code)?[=:\s]+)(\d{3})\d{2}(?:[-\s]?\d{4})?\b/g;
const EMBEDDED_ZIP4_RE = /\b(\d{3})\d{2}-\d{4}\b/g;
const EMAIL_RE = /(?<![a-z0-9._%+-])[a-z0-9._%+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+/g;
const EMAIL_CI_RE = /(?<![a-z0-9._%+-])[a-z0-9._%+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+/gi;
const KEYED_ZIP_CI_RE = /\b(zip(?:code)?[=:\s]+)(\d{3})\d{2}(?:[-\s]?\d{4})?\b/gi;
const SSN_DASH_RE = /\b\d{3}-\d{2}-\d{4}\b/g;
const SSN_PLAIN_RE = /\b\d{9}\b/g;
const PHONE_RE =
  /(?<!\d)(?:\+?1[-.\s]?)?(?:\([2-9]\d{2}\)[-.\s]?|[2-9]\d{2}[-.\s]?)[2-9]\d{2}[-.\s]?\d{4}(?!\d)/g;
const STREET_ADDR_RE =
  /\b(\d{1,5})((?:\s+[a-z0-9.'-]+){1,4})\s+(st|street|ave|avenue|rd|road|blvd|boulevard|dr|drive|ln|lane|ct|court|way|pl|place|pkwy|parkway|cir|circle|ter|terrace|trl|trail)\b\.?/g;
const STREET_ADDR_CI_RE =
  /\b(\d{1,5})((?:\s+[a-z0-9.'-]+){1,4})\s+(st|street|ave|avenue|rd|road|blvd|boulevard|dr|drive|ln|lane|ct|court|way|pl|place|pkwy|parkway|cir|circle|ter|terrace|trl|trail)\b\.?/gi;
const IPV4_HOST_RE = /^\d+(?:\.\d+){3}$/;
const HAS_ALNUM_RE = /[a-z0-9]/;

const STATE_ABBR_RE = /^[a-z]{2}$/;
const FIPS_RE = /^\d{5}$/;
const DISTRICT_CODE_RE = /^(?:\d{1,2}|at-large|al)$/;
const TOWN_ID_RE = /^[A-Za-z0-9_-]{1,32}$/;
const PUBLIC_SLUG_RE = /^[A-Za-z0-9._-]{1,96}$/;

const AMBIGUOUS_STREET_SUFFIXES = new Set(['place', 'court', 'drive', 'way', 'trail']);
const CIVIC_NON_STREET_WORDS = new Set([
  'polling',
  'voting',
  'election',
  'elections',
  'supreme',
  'district',
  'federal',
  'appeals',
  'circuit',
  'tax',
  'bankruptcy',
  'claims',
  'military',
  'municipal',
  'superior',
  'appellate',
  'registration',
  'voter',
  'voters',
  'ballot',
  'paper',
  'audit',
  'budget',
  'rights',
  'reform',
  'bill',
  'act',
  'hearing',
  'hearings',
  'congress',
  'senate',
  'house',
]);

const SISTER_HOSTS = new Set([
  'spicygov.ai',
  'ref.formspec.org',
  'civictechdc.github.io',
  'civictechdc.org',
  'www.civictechdc.org',
  'app.spicy-regs.dev',
]);

const SEARCH_ENGINE_HOSTS = new Set([
  'bing.com',
  'www.bing.com',
  'duckduckgo.com',
  'search.yahoo.com',
  'ecosia.org',
  'www.ecosia.org',
  'kagi.com',
  'search.brave.com',
  'startpage.com',
  'www.startpage.com',
]);

function isSisterHost(host: string): boolean {
  return SISTER_HOSTS.has(host) || host.endsWith('.spicygov.ai');
}

function isSearchEngineHost(host: string): boolean {
  return SEARCH_ENGINE_HOSTS.has(host) || /^www\.google\.[a-z.]+$/.test(host) || /^google\.[a-z.]+$/.test(host);
}

function safeDecodeSegment(segment: string): string {
  try {
    return decodeURIComponent(segment);
  } catch {
    return segment;
  }
}

function sanitizeText(raw: string | undefined, maxLen: number): string {
  if (typeof raw !== 'string') return '';
  return raw.replace(CONTROL_CHARS_RE, ' ').trim().replace(/\s+/g, ' ').slice(0, maxLen).trimEnd();
}

function sanitizeSearchId(raw: string | undefined): string {
  if (typeof raw !== 'string') return '';
  return raw.replace(/[^A-Za-z0-9-]/g, '').slice(0, 16);
}

/** Validate a public identifier slug against the tight public-slug allowlist. */
export function sanitizePublicSlug(raw: string | null | undefined): string {
  if (typeof raw !== 'string') return '';
  const trimmed = raw.trim();
  return PUBLIC_SLUG_RE.test(trimmed) ? trimmed : '';
}

/** Linear-time O(n) trailing-dot strip (avoids quadratic regex backtracking on long dot runs). */
function stripTrailingDots(s: string): string {
  let end = s.length;
  while (end > 0 && s.charCodeAt(end - 1) === 46) end -= 1;
  return end === s.length ? s : s.slice(0, end);
}

/** Validate and normalize a public hostname; rejects empty, raw IPs, leading '.', '..', and non-alnum hosts. */
function normalizePublicHost(rawHost: string): string | null {
  if (!rawHost) return null;
  const lowered = rawHost.toLowerCase();
  if (lowered.includes(':')) return null;
  const safeChars = lowered.replace(/[^a-z0-9.-]/g, '');
  if (!safeChars || safeChars.startsWith('.') || safeChars.includes('..')) return null;
  const cleaned = stripTrailingDots(safeChars);
  if (!cleaned || !HAS_ALNUM_RE.test(cleaned)) return null;
  if (IPV4_HOST_RE.test(cleaned)) return null;
  return cleaned;
}

function extractRawUrlAuthorityHost(urlText: string): string {
  let s = urlText.replace(/^https?:\/\//i, '');
  const stop = s.search(/[/?#]/);
  if (stop !== -1) s = s.slice(0, stop);
  const at = s.lastIndexOf('@');
  if (at !== -1) s = s.slice(at + 1);
  if (s.startsWith('[')) return '';
  const colon = s.indexOf(':');
  if (colon !== -1) {
    const portPart = s.slice(colon + 1);
    if (/^\d+$/.test(portPart)) s = s.slice(0, colon);
    else return '';
  }
  return s;
}

function extractSafeUrlHostOrNull(urlText: string): string | null {
  let rawHost = '';
  try {
    rawHost = new URL(urlText).hostname;
  } catch {
    rawHost = extractRawUrlAuthorityHost(urlText);
  }
  const host = normalizePublicHost(rawHost);
  return host ? `url:${host}`.slice(0, 120) : null;
}

function extractSafeUrlHost(urlText: string): string {
  return extractSafeUrlHostOrNull(urlText) ?? '[redacted]';
}

/**
 * Sanitize `item_id` on the full raw string BEFORE 96-char truncation:
 * - Any leading or embedded URL -> `url:<host>` (or `''` if invalid/IP)
 * - Strips `?query` and `#fragment`
 * - Redacts email, SSN, phone, street address, keyed ZIP, and embedded ZIP+4
 * - Preserves valid 5-digit county FIPS (`48201`, `tx/48201`), slugs (`mail_rejection_rate`),
 *   sort tokens (`value:desc`), and valid hostnames (`ddk.spicygov.ai`)
 */
export function sanitizeItemId(raw: string | undefined): string {
  if (typeof raw !== 'string') return '';
  let text = raw.replace(CONTROL_CHARS_RE, ' ').trim().replace(/\s+/g, ' ');
  if (!text) return '';

  const urlMatch = URL_IN_TEXT_RE.exec(text);
  if (urlMatch) {
    return (extractSafeUrlHostOrNull(urlMatch[0]) ?? '').slice(0, 96);
  }

  const qCut = text.search(/[?#]/);
  if (qCut !== -1) text = text.slice(0, qCut).trim();
  if (!text) return '';

  text = text.replace(KEYED_ZIP_CI_RE, '$1$2xx').replace(EMBEDDED_ZIP4_RE, 'zip:$1xx');
  if (text.includes('@')) {
    text = text.replace(EMAIL_CI_RE, '[redacted]');
  }
  text = text
    .replace(SSN_DASH_RE, '[redacted]')
    .replace(SSN_PLAIN_RE, '[redacted]')
    .replace(PHONE_RE, '[redacted]')
    .replace(STREET_ADDR_CI_RE, (match, houseNum, middleTokens, suffix) =>
      redactStreetAddress(match, houseNum, middleTokens.toLowerCase(), suffix.toLowerCase()),
    )
    .replace(/\s+/g, ' ')
    .trim();

  return text.slice(0, 96).trimEnd();
}

function redactStreetAddress(match: string, _houseNum: string, middleTokens: string, suffix: string): string {
  if (AMBIGUOUS_STREET_SUFFIXES.has(suffix)) {
    const words = middleTokens.trim().split(/\s+/);
    if (words.some((word) => CIVIC_NON_STREET_WORDS.has(word))) {
      return match;
    }
  }
  return '[redacted]';
}

/**
 * Defense-in-depth query scrubber:
 * - standalone 5-digit or delimited 9-digit ZIP -> `zip:<3>xx`
 * - URL -> `url:<host>` (dropping credentials, paths, query, fragments, raw IPs)
 * - email / phone / SSN / street address -> `[redacted]`
 * - preserves civic phrases (`2024 polling place`, `2024 voter registration drive`) and place names
 */
export function scrubVoteQuery(raw: string): string {
  if (typeof raw !== 'string') return '';
  let text = raw.replace(CONTROL_CHARS_RE, ' ').trim().replace(/\s+/g, ' ').toLowerCase();
  if (!text) return '';

  const urlMatch = URL_IN_TEXT_RE.exec(text);
  if (urlMatch) {
    return extractSafeUrlHost(urlMatch[0]);
  }

  const zipMatch = STANDALONE_ZIP_RE.exec(text);
  if (zipMatch) {
    return `zip:${zipMatch[1]}xx`;
  }

  text = text.replace(KEYED_ZIP_RE, '$1$2xx').replace(EMBEDDED_ZIP4_RE, 'zip:$1xx');
  if (text.includes('@')) {
    text = text.replace(EMAIL_RE, '[redacted]');
  }
  text = text
    .replace(SSN_DASH_RE, '[redacted]')
    .replace(SSN_PLAIN_RE, '[redacted]')
    .replace(PHONE_RE, '[redacted]')
    .replace(STREET_ADDR_RE, redactStreetAddress)
    .replace(/\s+/g, ' ')
    .trim();

  return text.slice(0, 120).trimEnd();
}

/** Parameterize any `vote.civictechdc.org` pathname into a low-cardinality route template and public `item_id`. */
export function classifyVoteRoute(rawPathname: string): RouteClassification {
  let path = typeof rawPathname === 'string' ? rawPathname.trim() : '/';
  const cut = path.search(/[?#]/);
  if (cut !== -1) path = path.slice(0, cut);
  if (!path.startsWith('/')) path = `/${path}`;
  path = path.replace(/\/+/g, '/');
  if (path.endsWith('/index.html')) path = path.slice(0, -'/index.html'.length) || '/';
  else if (path.endsWith('.html')) path = path.slice(0, -'.html'.length) || '/';
  if (path.length > 1 && path.endsWith('/')) path = path.slice(0, -1);

  if (path === '/') {
    return { route_template: '/', item_id: '', surface: 'home' };
  }

  const parts = path.slice(1).split('/');
  const first = parts[0]!.toLowerCase();

  if (first === 'places') {
    if (parts.length === 1) return { route_template: '/places', item_id: '', surface: 'places' };
    const second = parts[1]!.toLowerCase();
    if (parts.length === 2 && second === 'zip') {
      return { route_template: '/places/zip', item_id: '', surface: 'places_zip' };
    }
    if (parts.length === 2 && second === 'compare') {
      return { route_template: '/places/compare', item_id: '', surface: 'places_compare' };
    }
    if (parts.length === 4 && parts[2]!.toLowerCase() === 'districts') {
      const state = STATE_ABBR_RE.test(second) ? second : '';
      const codeRaw = safeDecodeSegment(parts[3]!).toLowerCase();
      const code = DISTRICT_CODE_RE.test(codeRaw) ? codeRaw : '';
      return {
        route_template: '/places/:state/districts/:code',
        item_id: state && code ? `${state}-${code}` : '',
        surface: 'district',
      };
    }
    if (parts.length === 4 && parts[2]!.toLowerCase() === 'towns') {
      const idRaw = safeDecodeSegment(parts[3]!);
      return {
        route_template: '/places/:state/towns/:id',
        item_id: TOWN_ID_RE.test(idRaw) ? idRaw : '',
        surface: 'town',
      };
    }
    if (parts.length === 2) {
      return {
        route_template: '/places/:state',
        item_id: STATE_ABBR_RE.test(second) ? second : '',
        surface: 'state',
      };
    }
    if (parts.length === 3) {
      const fipsRaw = safeDecodeSegment(parts[2]!);
      return {
        route_template: '/places/:state/:fips',
        item_id: FIPS_RE.test(fipsRaw) ? fipsRaw : '',
        surface: 'county',
      };
    }
  }

  if (first === 'findings') {
    if (parts.length === 1) return { route_template: '/findings', item_id: '', surface: 'findings' };
    if (parts.length === 2) {
      const idRaw = safeDecodeSegment(parts[1]!);
      return {
        route_template: '/findings/:id',
        item_id: PUBLIC_SLUG_RE.test(idRaw) ? idRaw : '',
        surface: 'finding',
      };
    }
  }

  if (first === 'topics') {
    if (parts.length === 1) return { route_template: '/topics', item_id: '', surface: 'topics' };
    if (parts.length === 2) {
      const slugRaw = safeDecodeSegment(parts[1]!).toLowerCase();
      return {
        route_template: '/topics/:slug',
        item_id: PUBLIC_SLUG_RE.test(slugRaw) ? slugRaw : '',
        surface: 'topic',
      };
    }
  }

  if (first === 'questions') {
    if (parts.length === 1) return { route_template: '/questions', item_id: '', surface: 'topics' };
    if (parts.length === 2) {
      const slugRaw = safeDecodeSegment(parts[1]!).toLowerCase();
      return {
        route_template: '/questions/:slug',
        item_id: PUBLIC_SLUG_RE.test(slugRaw) ? slugRaw : '',
        surface: 'question',
      };
    }
  }

  if (first === 'data') {
    if (parts.length === 1) return { route_template: '/data', item_id: '', surface: 'data_library' };
    if (parts.length === 2) {
      const aliasRaw = safeDecodeSegment(parts[1]!);
      return {
        route_template: '/data/:alias',
        item_id: PUBLIC_SLUG_RE.test(aliasRaw) ? aliasRaw : '',
        surface: 'data_table',
      };
    }
  }

  if (parts.length === 1) {
    if (first === 'explore') return { route_template: '/explore', item_id: '', surface: 'explore' };
    if (first === 'wait-times') return { route_template: '/wait-times', item_id: '', surface: 'wait_times' };
    if (first === 'search') return { route_template: '/search', item_id: '', surface: 'search' };
    if (first === 'how-we-know') return { route_template: '/how-we-know', item_id: '', surface: 'method' };
    if (first === 'about') return { route_template: '/about', item_id: '', surface: 'about' };
  }

  return { route_template: '/not-found', item_id: '', surface: 'not_found' };
}

/**
 * Extract a validated public `item_id` from an internal vote.civictechdc.org link target.
 * Handles parameterized routes plus `/explore?measure=<slug>`, returning `''` for anything else.
 */
export function extractVoteTargetId(to: string): string {
  if (typeof to !== 'string' || !to.trim()) return '';
  const route = classifyVoteRoute(to);
  if (route.item_id) return route.item_id;
  if (route.route_template === '/explore') {
    const qIdx = to.indexOf('?');
    if (qIdx !== -1) {
      const hashIdx = to.indexOf('#', qIdx);
      const query = hashIdx === -1 ? to.slice(qIdx + 1) : to.slice(qIdx + 1, hashIdx);
      return sanitizePublicSlug(new URLSearchParams(query).get('measure'));
    }
  }
  return '';
}

/** Classify an outbound HTTP(S) link as a sister-site click (`cross_site`) or external source (`outbound_source`). */
export function classifyOutboundLink(href: string): OutboundClassification | null {
  if (typeof href !== 'string' || !href.trim()) return null;
  try {
    const parsed = new URL(href);
    if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') return null;
    const host = normalizePublicHost(parsed.hostname);
    if (!host || host === PROD_HOSTNAME) return null;
    return {
      action_name: isSisterHost(host) ? 'cross_site' : 'outbound_source',
      item_id: host.slice(0, 96),
    };
  } catch {
    return null;
  }
}

/** Map `document.referrer` to a coarse privacy-safe category (never emits raw URLs or paths). */
export function classifyReferrer(referrer: string): string {
  if (typeof referrer !== 'string' || !referrer.trim()) return 'direct';
  try {
    const host = normalizePublicHost(new URL(referrer).hostname);
    if (!host) return 'unknown';
    if (host === PROD_HOSTNAME) return 'internal';
    if (isSisterHost(host)) return 'sister';
    if (isSearchEngineHost(host)) return 'search';
    return 'external';
  } catch {
    return 'unknown';
  }
}

/** Ephemeral 16-char alphanumeric correlation ID linking `search` and `result_click` (never persisted). */
export function newSearchId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.getRandomValues === 'function') {
    const bytes = new Uint8Array(8);
    crypto.getRandomValues(bytes);
    let hex = '';
    for (const b of bytes) hex += b.toString(16).padStart(2, '0');
    return hex;
  }
  return `${Math.random().toString(36).slice(2, 10)}${Math.random().toString(36).slice(2, 10)}`.slice(0, 16);
}

function finiteNonNeg(value: number | undefined): number | undefined {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) return undefined;
  return Math.round(value);
}

function defaultGetHostname(): string | null {
  return typeof window !== 'undefined' && window.location ? window.location.hostname : null;
}

function defaultGetPathname(): string {
  return typeof window !== 'undefined' && window.location ? window.location.pathname : '/';
}

function defaultGetReferrer(): string {
  return typeof document !== 'undefined' ? document.referrer || '' : '';
}

function defaultSendBeacon(url: string, body: string): boolean {
  if (
    typeof window === 'undefined' ||
    window.location?.hostname !== PROD_HOSTNAME ||
    typeof navigator === 'undefined' ||
    typeof navigator.sendBeacon !== 'function'
  ) {
    return false;
  }
  return navigator.sendBeacon(url, body);
}

export interface SearchEventInput {
  surface: string;
  route_template?: string;
  query?: string;
  query_norm?: string;
  item_id?: string;
  engine_path: string;
  status: string;
  result_count?: number;
  latency_ms?: number;
  search_id?: string;
  filters?: string;
}

export interface ResultClickInput {
  surface?: string;
  route_template?: string;
  search_id?: string;
  rank: number;
  result_kind: VoteResultKind;
  item_id?: string;
  engine_path?: string;
  latency_ms?: number;
}

export interface ActionEventInput {
  surface: string;
  action_name: string;
  route_template?: string;
  item_id?: string;
  status?: string;
  filters?: string;
  result_count?: number;
  bytes?: number;
}

export interface DataPerfInput {
  surface: string;
  engine_path: string;
  route_template?: string;
  item_id?: string;
  status?: string;
  latency_ms: number;
  bytes?: number;
}

export interface ClientErrorInput {
  surface: string;
  action_name?: string;
  route_template?: string;
  item_id?: string;
  status?: string;
  http_status?: number;
}

/** Create a DI-friendly telemetry client gated strictly on `vote.civictechdc.org`. */
export function createTelemetry(deps: TelemetryDeps = {}) {
  const endpoint = deps.endpoint ?? TELEMETRY_ENDPOINT;
  const prodHostname = deps.prodHostname ?? PROD_HOSTNAME;
  const getHostname = deps.getHostname ?? defaultGetHostname;
  const getPathname = deps.getPathname ?? defaultGetPathname;
  const getReferrer = deps.getReferrer ?? defaultGetReferrer;
  const sendBeacon = deps.sendBeacon ?? defaultSendBeacon;
  const makeSearchId = deps.newId ?? newSearchId;

  function currentRoute(): RouteClassification {
    return classifyVoteRoute(getPathname());
  }

  function emit(payload: TelemetryEventPayload): boolean {
    try {
      if (getHostname() !== prodHostname) return false;
      const clean: TelemetryEventPayload = { event: payload.event };
      const surface = sanitizeText(payload.surface, 48);
      if (surface) clean.surface = surface;
      const routeTemplate = sanitizeText(payload.route_template, 96);
      if (routeTemplate) clean.route_template = routeTemplate;
      const itemId = sanitizeItemId(payload.item_id);
      if (itemId) clean.item_id = itemId;
      if (payload.event === 'search' && typeof payload.query_norm === 'string') {
        const scrubbed = scrubVoteQuery(payload.query_norm);
        if (scrubbed) clean.query_norm = scrubbed;
      }
      const enginePath = sanitizeText(payload.engine_path, 40);
      if (enginePath) clean.engine_path = enginePath;
      const resultKind = sanitizeText(payload.result_kind, 32);
      if (resultKind) clean.result_kind = resultKind;
      const actionName = sanitizeText(payload.action_name, 40);
      if (actionName) clean.action_name = actionName;
      const status = sanitizeText(payload.status, 32);
      if (status) clean.status = status;
      const searchId = sanitizeSearchId(payload.search_id);
      if (searchId) clean.search_id = searchId;
      if (typeof payload.filters === 'string') {
        const scrubbedFilters = scrubVoteQuery(payload.filters);
        if (scrubbedFilters) clean.filters = scrubbedFilters;
      }
      const referrerKind = sanitizeText(payload.referrer_kind, 64);
      if (referrerKind) clean.referrer_kind = referrerKind;

      const latencyMs = finiteNonNeg(payload.latency_ms);
      if (latencyMs !== undefined) clean.latency_ms = latencyMs;
      const resultCount = finiteNonNeg(payload.result_count);
      if (resultCount !== undefined) clean.result_count = resultCount;
      const rank = finiteNonNeg(payload.rank);
      if (rank !== undefined && rank > 0) clean.rank = rank;
      const bytes = finiteNonNeg(payload.bytes);
      if (bytes !== undefined) clean.bytes = bytes;
      const httpStatus = finiteNonNeg(payload.http_status);
      if (httpStatus !== undefined && httpStatus <= 999) clean.http_status = httpStatus;

      return Boolean(sendBeacon(endpoint, JSON.stringify(clean)));
    } catch {
      return false;
    }
  }

  function trackViewOpen(pathname?: string): boolean {
    const route = classifyVoteRoute(pathname ?? getPathname());
    return emit({
      event: 'view_open',
      surface: route.surface,
      route_template: route.route_template,
      item_id: route.item_id,
      referrer_kind: classifyReferrer(getReferrer()),
    });
  }

  function trackSearch(input: SearchEventInput): boolean {
    const fallbackRoute = currentRoute();
    return emit({
      event: 'search',
      surface: input.surface,
      route_template: input.route_template ?? fallbackRoute.route_template,
      item_id: input.item_id,
      query_norm: input.query_norm ?? input.query,
      engine_path: input.engine_path,
      status: input.status,
      result_count: input.result_count,
      latency_ms: input.latency_ms,
      search_id: input.search_id,
      filters: input.filters,
    });
  }

  function trackResultClick(input: ResultClickInput): boolean {
    const fallbackRoute = currentRoute();
    return emit({
      event: 'result_click',
      surface: input.surface ?? 'search',
      route_template: input.route_template ?? fallbackRoute.route_template,
      search_id: input.search_id,
      rank: input.rank,
      result_kind: input.result_kind,
      item_id: input.item_id,
      engine_path: input.engine_path,
      latency_ms: input.latency_ms,
    });
  }

  function trackAction(input: ActionEventInput): boolean {
    const fallbackRoute = currentRoute();
    return emit({
      event: 'action',
      surface: input.surface,
      route_template: input.route_template ?? fallbackRoute.route_template,
      action_name: input.action_name,
      item_id: input.item_id,
      status: input.status,
      filters: input.filters,
      result_count: input.result_count,
      bytes: input.bytes,
    });
  }

  function trackOutboundClick(
    href: string,
    surface: string,
    extra: { route_template?: string; filters?: string } = {},
  ): boolean {
    const target = classifyOutboundLink(href);
    if (!target) return false;
    return trackAction({
      surface,
      route_template: extra.route_template,
      action_name: target.action_name,
      item_id: target.item_id,
      filters: extra.filters,
    });
  }

  function trackDataPerf(input: DataPerfInput): boolean {
    const fallbackRoute = currentRoute();
    return emit({
      event: 'data_perf',
      surface: input.surface,
      route_template: input.route_template ?? fallbackRoute.route_template,
      item_id: input.item_id ?? fallbackRoute.item_id,
      engine_path: input.engine_path,
      status: input.status ?? 'ok',
      latency_ms: input.latency_ms,
      bytes: input.bytes,
    });
  }

  function trackClientError(input: ClientErrorInput): boolean {
    const fallbackRoute = currentRoute();
    return emit({
      event: 'client_error',
      surface: input.surface,
      route_template: input.route_template ?? fallbackRoute.route_template,
      item_id: input.item_id ?? fallbackRoute.item_id,
      action_name: input.action_name,
      status: input.status ?? 'error',
      http_status: input.http_status,
    });
  }

  return {
    emit,
    newSearchId: makeSearchId,
    trackViewOpen,
    trackSearch,
    trackResultClick,
    trackAction,
    trackOutboundClick,
    trackDataPerf,
    trackClientError,
  };
}

const defaultTelemetry = createTelemetry();

export const trackViewOpen = defaultTelemetry.trackViewOpen;
export const trackSearch = defaultTelemetry.trackSearch;
export const trackResultClick = defaultTelemetry.trackResultClick;
export const trackAction = defaultTelemetry.trackAction;
export const trackOutboundClick = defaultTelemetry.trackOutboundClick;
export const trackDataPerf = defaultTelemetry.trackDataPerf;
export const trackClientError = defaultTelemetry.trackClientError;
