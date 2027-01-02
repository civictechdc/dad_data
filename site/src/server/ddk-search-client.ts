// Optional live client for eavs-clc ddk-search-graph-v2 row search, exact-key resolve,
// and bounded graph neighbor queries with fail-open fallback to the static search index.

import { DDK_CATALOG_ID, DDK_VIEWER_ORIGIN } from './catalog.js';
import {
  evaluateFacetCohortGuard,
  sanitizeCohortSearchResponse,
} from './k11-facet-cohort-guard.js';
import type { SearchResponse } from './types.js';

export const DDK_SEARCH_SCHEMA_VERSION = 'ddk-search-graph-v2';
export const DEFAULT_DDK_SEARCH_TIMEOUT_MS = 4_000;
export const DEFAULT_DDK_SEARCH_USER_AGENT = 'DataAndDemocracy-EAVS/1.0';
export const MAX_QUERY_LENGTH = 512;
export const MAX_KEY_PARTS = 16;
export const MAX_KEY_PART_LENGTH = 256;
export const MAX_PAGE = 1000;
export const MAX_CURSOR_LENGTH = 512;
export const MAX_EDGE_IDS = 32;
export const MAX_RESPONSE_BYTES = 2 * 1024 * 1024;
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
  /** When present, the first index resolves a graph key to this public label. */
  readonly labelField?: string;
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
    labelField: 'state_full',
    payloadFields: ['State_Abbr', 'state_fips', 'state_full', 'ocd_id', 'is_territory', 'eavs_reporting_grain', 'admin_authority_grain'],
  },
  'dim-county-2022': {
    indexNames: ['by_county_fips_2022', 'by_State_Abbr'],
    labelField: 'county_name',
    payloadFields: ['county_fips_2022', 'state_fips', 'State_Abbr', 'county_name', 'is_ct_planning_region', 'eavs_reporting_grain'],
  },
  'dim-county-2020': {
    indexNames: ['by_county_fips_2020', 'by_State_Abbr'],
    labelField: 'county_name',
    payloadFields: ['county_fips_2020', 'state_fips', 'State_Abbr', 'county_name', 'is_ct_legacy_county'],
  },
  'dim-cd-118': {
    indexNames: ['by_cd_geoid_118', 'by_State_Abbr'],
    labelField: 'cd_name',
    payloadFields: ['cd_geoid_118', 'cd_name', 'State_Abbr', 'state_fips', 'cd_code'],
  },
  'dim-cd-119': {
    indexNames: ['by_cd_geoid_119', 'by_State_Abbr'],
    labelField: 'cd_name',
    payloadFields: ['cd_geoid_119', 'cd_name', 'State_Abbr', 'state_fips', 'cd_code'],
  },
  'dim-cd-120': {
    indexNames: ['by_cd_geoid_120', 'by_State_Abbr'],
    labelField: 'cd_name',
    payloadFields: ['cd_geoid_120', 'cd_name', 'State_Abbr', 'state_fips', 'cd_code'],
  },
  timeseries: {
    indexNames: ['by_eavs_row_id', 'by_FIPSCode', 'by_county_fips'],
    labelField: 'Jurisdiction_Name',
    payloadFields: ['eavs_row_id', 'Year', 'State_Abbr', 'FIPSCode', 'county_fips', 'Jurisdiction_Name'],
  },
  'transparency-scorecard-jurisdiction': {
    indexNames: ['by_eavs_row_id', 'by_county_fips'],
    labelField: 'Jurisdiction_Name',
    payloadFields: ['eavs_row_id', 'Year', 'State_Abbr', 'FIPSCode', 'county_fips', 'Jurisdiction_Name', 'completeness_tier'],
  },
  'usps-rto-county-exposure-2026': {
    indexNames: ['by_county_fips_2022', 'by_State_Abbr'],
    labelField: 'county_name',
    payloadFields: ['county_fips_2022', 'State_Abbr', 'county_name', 'rto_postmark_lag_risk_tier', 'primary_processing_facility_name'],
  },
  'verified-voting-2024': {
    indexNames: ['by_fips_10_digit', 'by_State_Abbr'],
    labelField: 'verifier_jurisdiction',
    payloadFields: ['Year', 'State_Abbr', 'fips_10_digit', 'verifier_jurisdiction', 'verifier_primary_manufacturer', 'verifier_has_paperless_dre'],
  },
  'usps-fast-facility-routing-2026': {
    indexNames: ['by_zip5', 'by_primary_county_fips_2022'],
    labelField: 'processing_facility_name',
    payloadFields: ['zip5', 'zip3', 'primary_county_fips_2022', 'state_abbr', 'processing_facility_name', 'processing_facility_tier'],
  },
  'irs-990-funder-filings-summary': {
    indexNames: ['by_funder_ein'],
    payloadFields: ['summary_uid', 'funder_ein', 'funder_name', 'tax_year', 'form_type'],
  },
  'purcell-litigation-cases': {
    indexNames: ['by_case_uid', 'by_State_Abbr'],
    labelField: 'case_name',
    payloadFields: ['case_uid', 'State_Abbr', 'case_name', 'court_name', 'Year', 'status'],
  },
};

const FORBIDDEN_KEY_RE =
  /(?:^|_)(?:suppressed|all_suppressed|is_suppressed|k_suppressed|disclosure_suppressed|small_cell|cell_count|disclosure_cell_n|voter_id|ncid|ssn|social_security|home_address|street_address|residential_address|personal_email|email|phone|dob|date_of_birth|birth_date)(?:$|_)/i;
const SUPPRESSED_MARKER_RE = /^(?:ALL_SUPPRESSED|SUPPRESSED|<\s*11)$/i;
const SMALL_CELL_COUNT_KEY_RE = /(?:^|_)(?:cell_count|disclosure_cell_n|k|n_voters|voter_count)$/i;
const SMALL_CELL_NUM_STRING_RE = /^\s*(?:[1-9]|10)(?:\.0+)?\s*$/;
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
  matching?: string;
  filters?: Record<string, string[]>;
  cohortId?: string;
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
  keyEncoding?: string;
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
  direction?: string;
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
  /** Browsers supply their own User-Agent. */
  userAgent?: string | null;
  allowedOrigins?: ReadonlySet<string>;
}

function defaultEnv(): Record<string, string | undefined> {
  // Vite folds this branch away in browser builds. Only Express reads the server flag.
  if ((import.meta as ImportMeta & { env?: { SSR: boolean } }).env?.SSR === false) return {};
  return typeof process === 'undefined' ? {} : process.env;
}

export function isLiveDdkSearchEnabled(env?: Record<string, string | undefined>): boolean {
  const source = env ?? defaultEnv();
  const raw = source.DDK_LIVE_SEARCH?.trim().toLowerCase();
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
  if (typeof value === 'string') {
    return value.length > 0 && value.length <= MAX_KEY_PART_LENGTH;
  }
  return typeof value === 'number' && Number.isSafeInteger(value);
}

function isValidKeyArray(value: unknown): value is Array<string | number> {
  return Array.isArray(value) && value.length > 0 && value.length <= MAX_KEY_PARTS && value.every(isKeyPart);
}

/** Rejects any raw record carrying forbidden PII/suppression keys or small-cell (< 11) disclosure markers. */
function hasDisallowedPrivacySignal(rawRecord: Record<string, unknown>): boolean {
  for (const [key, val] of Object.entries(rawRecord)) {
    if (FORBIDDEN_KEY_RE.test(key)) return true;
    if (typeof val === 'string' && SUPPRESSED_MARKER_RE.test(val.trim())) return true;
    if (SMALL_CELL_COUNT_KEY_RE.test(key)) {
      if (typeof val === 'number' && Number.isFinite(val) && val > 0 && val < 11) {
        return true;
      }
      if (typeof val === 'string' && SMALL_CELL_NUM_STRING_RE.test(val)) {
        return true;
      }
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

function extractHitKey(raw: Record<string, unknown>): Array<string | number> | null {
  if (isValidKeyArray(raw.key)) return raw.key;
  if (isObject(raw.locator)) {
    const pk = raw.locator.primaryKey;
    if (isObject(pk)) {
      if (hasDisallowedPrivacySignal(pk)) return null;
      const vals = Object.values(pk);
      return isValidKeyArray(vals) ? vals : null;
    }
    if (isValidKeyArray(pk)) return pk;
  }
  return null;
}

function sanitizeRowHit(raw: unknown): DdkSearchRowHit | null {
  if (!isObject(raw)) return null;
  if (hasDisallowedPrivacySignal(raw)) return null;
  const locator = isObject(raw.locator) ? raw.locator : null;
  if (locator && hasDisallowedPrivacySignal(locator)) return null;
  const rawDataset =
    typeof raw.dataset === 'string'
      ? raw.dataset
      : locator && typeof locator.dataset === 'string'
        ? locator.dataset
        : '';
  const dataset = rawDataset.trim();
  if (!Object.hasOwn(EAVS_ROW_SEARCH_TABLES, dataset)) return null;
  const policy = EAVS_ROW_SEARCH_TABLES[dataset]!;
  const key = extractHitKey(raw);
  if (!key || key.some((part) => typeof part === 'string' && SUPPRESSED_MARKER_RE.test(part.trim()))) {
    return null;
  }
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

  const rawDate = raw.publication_date ?? raw.date;
  const rawLink = raw.source_url ?? raw.link;

  return {
    dataset,
    key,
    title,
    date: typeof rawDate === 'string' && rawDate.trim() ? rawDate.trim() : null,
    link: sanitizeSafeExternalUrl(rawLink),
    score: typeof raw.score === 'number' && Number.isFinite(raw.score) ? raw.score : null,
    snippet,
    facets: facetsRes.fields,
    metadata: metaRes.fields,
  };
}

function sanitizeResolveMatch(raw: unknown): DdkResolveMatch | null {
  if (!isObject(raw)) return null;
  const dataset = typeof raw.dataset === 'string' ? raw.dataset.trim() : '';
  if (!Object.hasOwn(EAVS_EXACT_KEY_TABLES, dataset)) return null;
  const policy = EAVS_EXACT_KEY_TABLES[dataset]!;
  if (hasDisallowedPrivacySignal(raw)) return null;
  const matchedKey = isValidKeyArray(raw.matchedKey) ? raw.matchedKey : null;
  if (!matchedKey || matchedKey.some((part) => typeof part === 'string' && SUPPRESSED_MARKER_RE.test(part.trim()))) {
    return null;
  }
  const payloadRes = projectAllowlistedFields(raw.payload, policy.payloadFields);
  if (!payloadRes.ok) return null;
  const successorKey = isValidKeyArray(raw.successorKey) ? raw.successorKey : null;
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
  if (
    hasDisallowedPrivacySignal(raw) ||
    hasDisallowedPrivacySignal(raw.target) ||
    hasDisallowedPrivacySignal(raw.edgeState)
  ) {
    return null;
  }
  const edgeId = typeof raw.edgeId === 'string' ? raw.edgeId.trim() : '';
  const direction = typeof raw.direction === 'string' ? raw.direction : '';
  const dataset = typeof raw.target.dataset === 'string' ? raw.target.dataset.trim() : '';
  if (
    !edgeId ||
    SUPPRESSED_MARKER_RE.test(edgeId) ||
    !GRAPH_DIRECTIONS.has(direction) ||
    !dataset ||
    !SAFE_SLUG_RE.test(dataset) ||
    SUPPRESSED_MARKER_RE.test(dataset)
  ) {
    return null;
  }
  const key = isValidKeyArray(raw.target.key) ? raw.target.key : null;
  if (!key || key.some((part) => typeof part === 'string' && SUPPRESSED_MARKER_RE.test(part.trim()))) {
    return null;
  }
  const externalCatalog =
    typeof raw.target.externalCatalog === 'string' &&
    raw.target.externalCatalog.trim() &&
    !SUPPRESSED_MARKER_RE.test(raw.target.externalCatalog.trim())
      ? raw.target.externalCatalog.trim()
      : undefined;
  return {
    edgeId,
    direction: direction as DdkGraphNeighbor['direction'],
    target: {
      dataset,
      key,
      external: raw.target.external === true || !!externalCatalog,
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

async function readBoundedText(res: Response, maxBytes: number): Promise<string | null> {
  const lenHeader = res.headers?.get('content-length');
  if (lenHeader) {
    const declared = Number.parseInt(lenHeader, 10);
    if (Number.isFinite(declared) && declared > maxBytes) return null;
  }
  const text = await res.text();
  if (new TextEncoder().encode(text).byteLength > maxBytes) return null;
  return text;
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
  const userAgent = options.userAgent === undefined ? DEFAULT_DDK_SEARCH_USER_AGENT : options.userAgent;

  async function requestJson(
    url: string,
    init: { method: 'GET' | 'POST'; body?: unknown },
  ): Promise<{ ok: true; data: Record<string, unknown> } | { ok: false; reason: string; status?: number }> {
    // Abort the network request and bound the wait even if a response stream ignores the signal.
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    const deadline = new Promise<never>((_, reject) => {
      controller.signal.addEventListener('abort', () => reject(controller.signal.reason), { once: true });
    });
    try {
      const headers: Record<string, string> = { Accept: 'application/json' };
      if (userAgent) headers['User-Agent'] = userAgent;
      const reqInit: RequestInit = {
        method: init.method,
        headers,
        redirect: 'error',
        signal: controller.signal,
      };
      if (init.method === 'POST') {
        headers['Content-Type'] = 'application/json';
        reqInit.body = JSON.stringify(init.body ?? {});
      }
      const res = await Promise.race([fetchImpl(url, reqInit), deadline]);
      if (res.status !== 200) {
        return { ok: false, reason: `http_${res.status}`, status: res.status };
      }
      const rawText = await Promise.race([readBoundedText(res, MAX_RESPONSE_BYTES), deadline]);
      if (rawText === null) {
        return { ok: false, reason: 'response_too_large', status: res.status };
      }
      const parsed: unknown = JSON.parse(rawText);
      if (!isObject(parsed)) {
        return { ok: false, reason: 'invalid_json_shape', status: res.status };
      }
      return { ok: true, data: parsed };
    } catch (err) {
      return { ok: false, reason: failureReason(err) };
    } finally {
      clearTimeout(timer);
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
    const guard = evaluateFacetCohortGuard({
      dataset: req.dataset,
      query: req.query,
      filters: req.filters,
      cohortId: req.cohortId,
      dateRange: req.dateRange,
      matching: req.matching,
      page: req.page,
    });
    if (!guard.allowed) return baseFallback(guard.reason, false, guard.status);
    const query = req.query.trim();
    if (!query) return baseFallback('empty_query', false);
    if (query.length > MAX_QUERY_LENGTH) return baseFallback('query_too_long', false);
    if (req.dataset !== undefined && !Object.hasOwn(EAVS_ROW_SEARCH_TABLES, req.dataset)) {
      return baseFallback('invalid_dataset', false);
    }
    if (req.page !== undefined && (!Number.isInteger(req.page) || req.page < 1 || req.page > MAX_PAGE)) {
      return baseFallback('invalid_page', false);
    }
    if (req.matching !== undefined && req.matching !== 'all' && req.matching !== 'any') {
      return baseFallback('invalid_matching', false);
    }
    if (req.dateRange?.field !== undefined && !SAFE_SLUG_RE.test(req.dateRange.field)) {
      return baseFallback('invalid_date_field', false);
    }
    if (
      (req.dateRange?.from !== undefined && req.dateRange.from.length > 32) ||
      (req.dateRange?.to !== undefined && req.dateRange.to.length > 32)
    ) {
      return baseFallback('invalid_date_range', false);
    }
    const limit = clampLimit(req.limit);
    const usePost =
      req.method === 'POST' || (req.method === undefined && req.filters !== undefined);

    let resp: { ok: true; data: Record<string, unknown> } | { ok: false; reason: string; status?: number };
    if (usePost) {
      resp = await requestJson(`${origin}/api/search`, {
        method: 'POST',
        body: {
          catalogId,
          query,
          ...(req.dataset ? { dataset: req.dataset } : {}),
          limit,
          ...(req.page !== undefined ? { page: req.page } : {}),
          ...(req.matching ? { matching: req.matching } : {}),
          ...(req.filters ? { filters: req.filters } : {}),
          ...(req.dateRange?.field ? { date_field: req.dateRange.field } : {}),
          ...(req.dateRange?.from ? { date_from: req.dateRange.from } : {}),
          ...(req.dateRange?.to ? { date_to: req.dateRange.to } : {}),
        },
      });
    } else {
      const sp = new URLSearchParams({ catalogId, q: query, limit: String(limit) });
      if (req.dataset) sp.set('dataset', req.dataset);
      if (req.page !== undefined) sp.set('page', String(req.page));
      if (req.matching) sp.set('matching', req.matching);
      if (req.dateRange?.field) sp.set('date_field', req.dateRange.field);
      if (req.dateRange?.from) sp.set('date_from', req.dateRange.from);
      if (req.dateRange?.to) sp.set('date_to', req.dateRange.to);
      resp = await requestJson(`${origin}/api/search?${sp.toString()}`, { method: 'GET' });
    }

    if (!resp.ok) return baseFallback(resp.reason, true, resp.status);
    const safeData = sanitizeCohortSearchResponse(resp.data, req.dataset);
    const rawItems = Array.isArray(safeData.results)
      ? safeData.results
      : Array.isArray(safeData.rows)
        ? safeData.rows
        : null;
    if (rawItems === null) return baseFallback('invalid_results_field', true);
    const rows: DdkSearchRowHit[] = [];
    for (const item of rawItems) {
      const hit = sanitizeRowHit(item);
      if (hit && (!req.dataset || req.dataset === hit.dataset)) rows.push(hit);
      if (rows.length === limit) break;
    }
    const more = rawItems.length > limit || resp.data.hasMore === true || resp.data.more === true;
    return {
      mode: 'live',
      ok: true,
      source: DDK_SEARCH_SCHEMA_VERSION,
      catalogId,
      rows,
      more,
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
    if (!Object.hasOwn(EAVS_EXACT_KEY_TABLES, req.dataset)) return baseFallback('invalid_dataset', false);
    const policy = EAVS_EXACT_KEY_TABLES[req.dataset]!;
    if (!req.indexName) return baseFallback('missing_index_name', false);
    if (!policy.indexNames.includes(req.indexName)) {
      return baseFallback('invalid_index_name', false);
    }
    const keyValid = isKeyPart(req.key) || isValidKeyArray(req.key);
    if (!keyValid) return baseFallback('invalid_key', false);
    if (req.keyEncoding !== undefined && !KEY_ENCODINGS.has(req.keyEncoding)) {
      return baseFallback('invalid_key_encoding', false);
    }

    const limit = clampLimit(req.limit);
    const resp = await requestJson(`${origin}/api/resolve`, {
      method: 'POST',
      body: {
        catalogId,
        dataset: req.dataset,
        indexName: req.indexName,
        key: req.key,
        ...(req.keyEncoding ? { keyEncoding: req.keyEncoding } : {}),
        limit,
      },
    });
    if (!resp.ok) return baseFallback(resp.reason, true, resp.status);
    if (!Array.isArray(resp.data.matches)) return baseFallback('invalid_matches_field', true);
    const matches: DdkResolveMatch[] = [];
    for (const item of resp.data.matches) {
      const m = sanitizeResolveMatch(item);
      if (m?.dataset === req.dataset) matches.push(m);
      if (matches.length === limit) break;
    }
    return {
      mode: 'live',
      ok: true,
      source: DDK_SEARCH_SCHEMA_VERSION,
      catalogId,
      matches,
      more: resp.data.matches.length > limit || resp.data.hasMore === true || resp.data.more === true,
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
    if (!SAFE_SLUG_RE.test(req.node.dataset) || !isValidKeyArray(req.node.key)) {
      return baseFallback('invalid_node', false);
    }
    if (req.direction !== undefined && !GRAPH_DIRECTIONS.has(req.direction)) {
      return baseFallback('invalid_direction', false);
    }
    if (req.edgeIds !== undefined) {
      if (
        !Array.isArray(req.edgeIds) ||
        req.edgeIds.length > MAX_EDGE_IDS ||
        !req.edgeIds.every((id) => typeof id === 'string' && id.length > 0 && id.length <= MAX_KEY_PART_LENGTH)
      ) {
        return baseFallback('invalid_edge_ids', false);
      }
    }
    if (req.asOfYear !== undefined && req.asOfYear !== null && !Number.isInteger(req.asOfYear)) {
      return baseFallback('invalid_as_of_year', false);
    }
    if (typeof req.cursor === 'string' && req.cursor.length > MAX_CURSOR_LENGTH) {
      return baseFallback('invalid_cursor', false);
    }

    const limit = clampLimit(req.limit);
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
        limit,
        ...(req.cursor !== undefined ? { cursor: req.cursor } : {}),
      },
    });
    if (!resp.ok) return baseFallback(resp.reason, true, resp.status);
    if (!Array.isArray(resp.data.neighbors)) return baseFallback('invalid_neighbors_field', true);
    const neighbors: DdkGraphNeighbor[] = [];
    for (const item of resp.data.neighbors) {
      const n = sanitizeGraphNeighbor(item);
      if (n) neighbors.push(n);
      if (neighbors.length === limit) break;
    }
    return {
      mode: 'live',
      ok: true,
      source: DDK_SEARCH_SCHEMA_VERSION,
      catalogId,
      neighbors,
      more: resp.data.neighbors.length > limit || resp.data.hasMore === true || resp.data.more === true,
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

export function defaultDdkSearchClient(env?: Record<string, string | undefined>): DdkSearchClient {
  return createDdkSearchClient({
    origin: DDK_VIEWER_ORIGIN,
    catalogId: DDK_CATALOG_ID,
    enabled: isLiveDdkSearchEnabled(env ?? defaultEnv()),
  });
}
