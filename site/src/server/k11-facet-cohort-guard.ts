/**
 * Stateless interactive facet cohort guard for k >= 11 voter-panel search and filter endpoints.
 * Pure functional core; zero I/O; fails closed on unverified cross-filter combinations,
 * multi-value OR differencing, date slicing, free-text probing, deep paging, invalid thresholds,
 * and totalMatching leaks.
 */

import { K_SUPPRESSION_THRESHOLD } from './k11-suppression.js';

export interface ApprovedFacetCohort {
  readonly id: string;
  readonly dataset: string;
  readonly allowedKeys: readonly string[];
  readonly allowedValues?: Readonly<Record<string, readonly string[]>>;
  readonly description: string;
}

export interface FacetGuardRequest {
  readonly dataset?: string;
  readonly query?: string;
  readonly filters?: Readonly<Record<string, readonly string[]>>;
  readonly cohortId?: string;
  readonly dateRange?: { readonly from?: string; readonly to?: string; readonly field?: string };
  readonly matching?: string;
  readonly page?: number;
}

export interface FacetGuardOptions {
  readonly minCellCount?: number;
  readonly approvedCohorts?: Readonly<Record<string, readonly ApprovedFacetCohort[]>>;
}

export type FacetGuardDecision =
  | { readonly allowed: true; readonly protectedDataset: boolean; readonly cohortId: string | null; readonly suppressTotals: boolean }
  | { readonly allowed: false; readonly status: 403; readonly reason: string; readonly error: string };

/** Canonical voter-panel / k >= 11-mandated dataset aliases (normalized lowercase hyphen form). */
export const VOTER_PANEL_K11_DATASETS: ReadonlySet<string> = new Set([
  'mail-lifecycle-birdie-disparities-k11',
  'nc-mail-arrival-county-race-k11',
  'sentinel-voter-churn-k11',
  'me-absentee-panel-cohorts',
  'ut-nvra-panel-cohorts',
  'nv-washoe-mail-cure-transit',
  'fl-2012-2016-evid-5min-checkins',
  'silver-fl-evid-hourly-checkins',
  'nc-2020-2026-early-vote-site-daily',
]);

const K11_DATASET_PATTERN = /(?:^|-)k11(?:$|-)|panel-cohorts/;
const FORBIDDEN_FILTER_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const TOTAL_LEAK_KEYS = new Set([
  'totalmatching', 'total_matching', 'totalcount', 'total_count',
  'estimatedtotalhits', 'estimated_total_hits',
  'facetcounts', 'facet_counts', 'facetdistribution', 'facet_distribution',
]);
const COUNT_VALUE_KEY_RE =
  /(?:^|_)(?:cell_count|disclosure_cell_n|voter_count|n_voters|ballot_records|distinct_voters|checkins|total_checkins|denominator_n|numerator_n|denominator|numerator|ballots_sent|ballots_returned|ballots_accepted|ballots_flagged|ballots_cured|ballots_rejected|rej_postal_late|rej_signature_witness|voters|registered_voters|registrations|removals|records|count|n)$/i;

/** Pre-verified allowlisted filter cohorts for k >= 11 voter-panel tables. */
export const APPROVED_VOTER_PANEL_COHORTS: Readonly<Record<string, readonly ApprovedFacetCohort[]>> = {
  'mail-lifecycle-birdie-disparities-k11': [
    { id: 'state_year', dataset: 'mail-lifecycle-birdie-disparities-k11', allowedKeys: ['state_abbr', 'year'], description: 'Statewide annual disparity slice.' },
    { id: 'state_only', dataset: 'mail-lifecycle-birdie-disparities-k11', allowedKeys: ['state_abbr'], description: 'Statewide disparity slice.' },
  ],
  'nc-mail-arrival-county-race-k11': [
    { id: 'year_only', dataset: 'nc-mail-arrival-county-race-k11', allowedKeys: ['year'], description: 'Statewide annual NC mail-arrival slice.' },
  ],
  'sentinel-voter-churn-k11': [
    { id: 'state_cohort', dataset: 'sentinel-voter-churn-k11', allowedKeys: ['state_abbr', 'cohort_group'], allowedValues: { cohort_group: ['t0_panel', 't1_entrants'] }, description: 'State and panel-cohort slice.' },
  ],
  'me-absentee-panel-cohorts': [
    { id: 'cohort_view', dataset: 'me-absentee-panel-cohorts', allowedKeys: ['cohort_view'], description: 'Maine absentee cohort view.' },
  ],
  'ut-nvra-panel-cohorts': [
    { id: 'cohort_view', dataset: 'ut-nvra-panel-cohorts', allowedKeys: ['cohort_view'], description: 'Utah NVRA cohort view.' },
  ],
  'nv-washoe-mail-cure-transit': [
    { id: 'year_only', dataset: 'nv-washoe-mail-cure-transit', allowedKeys: ['year'], description: 'Washoe annual cure-transit slice.' },
  ],
};

const normId = (d: string | undefined): string => (d ?? '').trim().toLowerCase().replace(/_/g, '-');
const deny = (reason: string, error: string): FacetGuardDecision => ({ allowed: false, status: 403, reason, error });

function resolveThreshold(minCellCount: number | undefined): { ok: true; k: number } | { ok: false; error: string } {
  if (minCellCount === undefined) return { ok: true, k: K_SUPPRESSION_THRESHOLD };
  if (typeof minCellCount !== 'number' || !Number.isInteger(minCellCount) || minCellCount < K_SUPPRESSION_THRESHOLD) {
    return { ok: false, error: `minCellCount must be an integer >= ${K_SUPPRESSION_THRESHOLD}, got ${String(minCellCount)}` };
  }
  return { ok: true, k: minCellCount };
}

/** True when a dataset requires k >= 11 cohort guarding (by registry, naming, or minCellCount). */
export function isVoterPanelK11Dataset(dataset: string | undefined, minCellCount?: number): boolean {
  if (minCellCount !== undefined) return true;
  const norm = normId(dataset);
  return norm.length > 0 && (VOTER_PANEL_K11_DATASETS.has(norm) || K11_DATASET_PATTERN.test(norm));
}

/** Stateless fail-closed gate allowing only pre-verified cohorts on voter-panel datasets. */
export function evaluateFacetCohortGuard(req: FacetGuardRequest, options: FacetGuardOptions = {}): FacetGuardDecision {
  const thr = resolveThreshold(options.minCellCount);
  if (!thr.ok) return deny('invalid_min_cell_count', thr.error);

  const normDataset = normId(req.dataset);
  if (!isVoterPanelK11Dataset(req.dataset, options.minCellCount)) {
    return { allowed: true, protectedDataset: false, cohortId: null, suppressTotals: false };
  }
  if (req.dateRange && (req.dateRange.field || req.dateRange.from || req.dateRange.to)) {
    return deny('unverified_date_slice_cohort', 'Date-range slicing is disabled on k>=11 voter-panel tables.');
  }
  if (req.matching !== undefined) {
    const normMatch = req.matching.trim().toLowerCase();
    if (normMatch !== 'all') {
      return deny('unverified_union_matching', 'Only matching="all" is permitted on k>=11 voter-panel tables.');
    }
  }
  if (req.page !== undefined && (typeof req.page !== 'number' || !Number.isInteger(req.page) || req.page !== 1)) {
    return deny('unverified_paged_cohort', 'Pagination beyond page 1 or invalid page is disabled on k>=11 voter-panel tables.');
  }
  const hasFreeText = (req.query ?? '').trim().length > 0 && req.query!.trim() !== '*';
  const entries = Object.entries(req.filters ?? {});
  if (hasFreeText) {
    return deny(
      entries.length > 0 ? 'unverified_query_filter_intersection' : 'unverified_free_text_query',
      'Free-text queries are disabled on k>=11 voter-panel tables to prevent differencing.',
    );
  }
  if (entries.length === 0) {
    return req.cohortId
      ? deny('unknown_facet_cohort', `Cohort "${req.cohortId}" requires its declared filter keys.`)
      : { allowed: true, protectedDataset: true, cohortId: null, suppressTotals: true };
  }

  const normalized = new Map<string, string>();
  for (const [rawKey, rawVals] of entries) {
    const key = rawKey.trim().toLowerCase();
    if (FORBIDDEN_FILTER_KEYS.has(rawKey) || FORBIDDEN_FILTER_KEYS.has(key)) {
      return deny('forbidden_filter_key', `Forbidden filter key: ${rawKey}`);
    }
    if (!key || normalized.has(key)) return deny('duplicate_filter_key', `Duplicate or blank filter key: ${rawKey}`);
    if (!Array.isArray(rawVals) || rawVals.length !== 1) {
      return deny('unverified_multi_value_filter', `Filter "${key}" must supply exactly one value on k>=11 tables.`);
    }
    const value = typeof rawVals[0] === 'string' ? rawVals[0].trim() : '';
    if (!value || value.length > 128) return deny('invalid_filter_value', `Invalid value for filter "${key}".`);
    normalized.set(key, value);
  }

  const requestedKeys = [...normalized.keys()].sort();
  const registry = options.approvedCohorts ?? APPROVED_VOTER_PANEL_COHORTS;
  const cohorts = Object.hasOwn(registry, normDataset) ? registry[normDataset]! : [];
  const match = cohorts.find((cohort) => {
    if (req.cohortId && cohort.id !== req.cohortId) return false;
    const allowed = [...cohort.allowedKeys].map((k) => k.trim().toLowerCase()).sort();
    if (allowed.length !== requestedKeys.length || !allowed.every((k, i) => k === requestedKeys[i])) return false;
    if (cohort.allowedValues) {
      for (const [vk, vals] of Object.entries(cohort.allowedValues)) {
        const chosen = normalized.get(vk.trim().toLowerCase());
        if (chosen === undefined || !vals.includes(chosen)) return false;
      }
    }
    return true;
  });
  if (!match) {
    return deny(
      'unverified_cross_filter_cohort',
      `Filter combination [${requestedKeys.join(', ')}] is not a pre-verified cohort for ${normDataset}.`,
    );
  }
  return { allowed: true, protectedDataset: true, cohortId: match.id, suppressTotals: true };
}

function isSmallPositiveCount(val: unknown, kMin: number): boolean {
  if (typeof val === 'number') return Number.isFinite(val) && val > 0 && val < kMin;
  if (typeof val === 'string') {
    const trimmed = val.trim();
    if (!trimmed) return false;
    const num = Number(trimmed);
    return Number.isFinite(num) && num > 0 && num < kMin;
  }
  return false;
}

function rowDataset(record: Record<string, unknown>): string | undefined {
  if (typeof record.dataset === 'string') return record.dataset;
  const loc = record.locator;
  if (loc && typeof loc === 'object' && !Array.isArray(loc)) {
    const d = (loc as Record<string, unknown>).dataset;
    if (typeof d === 'string') return d;
  }
  return undefined;
}

function rowHasSmallCount(record: Record<string, unknown>, kMin: number): boolean {
  for (const [key, val] of Object.entries(record)) {
    if ((key === 'metadata' || key === 'facets') && val && typeof val === 'object' && !Array.isArray(val)) {
      if (rowHasSmallCount(val as Record<string, unknown>, kMin)) return true;
      continue;
    }
    if (COUNT_VALUE_KEY_RE.test(key) && isSmallPositiveCount(val, kMin)) return true;
  }
  return false;
}

/** Strips `totalMatching`, `totalCount`, facet counts, and `< kMin` rows from voter-panel responses. */
export function sanitizeCohortSearchResponse(
  payload: Record<string, unknown>,
  dataset: string | undefined,
  options: Pick<FacetGuardOptions, 'minCellCount'> = {},
): Record<string, unknown> {
  const datasetProtected = isVoterPanelK11Dataset(dataset, options.minCellCount);
  const thr = resolveThreshold(options.minCellCount);
  const kMin = thr.ok ? thr.k : K_SUPPRESSION_THRESHOLD;

  const hasProtectedRow =
    !datasetProtected &&
    ['results', 'rows'].some((k) => {
      const list = payload[k];
      return (
        Array.isArray(list) &&
        list.some(
          (item) =>
            item !== null &&
            typeof item === 'object' &&
            !Array.isArray(item) &&
            isVoterPanelK11Dataset(rowDataset(item as Record<string, unknown>)),
        )
      );
    });
  if (!datasetProtected && !hasProtectedRow) return payload;

  const out: Record<string, unknown> = {};
  for (const [key, val] of Object.entries(payload)) {
    if (TOTAL_LEAK_KEYS.has(key.toLowerCase())) continue;
    if ((key === 'results' || key === 'rows') && Array.isArray(val)) {
      out[key] = val.filter((item) => {
        if (item === null || typeof item !== 'object' || Array.isArray(item)) return false;
        const rec = item as Record<string, unknown>;
        const protectItem = datasetProtected || isVoterPanelK11Dataset(rowDataset(rec));
        return !protectItem || !rowHasSmallCount(rec, kMin);
      });
      continue;
    }
    out[key] = val;
  }
  return out;
}
