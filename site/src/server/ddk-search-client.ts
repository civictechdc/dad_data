// Optional live client for eavs-clc ddk-search-graph-v2 row search, exact-key resolve,
// and bounded graph neighbor queries with fail-open fallback to the static search index.

import { DDK_CATALOG_ID, DDK_VIEWER_ORIGIN } from './catalog.js';
import type { SearchResponse } from './types.js';

export const DDK_SEARCH_SCHEMA_VERSION = 'ddk-search-graph-v2';
export const DEFAULT_DDK_SEARCH_TIMEOUT_MS = 4_000;
export const DEFAULT_DDK_SEARCH_USER_AGENT = 'DataAndDemocracy-EAVS/1.0';
const MAX_LIMIT = 50;
const DEFAULT_LIMIT = 10;
const CATALOG_ID_RE = /^[a-z0-9][a-z0-9_-]{0,63}$/;
const SAFE_SLUG_RE = /^[a-z0-9][a-z0-9._:-]{0,127}$/i;
const IPV4_RE = /^(?:\d{1,3}\.){3}\d{1,3}$/;
const NUMERIC_HOST_RE = /^(?:\d+|0x[0-9a-f]+)$/i;
const DNS_LABEL_RE = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;
const PUBLIC_TLD_RE = /^[a-z]{2,63}$/;

export const DDK_ALLOWED_SEARCH_ORIGINS: ReadonlySet<string> = new Set([DDK_VIEWER_ORIGIN]);

export interface IndexedTablePolicy {
  readonly facets: readonly string[];
  readonly metadataFields: readonly string[];
}

export interface ExactKeyTablePolicy {
  readonly indexNames: readonly string[];
  readonly payloadFields: readonly string[];
}

/** Exact 12 live indexed row-search tables from eavs-clc-index-profile.json (positive allowlist). */
export const EAVS_ROW_SEARCH_TABLES: Readonly<Record<string, IndexedTablePolicy>> = {
  'dim-state': {
    facets: ['is_territory', 'has_county_election_admin'],
    metadataFields: ['State_Abbr', 'state_fips', 'eavs_reporting_grain', 'admin_authority_grain'],
  },
  'dim-county-2022': {
    facets: ['State_Abbr', 'is_ct_planning_region'],
    metadataFields: ['county_fips_2022', 'State_Abbr', 'state_fips', 'is_ct_planning_region'],
  },
  'dim-county-2020': {
    facets: ['State_Abbr', 'is_ct_legacy_county'],
    metadataFields: ['county_fips_2020', 'State_Abbr', 'state_fips', 'is_ct_legacy_county'],
  },
  'dim-cd-119': {
    facets: ['State_Abbr'],
    metadataFields: ['cd_geoid_119', 'State_Abbr', 'state_fips', 'cd_code'],
  },
  timeseries: {
    facets: ['State_Abbr', 'Year'],
    metadataFields: ['eavs_row_id', 'FIPSCode', 'county_fips', 'State_Abbr', 'Year'],
  },
  'verified-voting-2024': {
    facets: ['State_Abbr', 'verifier_has_paperless_dre'],
    metadataFields: ['Year', 'State_Abbr', 'fips_10_digit', 'verifier_primary_manufacturer', 'verifier_has_paperless_dre'],
  },
  'purcell-litigation-cases': {
    facets: ['State_Abbr', 'court_level', 'purcell_mentioned_flag', 'is_voting_rights_case'],
    metadataFields: ['case_uid', 'State_Abbr', 'court_name', 'docket_number', 'Year', 'status'],
  },
  'law-in-force-events': {
    facets: ['State_Abbr', 'policy', 'is_judicial_override'],
    metadataFields: ['event_id', 'State_Abbr', 'policy', 'value', 'effective_date', 'end_date'],
  },
  'irs-990-funder-filings-summary': {
    facets: ['form_type', 'tax_year'],
    metadataFields: ['summary_uid', 'funder_ein', 'tax_year', 'form_type', 'xml_grants_extracted_usd'],
  },
  'irs-990-election-grants-2021-2025': {
    facets: ['recipient_state', 'tax_year', 'is_government_grantee'],
    metadataFields: ['grant_uid', 'funder_ein', 'recipient_ein', 'county_fips_2022', 'tax_year', 'total_grant_usd'],
  },
  'usps-fast-facility-routing-2026': {
    facets: ['state_abbr', 'is_rto_gt50mi_corridor', 'is_cross_state_processing'],
    metadataFields: [
      'zip5',
      'zip3',
      'primary_county_fips_2022',
      'state_abbr',
      'processing_facility_tier',
      'distance_to_processing_miles',
    ],
  },
  'verified-voting-audit-recount-laws': {
    facets: ['State_Abbr', 'rla_authorized_or_required_flag', 'audit_statute_required_flag'],
    metadataFields: ['State_Abbr', 'audit_statute_required_flag', 'rla_authorized_or_required_flag', 'audit_binding_flag'],
  },
};

/** Exact 13 live exact-key lookup tables from eavs-clc-index-profile.json (positive allowlist). */
export const EAVS_EXACT_KEY_TABLES: Readonly<Record<string, ExactKeyTablePolicy>> = {
  'dim-state': {
    indexNames: ['by_State_Abbr', 'by_state_fips'],
    payloadFields: ['State_Abbr', 'state_fips', 'state_full', 'ocd_id', 'is_territory', 'eavs_reporting_grain', 'admin_authority_grain'],
  },
  'dim-county-2022': {
    indexNames: ['by_county_fips_2022', 'by_State_Abbr'],
    payloadFields: ['county_fips_2022', 'state_fips', 'State_Abbr', 'county_name', 'is_ct_planning_region', 'eavs_reporting_grain'],
  },
  'dim-county-2020': {
    indexNames: ['by_county_fips_2020', 'by_State_Abbr'],
    payloadFields: ['county_fips_2020', 'state_fips', 'State_Abbr', 'county_name', 'is_ct_legacy_county'],
  },
  'dim-cd-118': {
    indexNames: ['by_cd_geoid_118', 'by_State_Abbr'],
    payloadFields: ['cd_geoid_118', 'cd_name', 'State_Abbr', 'state_fips', 'cd_code'],
  },
  'dim-cd-119': {
    indexNames: ['by_cd_geoid_119', 'by_State_Abbr'],
    payloadFields: ['cd_geoid_119', 'cd_name', 'State_Abbr', 'state_fips', 'cd_code'],
  },
  'dim-cd-120': {
    indexNames: ['by_cd_geoid_120', 'by_State_Abbr'],
    payloadFields: ['cd_geoid_120', 'cd_name', 'State_Abbr', 'state_fips', 'cd_code'],
  },
  timeseries: {
    indexNames: ['by_eavs_row_id', 'by_FIPSCode', 'by_county_fips'],
    payloadFields: ['eavs_row_id', 'Year', 'State_Abbr', 'FIPSCode', 'county_fips', 'Jurisdiction_Name'],
  },
  'transparency-scorecard-jurisdiction': {
    indexNames: ['by_eavs_row_id', 'by_county_fips'],
    payloadFields: ['eavs_row_id', 'Year', 'State_Abbr', 'FIPSCode', 'county_fips', 'Jurisdiction_Name', 'completeness_tier'],
  },
  'usps-rto-county-exposure-2026': {
    indexNames: ['by_county_fips_2022', 'by_State_Abbr'],
    payloadFields: ['county_fips_2022', 'State_Abbr', 'county_name', 'rto_postmark_lag_risk_tier', 'primary_processing_facility_name'],
  },
  'verified-voting-2024': {
    indexNames: ['by_fips_10_digit', 'by_State_Abbr'],
    payloadFields: ['Year', 'State_Abbr', 'fips_10_digit', 'verifier_jurisdiction', 'verifier_primary_manufacturer', 'verifier_has_paperless_dre'],
  },
  'usps-fast-facility-routing-2026': {
    indexNames: ['by_zip5', 'by_primary_county_fips_2022'],
    payloadFields: ['zip5', 'zip3', 'primary_county_fips_2022', 'state_abbr', 'processing_facility_name', 'processing_facility_tier'],
  },
  'irs-990-funder-filings-summary': {
    indexNames: ['by_funder_ein'],
    payloadFields: ['summary_uid', 'funder_ein', 'funder_name', 'tax_year', 'form_type'],
  },
  'purcell-litigation-cases': {
    indexNames: ['by_case_uid', 'by_State_Abbr'],
    payloadFields: ['case_uid', 'State_Abbr', 'case_name', 'court_name', 'Year', 'status'],
  },
};

const FORBIDDEN_KEY_RE =
  /(?:^|_)(?:suppressed|all_suppressed|is_suppressed|k_suppressed|disclosure_suppressed|small_cell|cell_count|disclosure_cell_n|voter_id|ncid|ssn|social_security|home_address|street_address|residential_address|personal_email|email|phone|dob|date_of_birth|birth_date)(?:$|_)/i;
const SUPPRESSED_MARKER_RE = /^(?:ALL_SUPPRESSED|SUPPRESSED|<\s*11)$/i;
const SMALL_CELL_COUNT_KEY_RE = /(?:^|_)(?:cell_count|disclosure_cell_n|k|n_voters|voter_count)$/i;
const KEY_ENCODINGS = new Set(['raw', 'at', 'hex', 'colon']);
const GRAPH_DIRECTIONS = new Set(['out', 'in', 'both']);

export type DdkScalar = string | number | boolean | null;

export interface DdkSearchRowHit {
  dataset: string;
  key: Array<string | number>;
  title: string;
  date: string | null;
  link: string | null;
  score: number | null;
  snippet: string | null;
  facets: Record<string, DdkScalar>;
  metadata: Record<string, DdkScalar>;
}

export interface DdkLiveSearchPayload {
  source: typeof DDK_SEARCH_SCHEMA_VERSION;
  catalogId: string;
  rows: DdkSearchRowHit[];
  more: boolean;
  nextCursor: string | null;
  degraded: boolean;
}

export interface DdkRowSearchRequest {
  query: string;
  dataset?: string;
  limit?: number;
  page?: number;
  matching?: 'all' | 'any';
  filters?: Record<string, string[]>;
  dateRange?: { from?: string; to?: string; field?: string };
  method?: 'GET' | 'POST';
}

export interface DdkRowSearchResult {
  mode: 'live' | 'static_fallback';
  ok: boolean;
  source: typeof DDK_SEARCH_SCHEMA_VERSION;
  catalogId: string;
  rows: DdkSearchRowHit[];
  more: boolean;
  nextCursor: string | null;
  degraded: boolean;
  reason?: string;
  status?: number;
}

export interface DdkResolveRequest {
  dataset: string;
  indexName?: string;
  key: string | number | Array<string | number>;
  keyEncoding?: 'raw' | 'at' | 'hex' | 'colon';
  limit?: number;
}

export interface DdkResolveMatch {
  dataset: string;
  matchedKey: Array<string | number>;
  recordStatus: string | null;
  ambiguous: boolean;
  successorKey: Array<string | number> | null;
  payload: Record<string, DdkScalar>;
}

export interface DdkResolveResult {
  mode: 'live' | 'static_fallback';
  ok: boolean;
  source: typeof DDK_SEARCH_SCHEMA_VERSION;
  catalogId: string;
  matches: DdkResolveMatch[];
  more: boolean;
  degraded: boolean;
  reason?: string;
  status?: number;
}

export interface DdkGraphNodeRef {
  dataset: string;
  key: Array<string | number>;
}

export interface DdkGraphNeighborsRequest {
  node: DdkGraphNodeRef;
  direction?: 'out' | 'in' | 'both';
  edgeIds?: string[];
  currentOnly?: boolean;
  asOfYear?: number | null;
  limit?: number;
  cursor?: string | null;
}

export interface DdkGraphNeighbor {
  edgeId: string;
  direction: 'out' | 'in' | 'both';
  target: {
    dataset: string;
    key: Array<string | number>;
    external: boolean;
    externalCatalog?: string;
  };
  edgeState: {
    current: boolean;
    asserted: boolean;
    conflict: boolean;
    quarantined: boolean;
  };
  startYear: number | null;
  endYear: number | null;
  weight: number | null;
}

export interface DdkGraphNeighborsResult {
  mode: 'live' | 'static_fallback';
  ok: boolean;
  source: typeof DDK_SEARCH_SCHEMA_VERSION;
  catalogId: string;
  neighbors: DdkGraphNeighbor[];
  more: boolean;
  nextCursor: string | null;
  degraded: boolean;
  reason?: string;
  status?: number;
}

export interface DdkSearchClientOptions {
  origin?: string;
  catalogId?: string;
  timeoutMs?: number;
  enabled?: boolean;
  fetchImpl?: typeof fetch;
  userAgent?: string;
  allowedOrigins?: ReadonlySet<string>;
}

export function isLiveDdkSearchEnabled(env: NodeJS.ProcessEnv = process.env): boolean {
  const raw = env.DDK_LIVE_SEARCH?.trim().toLowerCase();
  return raw === '1' || raw === 'true';
}

/** Validates an HTTPS DDK search origin against strict canonical host and allowlist rules. */
export function validateDdkOrigin(
  rawOrigin: string,
  allowedOrigins: ReadonlySet<string> = DDK_ALLOWED_SEARCH_ORIGINS,
): string {
  if (typeof rawOrigin !== 'string' || !rawOrigin.trim()) {
    throw new Error('DDK search origin must be a non-empty HTTPS URL');
  }
  let parsed: URL;
  try {
    parsed = new URL(rawOrigin);
  } catch {
    throw new Error(`Invalid DDK search origin URL: ${rawOrigin}`);
  }
  if (parsed.protocol !== 'https:') {
    throw new Error(`DDK search origin must use https:, got ${parsed.protocol}`);
  }
  if (parsed.username || parsed.password) {
    throw new Error('DDK search origin must not embed credentials');
  }
  if (parsed.search || parsed.hash) {
    throw new Error('DDK search origin must not include query strings or fragments');
  }
  if (parsed.pathname !== '/' && parsed.pathname !== '') {
    throw new Error(`DDK search origin must not include a path: ${parsed.pathname}`);
  }
  const host = parsed.hostname.toLowerCase();
  if (
    host === 'localhost' ||
    host.endsWith('.localhost') ||
    host.startsWith('[') ||
    IPV4_RE.test(host) ||
    NUMERIC_HOST_RE.test(host)
  ) {
    throw new Error(`DDK search origin must use a public DNS hostname: ${host}`);
  }
  const labels = host.split('.');
  if (
    labels.length < 2 ||
    !labels.every((lbl) => DNS_LABEL_RE.test(lbl)) ||
    !PUBLIC_TLD_RE.test(labels[labels.length - 1]!)
  ) {
    throw new Error(`DDK search origin hostname is invalid: ${host}`);
  }
  const canonical = parsed.origin;
  if (!allowedOrigins.has(canonical)) {
    throw new Error(`DDK search origin is not allowlisted: ${canonical}`);
  }
  return canonical;
}

function sanitizeSafeExternalUrl(raw: unknown): string | null {
  if (typeof raw !== 'string') return null;
  const trimmed = raw.trim();
  if (!trimmed) return null;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') return null;
    if (parsed.username || parsed.password) return null;
    return parsed.href;
  } catch {
    return null;
  }
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function clampLimit(limit: number | undefined): number {
  if (limit === undefined || !Number.isFinite(limit)) return DEFAULT_LIMIT;
  return Math.max(1, Math.min(MAX_LIMIT, Math.trunc(limit)));
}

function toScalar(value: unknown): DdkScalar | undefined {
  if (value === null) return null;
  if (typeof value === 'string' || typeof value === 'boolean') return value;
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  return undefined;
}

function isKeyPart(value: unknown): value is string | number {
  return (
    (typeof value === 'string' && value.length > 0) ||
    (typeof value === 'number' && Number.isSafeInteger(value))
  );
}

/** Rejects any raw record carrying forbidden PII/suppression keys or small-cell (< 11) disclosure markers. */
function hasDisallowedPrivacySignal(rawRecord: Record<string, unknown>): boolean {
  for (const [key, val] of Object.entries(rawRecord)) {
    if (FORBIDDEN_KEY_RE.test(key)) return true;
    if (typeof val === 'string' && SUPPRESSED_MARKER_RE.test(val.trim())) return true;
    if (
      SMALL_CELL_COUNT_KEY_RE.test(key) &&
      typeof val === 'number' &&
      Number.isFinite(val) &&
      val > 0 &&
      val < 11
    ) {
      return true;
    }
  }
  return false;
}

function projectAllowlistedFields(
  source: unknown,
  allowedKeys: readonly string[],
): { ok: true; fields: Record<string, DdkScalar> } | { ok: false } {
  if (!isObject(source)) return { ok: true, fields: {} };
  if (hasDisallowedPrivacySignal(source)) return { ok: false };
  const out: Record<string, DdkScalar> = {};
  for (const key of allowedKeys) {
    if (!Object.prototype.hasOwnProperty.call(source, key)) continue;
    if (FORBIDDEN_KEY_RE.test(key)) return { ok: false };
    const scalar = toScalar(source[key]);
    if (scalar === undefined) continue;
    if (typeof scalar === 'string' && SUPPRESSED_MARKER_RE.test(scalar.trim())) {
      return { ok: false };
    }
    out[key] = scalar;
  }
  return { ok: true, fields: out };
}

function sanitizeRowHit(raw: unknown): DdkSearchRowHit | null {
  if (!isObject(raw)) return null;
  const dataset = typeof raw.dataset === 'string' ? raw.dataset.trim() : '';
  const policy = EAVS_ROW_SEARCH_TABLES[dataset];
  if (!policy) return null;
  if (hasDisallowedPrivacySignal(raw)) return null;
  const key = Array.isArray(raw.key) && raw.key.length > 0 && raw.key.every(isKeyPart) ? raw.key : null;
  if (!key) return null;
  const facetsRes = projectAllowlistedFields(raw.facets, policy.facets);
  const metaRes = projectAllowlistedFields(raw.metadata, policy.metadataFields);
  if (!facetsRes.ok || !metaRes.ok) return null;

  const title = typeof raw.title === 'string' ? raw.title.trim() : '';
  if (!title || SUPPRESSED_MARKER_RE.test(title)) return null;
  let snippet: string | null = null;
  if (typeof raw.snippet === 'string') {
    snippet = raw.snippet.trim() || null;
  } else if (isObject(raw.snippet) && typeof raw.snippet.text === 'string') {
    snippet = raw.snippet.text.trim() || null;
  }
  if (snippet && SUPPRESSED_MARKER_RE.test(snippet)) return null;

  return {
    dataset,
    key,
    title,
    date: typeof raw.date === 'string' && raw.date.trim() ? raw.date.trim() : null,
    link: sanitizeSafeExternalUrl(raw.link),
    score: typeof raw.score === 'number' && Number.isFinite(raw.score) ? raw.score : null,
    snippet,
    facets: facetsRes.fields,
    metadata: metaRes.fields,
  };
}

function sanitizeResolveMatch(raw: unknown): DdkResolveMatch | null {
  if (!isObject(raw)) return null;
  const dataset = typeof raw.dataset === 'string' ? raw.dataset.trim() : '';
  const policy = EAVS_EXACT_KEY_TABLES[dataset];
  if (!policy) return null;
  if (hasDisallowedPrivacySignal(raw)) return null;
  const matchedKey =
    Array.isArray(raw.matchedKey) && raw.matchedKey.length > 0 && raw.matchedKey.every(isKeyPart)
      ? raw.matchedKey
      : null;
  if (!matchedKey) return null;
  const payloadRes = projectAllowlistedFields(raw.payload, policy.payloadFields);
  if (!payloadRes.ok) return null;
  const successorKey =
    Array.isArray(raw.successorKey) && raw.successorKey.every(isKeyPart) ? raw.successorKey : null;
  return {
    dataset,
    matchedKey,
    recordStatus: typeof raw.recordStatus === 'string' ? raw.recordStatus : null,
    ambiguous: raw.ambiguous === true,
    successorKey,
    payload: payloadRes.fields,
  };
}

function sanitizeGraphNeighbor(raw: unknown): DdkGraphNeighbor | null {
  if (!isObject(raw) || !isObject(raw.target) || !isObject(raw.edgeState)) return null;
  const edgeId = typeof raw.edgeId === 'string' ? raw.edgeId.trim() : '';
  const direction = typeof raw.direction === 'string' ? raw.direction : '';
  const dataset = typeof raw.target.dataset === 'string' ? raw.target.dataset.trim() : '';
  if (!edgeId || !GRAPH_DIRECTIONS.has(direction) || !dataset || !SAFE_SLUG_RE.test(dataset)) {
    return null;
  }
  const key =
    Array.isArray(raw.target.key) && raw.target.key.length > 0 && raw.target.key.every(isKeyPart)
      ? raw.target.key
      : null;
  if (!key) return null;
  const externalCatalog =
    typeof raw.target.externalCatalog === 'string' && raw.target.externalCatalog.trim()
      ? raw.target.externalCatalog.trim()
      : undefined;
  return {
    edgeId,
    direction: direction as DdkGraphNeighbor['direction'],
    target: {
      dataset,
      key,
      external: raw.target.external === true,
      ...(externalCatalog ? { externalCatalog } : {}),
    },
    edgeState: {
      current: raw.edgeState.current === true,
      asserted: raw.edgeState.asserted === true,
      conflict: raw.edgeState.conflict === true,
      quarantined: raw.edgeState.quarantined === true,
    },
    startYear: typeof raw.startYear === 'number' && Number.isInteger(raw.startYear) ? raw.startYear : null,
    endYear: typeof raw.endYear === 'number' && Number.isInteger(raw.endYear) ? raw.endYear : null,
    weight: typeof raw.weight === 'number' && Number.isFinite(raw.weight) ? raw.weight : null,
  };
}

function failureReason(error: unknown): string {
  if (typeof error === 'object' && error !== null && 'name' in error) {
    const name = String((error as { name?: unknown }).name);
    if (name === 'TimeoutError' || name === 'AbortError') return 'timeout';
  }
  return 'network_error';
}

export function createDdkSearchClient(options: DdkSearchClientOptions = {}) {
  const origin = validateDdkOrigin(
    options.origin ?? DDK_VIEWER_ORIGIN,
    options.allowedOrigins ?? DDK_ALLOWED_SEARCH_ORIGINS,
  );
  const catalogId = options.catalogId ?? DDK_CATALOG_ID;
  if (!CATALOG_ID_RE.test(catalogId)) {
    throw new Error(`Invalid DDK catalogId: ${catalogId}`);
  }
  const timeoutMs =
    options.timeoutMs !== undefined && Number.isFinite(options.timeoutMs) && options.timeoutMs > 0
      ? options.timeoutMs
      : DEFAULT_DDK_SEARCH_TIMEOUT_MS;
  const enabled = options.enabled ?? false;
  const fetchImpl = options.fetchImpl ?? globalThis.fetch;
  const userAgent = options.userAgent ?? DEFAULT_DDK_SEARCH_USER_AGENT;

  async function requestJson(
    url: string,
    init: { method: 'GET' | 'POST'; body?: unknown },
  ): Promise<{ ok: true; data: Record<string, unknown> } | { ok: false; reason: string; status?: number }> {
    try {
      const headers: Record<string, string> = {
        Accept: 'application/json',
        'User-Agent': userAgent,
      };
      const reqInit: RequestInit = {
        method: init.method,
        headers,
        signal: AbortSignal.timeout(timeoutMs),
      };
      if (init.method === 'POST') {
        headers['Content-Type'] = 'application/json';
        reqInit.body = JSON.stringify(init.body ?? {});
      }
      const res = await fetchImpl(url, reqInit);
      if (!res.ok) {
        return { ok: false, reason: `http_${res.status}`, status: res.status };
      }
      const parsed: unknown = await res.json();
      if (!isObject(parsed)) {
        return { ok: false, reason: 'invalid_json_shape', status: res.status };
      }
      return { ok: true, data: parsed };
    } catch (err) {
      return { ok: false, reason: failureReason(err) };
    }
  }

  async function searchRows(req: DdkRowSearchRequest): Promise<DdkRowSearchResult> {
    const baseFallback = (reason: string, degraded: boolean, status?: number): DdkRowSearchResult => ({
      mode: 'static_fallback',
      ok: false,
      source: DDK_SEARCH_SCHEMA_VERSION,
      catalogId,
      rows: [],
      more: false,
      nextCursor: null,
      degraded,
      reason,
      ...(status !== undefined ? { status } : {}),
    });

    if (!enabled) return baseFallback('disabled', false);
    const query = req.query.trim();
    if (!query) return baseFallback('empty_query', false);
    if (req.dataset !== undefined && !EAVS_ROW_SEARCH_TABLES[req.dataset]) {
      return baseFallback('invalid_dataset', false);
    }
    const limit = clampLimit(req.limit);
    const usePost =
      req.method === 'POST' ||
      (req.method === undefined && (req.filters !== undefined || req.dateRange !== undefined));

    let resp: { ok: true; data: Record<string, unknown> } | { ok: false; reason: string; status?: number };
    if (usePost) {
      resp = await requestJson(`${origin}/api/search`, {
        method: 'POST',
        body: {
          catalogId,
          query,
          ...(req.dataset ? { dataset: req.dataset } : {}),
          limit,
          ...(req.page !== undefined ? { page: Math.max(1, Math.trunc(req.page)) } : {}),
          ...(req.matching ? { matching: req.matching } : {}),
          ...(req.filters ? { filters: req.filters } : {}),
          ...(req.dateRange ? { dateRange: req.dateRange } : {}),
        },
      });
    } else {
      const sp = new URLSearchParams({ catalogId, q: query, limit: String(limit) });
      if (req.dataset) sp.set('dataset', req.dataset);
      if (req.page !== undefined) sp.set('page', String(Math.max(1, Math.trunc(req.page))));
      if (req.matching) sp.set('matching', req.matching);
      resp = await requestJson(`${origin}/api/search?${sp.toString()}`, { method: 'GET' });
    }

    if (!resp.ok) return baseFallback(resp.reason, true, resp.status);
    if (!Array.isArray(resp.data.rows)) return baseFallback('invalid_rows_field', true);
    const rows: DdkSearchRowHit[] = [];
    for (const item of resp.data.rows) {
      const hit = sanitizeRowHit(item);
      if (hit) rows.push(hit);
    }
    return {
      mode: 'live',
      ok: true,
      source: DDK_SEARCH_SCHEMA_VERSION,
      catalogId,
      rows,
      more: resp.data.more === true,
      nextCursor: typeof resp.data.nextCursor === 'string' ? resp.data.nextCursor : null,
      degraded: resp.data.degraded === true,
    };
  }

  async function resolveExactKey(req: DdkResolveRequest): Promise<DdkResolveResult> {
    const baseFallback = (reason: string, degraded: boolean, status?: number): DdkResolveResult => ({
      mode: 'static_fallback',
      ok: false,
      source: DDK_SEARCH_SCHEMA_VERSION,
      catalogId,
      matches: [],
      more: false,
      degraded,
      reason,
      ...(status !== undefined ? { status } : {}),
    });

    if (!enabled) return baseFallback('disabled', false);
    const policy = EAVS_EXACT_KEY_TABLES[req.dataset];
    if (!policy) return baseFallback('invalid_dataset', false);
    if (req.indexName !== undefined && !policy.indexNames.includes(req.indexName)) {
      return baseFallback('invalid_index_name', false);
    }
    if (!req.indexName) return baseFallback('missing_index_name', false);
    const keyValid =
      isKeyPart(req.key) || (Array.isArray(req.key) && req.key.length > 0 && req.key.every(isKeyPart));
    if (!keyValid) return baseFallback('invalid_key', false);
    if (req.keyEncoding !== undefined && !KEY_ENCODINGS.has(req.keyEncoding)) {
      return baseFallback('invalid_key_encoding', false);
    }

    const resp = await requestJson(`${origin}/api/resolve`, {
      method: 'POST',
      body: {
        catalogId,
        dataset: req.dataset,
        indexName: req.indexName,
        key: req.key,
        ...(req.keyEncoding ? { keyEncoding: req.keyEncoding } : {}),
        limit: clampLimit(req.limit),
      },
    });
    if (!resp.ok) return baseFallback(resp.reason, true, resp.status);
    if (!Array.isArray(resp.data.matches)) return baseFallback('invalid_matches_field', true);
    const matches: DdkResolveMatch[] = [];
    for (const item of resp.data.matches) {
      const m = sanitizeResolveMatch(item);
      if (m) matches.push(m);
    }
    return {
      mode: 'live',
      ok: true,
      source: DDK_SEARCH_SCHEMA_VERSION,
      catalogId,
      matches,
      more: resp.data.more === true,
      degraded: resp.data.degraded === true,
    };
  }

  async function graphNeighbors(req: DdkGraphNeighborsRequest): Promise<DdkGraphNeighborsResult> {
    const baseFallback = (reason: string, degraded: boolean, status?: number): DdkGraphNeighborsResult => ({
      mode: 'static_fallback',
      ok: false,
      source: DDK_SEARCH_SCHEMA_VERSION,
      catalogId,
      neighbors: [],
      more: false,
      nextCursor: null,
      degraded,
      reason,
      ...(status !== undefined ? { status } : {}),
    });

    if (!enabled) return baseFallback('disabled', false);
    if (
      !SAFE_SLUG_RE.test(req.node.dataset) ||
      !Array.isArray(req.node.key) ||
      req.node.key.length === 0 ||
      !req.node.key.every(isKeyPart)
    ) {
      return baseFallback('invalid_node', false);
    }
    if (req.direction !== undefined && !GRAPH_DIRECTIONS.has(req.direction)) {
      return baseFallback('invalid_direction', false);
    }

    const resp = await requestJson(`${origin}/api/graph`, {
      method: 'POST',
      body: {
        catalogId,
        action: 'neighbors',
        node: req.node,
        ...(req.direction ? { direction: req.direction } : {}),
        ...(req.edgeIds ? { edgeIds: req.edgeIds } : {}),
        ...(req.currentOnly !== undefined ? { currentOnly: req.currentOnly } : {}),
        ...(req.asOfYear !== undefined ? { asOfYear: req.asOfYear } : {}),
        limit: clampLimit(req.limit),
        ...(req.cursor !== undefined ? { cursor: req.cursor } : {}),
      },
    });
    if (!resp.ok) return baseFallback(resp.reason, true, resp.status);
    if (!Array.isArray(resp.data.neighbors)) return baseFallback('invalid_neighbors_field', true);
    const neighbors: DdkGraphNeighbor[] = [];
    for (const item of resp.data.neighbors) {
      const n = sanitizeGraphNeighbor(item);
      if (n) neighbors.push(n);
    }
    return {
      mode: 'live',
      ok: true,
      source: DDK_SEARCH_SCHEMA_VERSION,
      catalogId,
      neighbors,
      more: resp.data.more === true,
      nextCursor: typeof resp.data.nextCursor === 'string' ? resp.data.nextCursor : null,
      degraded: resp.data.degraded === true,
    };
  }

  /** Attaches sanitized live DDK rows when available, otherwise returns the static response unchanged. */
  async function searchWithFallback(
    staticResponse: SearchResponse,
    req: DdkRowSearchRequest,
  ): Promise<SearchResponse> {
    if (!enabled || !req.query.trim()) return staticResponse;
    const live = await searchRows(req);
    if (!live.ok || live.rows.length === 0) return staticResponse;
    return {
      ...staticResponse,
      liveRows: {
        source: live.source,
        catalogId: live.catalogId,
        rows: live.rows,
        more: live.more,
        nextCursor: live.nextCursor,
        degraded: live.degraded,
      },
    };
  }

  return {
    origin,
    catalogId,
    enabled,
    searchRows,
    resolveExactKey,
    graphNeighbors,
    searchWithFallback,
  };
}

export type DdkSearchClient = ReturnType<typeof createDdkSearchClient>;

export function defaultDdkSearchClient(env: NodeJS.ProcessEnv = process.env): DdkSearchClient {
  return createDdkSearchClient({
    origin: DDK_VIEWER_ORIGIN,
    catalogId: DDK_CATALOG_ID,
    enabled: isLiveDdkSearchEnabled(env),
  });
}
