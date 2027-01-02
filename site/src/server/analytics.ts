import type { MeasureUnit, PeerComparison, PeerStatus, QuantileSummary, WilsonCI } from './types.js';
import { percent } from '../percent.js';

export const MUNICIPALITY_EAVS_STATES = new Set(['CT', 'MA', 'ME', 'NH', 'RI', 'VT', 'WI']);
export const STATISTICAL_COUNTY_ROLLUP_STATES = MUNICIPALITY_EAVS_STATES;
export const COUNTY_AND_BOARD_EAVS_STATES = new Set(['IL', 'MO']);
export const MUNICIPALITY_AND_COUNTY_ADMIN_STATES = new Set(['MI']);
export const STATEWIDE_EAVS_STATES = new Set(['AK']);
export const STATEWIDE_EAVS_ONLY_STATES = STATEWIDE_EAVS_STATES;
export const KNOWN_PARTIAL_COUNTY_REGISTRY_FEEDS: Readonly<Record<string, string>> = {
  '25017': 'Cambridge',
  '26163': 'Detroit',
  '55079': 'Milwaukee',
};

/**
 * Distinguishes material missing-population partial county rollups (such as New York's
 * `partial_dropped_mcds_material` before 2010, when New York City reported as one office)
 * from minor intra-county sub-item NAs (`partial_intra_county` with `droppedMuniVoterShare === 0`,
 * such as Cook County IL or Jackson County MO) so healthy major counties are not hidden from
 * Explore `hideErrata` or `buildFindings`.
 */
export function isMaterialPartialCounty(rec: {
  isPartial: boolean;
  droppedMuniVoterShare?: number | null;
  countyRollupCompletenessTier?: string | null;
}): boolean {
  if (!rec.isPartial) return false;
  if (rec.countyRollupCompletenessTier === 'partial_dropped_mcds_material') return true;
  if (rec.countyRollupCompletenessTier === 'partial_intra_county') return false;
  if (rec.droppedMuniVoterShare !== null && rec.droppedMuniVoterShare !== undefined) {
    return rec.droppedMuniVoterShare > 0.01;
  }
  return true;
}

/**
 * Returns the concise governance badge for PlacesIndexPage state rows.
 * Supports both legacy (`municipality`) and Tier-C `dim_state` (`municipality_and_county`)
 * admin-authority grains for Michigan.
 */
export function getStateGrainBadge(s: {
  isStatisticalCountyRollupState?: boolean;
  eavsReportingGrain?: string;
  adminAuthorityGrain?: string;
}): 'Town-run' | 'Local + county' | 'Statewide' | null {
  if (s.isStatisticalCountyRollupState || s.eavsReportingGrain === 'municipality') {
    return 'Town-run';
  }
  if (
    s.adminAuthorityGrain === 'municipality' ||
    s.adminAuthorityGrain === 'municipality_and_county'
  ) {
    return 'Local + county';
  }
  if (s.eavsReportingGrain === 'statewide') {
    return 'Statewide';
  }
  return null;
}

export const EAVS_NOT_APPLICABLE_CODES: ReadonlySet<number> = new Set([-88, -888]);
export const EAVS_NOT_AVAILABLE_CODES: ReadonlySet<number> = new Set([-99, -999, -9999]);
export const EAVS_VALID_SKIP_CODES: ReadonlySet<number> = new Set([-77, -777]);
export const EAVS_NOT_ASKED_CODES: ReadonlySet<number> = new Set([-66]);
const EAVS_SENTINELS = new Set([
  ...EAVS_NOT_AVAILABLE_CODES,
  ...EAVS_NOT_APPLICABLE_CODES,
  ...EAVS_VALID_SKIP_CODES,
  ...EAVS_NOT_ASKED_CODES,
]);

export type EavsSentinelKind =
  | 'not_applicable'
  | 'not_available'
  | 'valid_skip'
  | 'not_asked';

export const EAVS_SENTINEL_LABELS: Readonly<Record<EavsSentinelKind, string>> = {
  not_applicable: 'Does not apply',
  not_available: 'Not available',
  valid_skip: 'Valid skip',
  not_asked: 'Not asked',
};

/**
 * Classifies an EAVS negative missingness code without conflating -88 ("does not apply"),
 * -99 ("not available"), -77 ("valid skip"), -66 ("not asked"), or genuine 0.
 */
export function classifyEavsSentinel(value: unknown): EavsSentinelKind | null {
  if (value === null || value === undefined || value === '') return null;
  const num = typeof value === 'bigint' ? Number(value) : Number(value);
  if (!Number.isFinite(num)) return null;
  if (EAVS_NOT_APPLICABLE_CODES.has(num)) return 'not_applicable';
  if (EAVS_NOT_AVAILABLE_CODES.has(num)) return 'not_available';
  if (EAVS_VALID_SKIP_CODES.has(num)) return 'valid_skip';
  if (EAVS_NOT_ASKED_CODES.has(num)) return 'not_asked';
  return null;
}

export function str(v: unknown): string {
  return v === null || v === undefined ? '' : String(v).trim();
}

export function boolVal(v: unknown): boolean | null {
  if (typeof v === 'boolean') return v;
  if (v === 'true' || v === 'True' || v === 1) return true;
  if (v === 'false' || v === 'False' || v === 0) return false;
  return null;
}

export function normalizeFips(raw: unknown): string {
  const s = str(raw).replace(/\.0$/, '');
  if (!s) return '';
  return s.padStart(5, '0');
}

/**
 * Normalizes raw Parquet numeric values (including BigInt) and treats EAVS
 * negative sentinel codes (-99, -88, -77, -66) and NaN/null as missing (null).
 * Signed delta fields (allowNegative: true) bypass EAVS sentinel masking so
 * real negative changes like -88% or -99% are preserved.
 * Blank is never zero.
 */
export function cleanNumeric(
  value: unknown,
  opts: { allowNegative?: boolean; maxRate?: number } = {},
): number | null {
  if (value === null || value === undefined || value === '') return null;
  const num = typeof value === 'bigint' ? Number(value) : Number(value);
  if (!Number.isFinite(num)) return null;
  if (!opts.allowNegative && EAVS_SENTINELS.has(num)) return null;
  if (!opts.allowNegative && num < 0) return null;
  if (opts.maxRate !== undefined && num > opts.maxRate) return null;
  return num;
}

/** The 95% Wilson interval of a share. Null unless the two counts can be a part and its whole: 11 of 10 is no share, not 100%. */
export function wilsonInterval(
  successes: number | null,
  total: number | null,
  z = 1.959963984540054,
): WilsonCI | null {
  if (successes === null || total === null || !(total > 0 && successes >= 0 && successes <= total)) return null;
  const p = successes / total;
  const z2 = z * z;
  const denom = 1 + z2 / total;
  const center = (p + z2 / (2 * total)) / denom;
  const half = (z * Math.sqrt((p * (1 - p) + z2 / (4 * total)) / total)) / denom;
  return {
    rate: p,
    low: Math.max(0, center - half),
    high: Math.min(1, center + half),
    n: total,
  };
}

/**
 * Linear interpolation quantile on a pre-sorted ascending array.
 */
function percentileSorted(sorted: number[], p: number): number {
  if (sorted.length === 0) return NaN;
  if (sorted.length === 1) return sorted[0]!;
  const idx = (sorted.length - 1) * p;
  const lo = Math.floor(idx);
  const hi = Math.ceil(idx);
  const weight = idx - lo;
  return sorted[lo]! * (1 - weight) + sorted[hi]! * weight;
}

/**
 * Computes robust summary statistics (median, IQR, mean, SD) over valid numeric values.
 */
export function computeQuantiles(rawValues: Array<number | null | undefined>): QuantileSummary | null {
  const valid = rawValues.filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
  if (valid.length === 0) return null;
  const sorted = [...valid].sort((a, b) => a - b);
  const median = percentileSorted(sorted, 0.5);
  const p25 = percentileSorted(sorted, 0.25);
  const p75 = percentileSorted(sorted, 0.75);
  const p10 = percentileSorted(sorted, 0.1);
  const p90 = percentileSorted(sorted, 0.9);
  const mean = valid.reduce((acc, v) => acc + v, 0) / valid.length;
  const variance =
    valid.length > 1
      ? valid.reduce((acc, v) => acc + (v - mean) * (v - mean), 0) / (valid.length - 1)
      : 0;
  const sd = Math.sqrt(variance);
  return {
    count: valid.length,
    median,
    p25,
    p75,
    p10,
    p90,
    mean,
    sd,
    iqr: p75 - p25,
  };
}

/**
 * How far from the middle of its group, in robust standard deviations, a place must be to count as higher or
 * lower than most. Every page uses this one number, so a place can't get two labels for one value.
 */
export const UNUSUAL_SPREAD = 1.4;

/** The smallest gap worth calling different, in the measure's own unit. */
export function minGapFor(unit: MeasureUnit): number {
  switch (unit) {
    case 'per1k':
    case 'dollars':
    case 'per100k':
      return 1;
    case 'minutes':
      return 2;
    case 'ratio':
      return 5;
    // Two points of 100: next to a typical 68, a 67 is not "lower than most".
    case 'score':
      return 0.02;
    default:
      return 0.005;
  }
}

/** With fewer places than this to compare with, "typical" and "higher than most" mean little. */
export const MIN_PEERS = 10;

/**
 * Compares a single jurisdiction's value to its peer group using robust IQR/median
 * and standardized z-score thresholds.
 */
export function classifyVsPeers(
  value: number | null,
  peerValues: Array<number | null | undefined>,
  opts: { higherIsNotable?: boolean; zThreshold?: number; minAbsoluteDiff?: number } = {},
): PeerComparison {
  const all = computeQuantiles(peerValues);
  const q = all && all.count >= MIN_PEERS ? all : null;
  if (value === null || !Number.isFinite(value)) {
    return {
      status: 'not_reported',
      label: 'No number',
      value: null,
      peerMedian: q?.median ?? null,
      peerP25: q?.p25 ?? null,
      peerP75: q?.p75 ?? null,
      peerCount: q?.count ?? 0,
      ratio: null,
      zScore: null,
      diff: null,
    };
  }
  if (!q) {
    return {
      status: 'no_comparison',
      label: 'Too few to compare',
      value,
      peerMedian: null,
      peerP25: null,
      peerP75: null,
      peerCount: 0,
      ratio: null,
      zScore: null,
      diff: null,
    };
  }

  const zThreshold = opts.zThreshold ?? UNUSUAL_SPREAD;
  const minDiff = opts.minAbsoluteDiff ?? 0.002;
  const robustScale = q.iqr > 1e-9 ? q.iqr / 1.349 : q.sd > 1e-9 ? q.sd : 0;
  const zScore = robustScale > 1e-9 ? (value - q.median) / robustScale : 0;
  const diff = value - q.median;
  const ratio = q.median > 1e-9 ? value / q.median : null;

  let status: PeerStatus = 'typical';
  let label = 'Typical';
  if ((zScore >= zThreshold || value > q.p90) && diff >= minDiff) {
    status = 'higher';
    label = 'Higher than most';
  } else if ((zScore <= -zThreshold || value < q.p10) && -diff >= minDiff) {
    status = 'lower';
    label = 'Lower than most';
  }

  return {
    status,
    label,
    value,
    peerMedian: q.median,
    peerP25: q.p25,
    peerP75: q.p75,
    peerCount: q.count,
    ratio,
    zScore,
    diff,
  };
}

/** Sizes of similar counties, by voters on the list. Each goes up to, and leaves out, the number in `below`. */
const PEER_SIZES = [
  { key: 'small', label: 'small', below: 15_000 },
  { key: 'mid', label: 'mid-sized', below: 75_000 },
  { key: 'large', label: 'large', below: 250_000 },
  { key: 'metro', label: 'very large', below: Infinity },
] as const;
/** How rural similar counties are, by the percentage of people in rural areas in the 2020 Census (0 to 100). */
const PEER_SETTINGS = [
  { key: 'urban', label: 'urban', below: 25 },
  { key: 'mixed', label: 'suburban and small-town', below: 65 },
  { key: 'rural', label: 'rural', below: Infinity },
] as const;

const say = (n: number) => n.toLocaleString('en-US');
/** "under 15,000", "15,000 to 75,000" or "250,000 or more", for the step at this place in the list. */
function rangeAt(steps: readonly { below: number }[], at: number, unit = ''): string {
  const from = steps[at - 1]?.below;
  const { below } = steps[at]!;
  if (from === undefined) return `under ${say(below)}${unit}`;
  return below === Infinity ? `${say(from)}${unit} or more` : `${say(from)}${unit} to ${say(below)}${unit}`;
}

/** Written out once. One page asks for the groups of 200,000 counties and years, and formatting a number is slow. */
const SIZE_RANGES = PEER_SIZES.map((_, i) => rangeAt(PEER_SIZES, i));
const SETTING_RANGES = PEER_SETTINGS.map((_, i) => rangeAt(PEER_SETTINGS, i, '%'));

/** The groups in words, for the page on how we work. */
export const PEER_SIZE_WORDS = PEER_SIZES.map((s, i) => `${s.label} (${SIZE_RANGES[i]})`);
export const PEER_SETTING_WORDS = PEER_SETTINGS.map((s, i) => `${s.label} (${SETTING_RANGES[i]})`);

export type PeerBucket = Readonly<{ bucketKey: string; label: string; range: string }>;

function buildPeerBucket(sizeAt: number, settingAt: number, hasRural: boolean, isRollup: boolean): PeerBucket {
  const size = PEER_SIZES[sizeAt]!;
  const setting = PEER_SETTINGS[settingAt]!;
  const settingLabel = hasRural ? setting.label : 'mixed urban-rural';
  const sizeRange = SIZE_RANGES[sizeAt]!;
  const ruralRange = SETTING_RANGES[settingAt]!;
  const range = hasRural
    ? `${sizeRange} voters, and ${ruralRange} of people in rural areas`
    : `${sizeRange} voters; no Census rural share here, so grouped with ${ruralRange} rural ${isRollup ? 'county areas' : 'counties'}`;
  return Object.freeze(
    isRollup
      ? { bucketKey: `statistical_rollup_${size.key}_${setting.key}`, label: `${size.label} ${settingLabel} county areas added up from town reports`, range }
      : { bucketKey: `${size.key}_${setting.key}`, label: `${size.label} ${settingLabel} counties`, range },
  );
}

/** All 48 frozen peer-group descriptors precomputed once to avoid per-row string and object allocations. */
const PEER_BUCKETS = PEER_SIZES.map((_, sizeAt) =>
  PEER_SETTINGS.map((_, settingAt) =>
    [false, true].map((hasRural) => [false, true].map((isRollup) => buildPeerBucket(sizeAt, settingAt, hasRural, isRollup))),
  ),
);

/**
 * The group of similar counties that a county is compared within: its size and how rural it is. `range` says both in numbers.
 * County areas that are added up from town reports (New England and Wisconsin) have groups of their own, so they are never
 * compared with counties that one office runs. A county of unknown size has no group.
 */
export function computePeerBucket(
  registeredVoters: number | null,
  ruralPct: number | null,
  options?: { isStatisticalCountyRollup?: boolean },
): PeerBucket | null {
  if (registeredVoters === null || !Number.isFinite(registeredVoters)) return null;
  const sizeAt = PEER_SIZES.findIndex((s) => registeredVoters < s.below);
  // Where the Census gives no rural share, a county goes with the middle (25% to 65% rural) group.
  const hasRural = ruralPct !== null && Number.isFinite(ruralPct);
  const settingAt = hasRural ? PEER_SETTINGS.findIndex((s) => ruralPct < s.below) : 1;
  return PEER_BUCKETS[sizeAt]![settingAt]![hasRural ? 1 : 0]![options?.isStatisticalCountyRollup ? 1 : 0]!;
}

/**
 * Parses Law-in-Force `tpm_mail_cure` codes (`notice_and_cure`, `cure_mismatch_only`, `notice_only`, `no_notice`).
 * Only the first two give voters notice and a way to fix the ballot.
 */
export function hasBallotCuring(raw: unknown): boolean {
  if (raw === null || raw === undefined) return false;
  const val = String(raw).trim().toLowerCase();
  if (!val) return false;
  return val === 'notice_and_cure' || (val.includes('cure') && !val.startsWith('no_'));
}

/**
 * Parses Law-in-Force `tpm_same_day_registration` codes (`yes`, `early_voting_only`, `no`, `no_registration`).
 */
export function hasSameDayRegistration(raw: unknown): boolean {
  if (raw === null || raw === undefined) return false;
  const val = String(raw).trim().toLowerCase();
  if (!val || val === 'no' || val === 'none' || val === 'false') return false;
  return val === 'yes' || val === 'early_voting_only' || val === 'true';
}

/**
 * A share across places. Counts only the ones that reported both the part and the whole, with a part that fits
 * inside the whole.
 */
export function sumPairedRatio<T>(
  rows: T[],
  getNum: (row: T) => number | null,
  getDen: (row: T) => number | null,
): { numerator: number | null; denominator: number | null; rate: number | null; matchedCount: number } {
  let numerator = 0;
  let denominator = 0;
  let matchedCount = 0;
  for (const row of rows) {
    const n = getNum(row);
    const d = getDen(row);
    if (n !== null && d !== null && d > 0 && n <= d) {
      numerator += n;
      denominator += d;
      matchedCount += 1;
    }
  }
  // Where no row has both numbers, the sums are missing, and not 0 of 0.
  return matchedCount > 0 ? { numerator, denominator, rate: numerator / denominator, matchedCount } : { numerator: null, denominator: null, rate: null, matchedCount };
}

/** An average of fewer answers is often far off by chance, so pages don't show it. The table has those from 10 on. */
export const MIN_WAIT_ANSWERS = 30;

/** How long the voters of one place told a national survey they waited. */
export interface SurveyWait {
  minutes: number;
  over30Share: number | null;
  answers: number;
  of: 'county' | 'state';
}

/** A county's own average, or its state's when `of` says so, if enough voters answered. */
export function surveyWait(row: Record<string, unknown>, of: SurveyWait['of']): SurveyWait | null {
  const prefix = of === 'county' ? 'spae_direct_wait' : 'spae_state_wait';
  const minutes = cleanNumeric(row[`${prefix}_mean_minutes`]);
  const answers = cleanNumeric(row[`${prefix}_valid_n`]) ?? 0;
  if (minutes === null || answers < MIN_WAIT_ANSWERS) return null;
  return { minutes, over30Share: cleanNumeric(row[`${prefix}_over_30m_share`], { maxRate: 1 }), answers, of };
}

/** Whose answers a county's wait time comes from. */
export const waitSource = (wait: SurveyWait | null | undefined): string =>
  wait ? `Survey answers from ${wait.answers} voters ${wait.of === 'county' ? 'here' : 'in the whole state'}` : 'Too few survey answers';

/**
 * Compares the gap between two groups across two election cycles so narrative headlines
 * match the actual numeric trajectory (widened vs narrowed vs unchanged).
 */
export function describeTwoGroupShift(
  priorA: number | null,
  latestA: number | null,
  priorB: number | null,
  latestB: number | null,
): {
  gapDirection: 'widened' | 'narrowed' | 'steady';
  groupAHigherNow: boolean;
  priorGap: number | null;
  latestGap: number | null;
} {
  const groupAHigherNow = latestA !== null && latestB !== null && latestA > latestB;
  if (priorA === null || latestA === null || priorB === null || latestB === null) {
    return { gapDirection: 'steady', groupAHigherNow, priorGap: null, latestGap: null };
  }
  const priorGap = Math.abs(priorA - priorB);
  const latestGap = Math.abs(latestA - latestB);
  const delta = latestGap - priorGap;
  if (delta > 0.0025) {
    return { gapDirection: 'widened', groupAHigherNow, priorGap, latestGap };
  }
  if (delta < -0.0025) {
    return { gapDirection: 'narrowed', groupAHigherNow, priorGap, latestGap };
  }
  return { gapDirection: 'steady', groupAHigherNow, priorGap, latestGap };
}

/**
 * Classifies an individual state's before-vs-after trajectory for StateMultiple small charts.
 * Counter-examples are always surfaced explicitly rather than hidden.
 */
export function classifyStateTrajectory(
  before: number | null,
  after: number | null,
  opts: {
    hasPolicyChange: boolean;
    riseLabel?: string;
    fallLabel?: string;
    steadyLabel?: string;
    noChangeLabel?: string;
    threshold?: number;
  },
): { tag: string; tone: 'orange' | 'blue' | 'neutral' } {
  const threshold = opts.threshold ?? 0.005;
  if (!opts.hasPolicyChange) {
    return { tag: opts.noChangeLabel ?? 'NO RULE CHANGE', tone: 'neutral' };
  }
  if (before === null || after === null) {
    return { tag: 'PARTIAL DATA', tone: 'neutral' };
  }
  const delta = after - before;
  if (delta > threshold) {
    return { tag: opts.riseLabel ?? 'ROSE AFTER CHANGE', tone: 'orange' };
  }
  if (delta < -threshold) {
    return { tag: opts.fallLabel ?? 'FELL AFTER CHANGE', tone: 'blue' };
  }
  return { tag: opts.steadyLabel ?? 'HELD STEADY', tone: 'neutral' };
}

export { erratumMatchesPlace, isDataError, MEASURE_ERRATA_PATTERNS } from './errata-match.js';

export function formatMeasureValue(
  value: number | null,
  unit: MeasureUnit,
): string {
  if (value === null || !Number.isFinite(value)) return 'No number';
  switch (unit) {
    case 'percent':
      return percent(value, value * 100 >= 10 ? 1 : 2);
    case 'per1k':
      return `${value > 0 && value < 0.05 ? 'under 0.1' : value.toFixed(1)} per 1,000`;
    case 'minutes':
      return `${value.toFixed(1)} min`;
    case 'ratio':
      return `${Math.round(value).toLocaleString('en-US')}`;
    case 'score':
      return percent(value);
    case 'per100k':
      return `${value > 0 && value < 0.05 ? 'under 0.1' : value.toFixed(1)} per 100,000`;
    case 'dollars':
      return `$${value.toFixed(2)}`;
    case 'points':
      return `${(value * 100).toFixed(1)} points`;
  }
}

const PRESERVED_GEO_ACRONYMS = new Set([
  'NBPP',
  'WELS',
  'BKP',
  'MD',
  'ED',
  'SD',
  'CD',
  'ND',
  'TS',
  'IP',
  'US',
  'DC',
]);

export function toTitleCaseCounty(raw: string): string {
  const trimmed = raw.trim();
  if (!trimmed) return '';
  // If already mixed case, keep as is
  if (trimmed !== trimmed.toUpperCase() && trimmed !== trimmed.toLowerCase()) {
    return trimmed;
  }
  const smallWords = new Set(['of', 'and', 'the', 'in', 'on', 'by', 'de', 'la', 'du']);
  const parts = trimmed.toLowerCase().split(/(\s+|-|')/);
  return parts
    .map((part, idx) => {
      if (!part || /^[\s\-']+$/.test(part)) return part;
      const upper = part.toUpperCase();
      if (PRESERVED_GEO_ACRONYMS.has(upper) || /^[tr]\d+[a-z]?$/i.test(part)) {
        return upper;
      }
      if (part === 's' && parts[idx - 1] === "'") return 's';
      if (idx > 0 && smallWords.has(part)) return part;
      if (part.startsWith('mc') && part.length > 2) {
        return 'Mc' + part[2]!.toUpperCase() + part.slice(3);
      }
      return part[0]!.toUpperCase() + part.slice(1);
    })
    .join('');
}

/**
 * Cleans truncated and coded EAVS VCU jurisdiction names into readable editorial labels
 * (e.g. `MANCHESTER-BY-THE-SEA T` -> `Manchester-by-the-Sea Town`, `DERRY 00` -> `Derry`,
 * `CONCORD 01` -> `Concord Ward 1`, `KANSAS CITY CITY` -> `Kansas City`,
 * `CITY OF MILWAUKEE - MULTIPLE COUNTIES` -> `City of Milwaukee`) without mangling
 * legitimate Maine township acronyms (`PRENTISS TWP T7 R3 NBPP`).
 */
export function formatVcuDisplayName(
  raw: string,
  opts?: { stateAbbr?: string | null; vcuAdminGrain?: string | null },
): string {
  let s = raw.trim().replace(/\s+/g, ' ');
  if (!s) return '';

  const state = (opts?.stateAbbr ?? '').trim().toUpperCase();
  const grain = (opts?.vcuAdminGrain ?? '').trim().toLowerCase();

  // Strip Wisconsin "- MULTIPLE COUNTIES" trailer (multi-county pill carries the caveat)
  s = s.replace(/\s*-\s*MULTIPLE\s+COUNTIES$/i, '');

  // Expand EAVS 23-char truncated voting district names (Maine Passamaquoddy / Penobscot)
  s = s.replace(/\bVOTING\s+D$/i, 'VOTING DISTRICT');
  s = s.replace(/\bVOTING$/i, 'VOTING DISTRICT');

  s = s.replace(/^SOUTH BURLINGTO$/i, 'SOUTH BURLINGTON');

  // Fix duplicated municipal suffix (e.g. MO "KANSAS CITY CITY" -> "KANSAS CITY")
  s = s.replace(/\b(CITY)\s+CITY$/i, '$1');
  s = s.replace(/\b(TOWN)\s+TOWN$/i, '$1');

  // Normalize NH ward codes: "DERRY 00" -> "DERRY"; "CONCORD 01" -> "CONCORD WARD 1"
  if (state === 'NH' || grain === 'ward') {
    if (/\s+00$/.test(s)) {
      s = s.replace(/\s+00$/, '');
    } else if (state === 'NH' && /\s+(\d{2})$/.test(s)) {
      s = s.replace(/\s+(\d{2})$/, (_, digits: string) => ` WARD ${Number.parseInt(digits, 10)}`);
    }
  }

  // Expand truncated single-letter municipal suffixes (e.g. "MANCHESTER-BY-THE-SEA T" -> "... TOWN")
  if (/\s+T$/i.test(s) && (!grain || grain === 'town' || grain === 'municipality')) {
    s = s.replace(/\s+T$/i, ' TOWN');
  } else if (/\s+C$/i.test(s) && grain === 'city') {
    s = s.replace(/\s+C$/i, ' CITY');
  } else if (/\s+V$/i.test(s) && grain === 'village') {
    s = s.replace(/\s+V$/i, ' VILLAGE');
  }

  return toTitleCaseCounty(s);
}

/** These states add the kind of place to every name in the survey. */
const NAMES_WITH_KIND = new Set(['CT', 'IL', 'MA', 'RI']);

/** "Boston City" is Boston, and "Hartford Town" is Hartford. The page says what kind of place it is. */
export const shortPlaceName = (displayName: string, stateAbbr: string): string =>
  NAMES_WITH_KIND.has(stateAbbr) ? displayName.replace(/ (City|Town)$/, '') : displayName;

export const officeName = (office: { name: string; stateAbbr: string }): string => shortPlaceName(office.name, office.stateAbbr);

/**
 * Extracts a normalized municipal base name for exact-match VCU search ranking
 * (e.g., "Boston City" -> "boston", "City of Milwaukee" -> "milwaukee",
 * "Bridgeport Town" -> "bridgeport").
 */
export function normalizeVcuSearchBaseName(displayName: string): string {
  return displayName
    .trim()
    .toLowerCase()
    .replace(/\s*-\s*.*county$/i, '')
    .replace(/^(city|town|village|borough)\s+of\s+/i, '')
    .replace(/\s+(city|town|village|township|borough|plantation|ward\s+\d+)$/i, '')
    .trim();
}

export function formatCompactNumber(n: number | null): string {
  if (n === null || !Number.isFinite(n)) return 'No number';
  if (Math.abs(n) >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (Math.abs(n) >= 10_000) return `${Math.round(n / 1_000).toLocaleString('en-US')}k`;
  return Math.round(n).toLocaleString('en-US');
}

/**
 * Formats Census pdb_pct_rural_pop_cen_2020 (strictly 0..100 scale) cleanly without
 * misinterpreting <1% urban counties like Los Angeles (0.88%) as 0..1 fractions.
 */
export function formatRuralPercent(ruralPct: number | null): string {
  if (ruralPct === null || !Number.isFinite(ruralPct)) return '—';
  if (ruralPct <= 0) return '0%';
  if (ruralPct < 0.1) return '<0.1%';
  if (ruralPct < 10) return `${ruralPct.toFixed(1)}%`;
  return `${Math.round(ruralPct)}%`;
}

/** Whether a number in this unit is a part of a whole, such as the rejected ballots among those sent back. */
export const isShareUnit = (unit: MeasureUnit): boolean => unit === 'percent' || unit === 'per1k';

/** The two counts behind a number. A ratio divides two different things, so it never reads as "N of D". */
export const formatCounts = (numerator: number | null, denominator: number | null, unit: MeasureUnit): string =>
  numerator === null || denominator === null ? 'No number' : [numerator, denominator].map((n) => n.toLocaleString('en-US')).join(isShareUnit(unit) ? ' of ' : ' ÷ ');

/** What the likely range of a rate is. Election offices count every ballot, so nothing here is a sample. */
export const RANGE_NOTE = 'by chance alone; these are full counts, not a sample, and mistakes in the report aren’t covered';

/**
 * Formats a 95% Wilson confidence interval using the measure's display unit so
 * per-1,000 measures render in "/ 1,000" instead of mismatched "%" units.
 */
export function formatWilsonCI(
  ci: WilsonCI | null | undefined,
  unit: MeasureUnit,
): string | null {
  if (!ci) return null;
  if (unit === 'per1k') {
    return `${(ci.low * 1000).toFixed(1)} – ${(ci.high * 1000).toFixed(1)} / 1,000`;
  }
  return `${percent(ci.low, 2)} – ${percent(ci.high, 2)}`;
}

const POLICY_NAME_LABELS: Record<string, string> = {
  mail_eligibility: 'Who can vote by mail',
  mail_automatic: 'Automatic mailings',
  permanent_mail_list: 'Signing up once for every mail ballot',
  mail_cure: 'Fixing a mail ballot problem',
  mail_receipt_deadline: 'Mail ballot deadline',
  drop_boxes: 'Ballot drop boxes',
  early_voting: 'Early in-person voting',
  voter_id: 'Voter ID',
  student_id: 'Student ID as voter ID',
  same_day_registration: 'Same-day registration',
  automatic_registration: 'Automatic voter registration',
  online_registration: 'Online voter registration',
  no_dpoc: 'Proof of citizenship to register',
  felony_restoration: 'Voting after a felony conviction',
  no_witness: 'Witness or notary for a mail ballot',
  ballot_return_assistance: 'Who can return your mail ballot',
};

const POLICY_VALUE_LABELS: Record<string, string> = {
  no_excuse: 'Any voter, no reason needed',
  excuse_required: 'Only with a reason the state accepts',
  excuse_covid_accepted: 'Only with a reason the state accepts. COVID was one',
  all_mail: 'All-mail voting',
  universal_mail: 'Universal mail ballots',
  ballots_mailed: 'Ballots mailed automatically',
  applications_mailed: 'Applications mailed automatically',
  any_voter: 'Any voter can',
  limited: 'Only for some voters',
  notice_and_cure: 'Voters are told and can fix it',
  cure_mismatch_only: 'Voters are told and can fix a signature that does not match',
  notice_only: 'Voters are told, with no set way to fix it',
  no_notice: 'No statewide rule to tell voters',
  postmark_grace: 'Can arrive after Election Day if mailed on time',
  election_day: 'Must arrive by Election Day',
  before_election_day: 'Must arrive before Election Day',
  strict_photo: 'Photo ID required',
  strict_non_photo: 'ID required, no photo needed',
  non_strict_photo: 'Photo ID asked for; other ways to prove who you are',
  non_strict_non_photo: 'ID asked for, no photo needed; other ways to prove who you are',
  early_voting_only: 'Early voting only',
  election_day_and_early: 'Election Day & early voting',
  available: 'Available',
  not_available: 'Not available',
  required: 'Required statewide',
  local_option: 'Allowed. Local officials decide',
  not_addressed: 'State law does not say',
  permitted: 'Permitted locally',
  prohibited: 'Prohibited',
  authorized: 'Authorized',
  dpoc_required_some: 'Some people must show a document',
  dpoc_required_all: 'Everyone must show a document',
  dpoc_state_only: 'A document is needed to vote in state and local races',
  attestation_only: 'Signing that you are a citizen is enough',
  witness_required: 'Witness signature required',
  notary_required: 'Notary required',
  designated_agent: 'A person the voter names',
  family_only: 'Only family or people you live with',
  voter_only: 'Only the voter',
  anyone: 'Anyone',
  accepted: 'Accepted',
  some: 'Only some are accepted',
  not_accepted: 'Not accepted',
  on_release: 'After prison',
  after_parole: 'After prison and parole',
  after_full_sentence: 'After the full sentence',
  after_full_sentence_plus_fines: 'After the full sentence, and payments such as fines',
  permanent_unless_restored: 'Only if the state restores it for that person',
  never_lost: 'The right is never lost',
  yes: 'Yes',
  no_registration: 'Voters don\'t have to register',
  no: 'No',
  true: 'Yes',
  false: 'No',
};

const POLICY_NONE_LABELS: Record<string, string> = {
  voter_id: 'No ID document required',
  tpm_voter_identification: 'No ID document required',
  mail_automatic: 'No automatic mailings',
  permanent_mail_list: 'No. Voters ask for a ballot each time',
  early_voting: 'Not offered',
  tpm_early_voting: 'Not offered',
  no_witness: 'No witness or notary required',
  drop_boxes: 'Not offered',
  tpm_drop_boxes: 'Not offered',
};

/**
 * Translates raw Law-in-Force policy keys (e.g. `no_dpoc`, `voter_id`) into plain English.
 */
export function formatPolicyName(policyKey: unknown): string {
  const raw = String(policyKey ?? '').trim();
  if (!raw) return 'Voting rule';
  const k = raw.toLowerCase();
  if (POLICY_NAME_LABELS[k]) return POLICY_NAME_LABELS[k]!;
  return raw.replace(/_/g, ' ').replace(/^\w/, (c) => c.toUpperCase());
}

/**
 * Translates raw Law-in-Force snake_case policy enum values into plain English,
 * resolving context-dependent tokens like `none` using the optional `policyKey`.
 */
export function formatPolicyRuleValue(raw: unknown, daysRaw?: unknown, policyKey?: string): string {
  if (raw === null || raw === undefined) return 'Not recorded';
  const strVal = String(raw).trim();
  if (!strVal) return 'Not recorded';
  const key = strVal.toLowerCase();
  const pKey = policyKey ? policyKey.trim().toLowerCase() : '';
  const base =
    key === 'none'
      ? POLICY_NONE_LABELS[pKey] ?? 'None'
      : POLICY_VALUE_LABELS[key] ??
        strVal
          .replace(/_/g, ' ')
          .replace(/^\w/, (c) => c.toUpperCase());
  const days = cleanNumeric(daysRaw);
  if (days !== null && days > 0) {
    const count = `${Math.round(days)} ${Math.round(days) === 1 ? 'day' : 'days'}`;
    // The days to fix a ballot run from Election Day. Nothing says what other counts of days run from.
    if (key === 'postmark_grace') return `Can arrive up to ${count} after Election Day if mailed on time`;
    return /cure/.test(key) ? `${base}, until ${count} after Election Day` : `${base} (${count})`;
  }
  return days === 0 && /cure/.test(key) ? `${base}, by Election Day` : base;
}

/** What state law says about checking results. A blank means nobody recorded it, not that there is no such law. */
export function formatAuditRule(required: unknown, riskLimiting: unknown): string {
  if (riskLimiting) return 'State law allows or requires a risk-limiting audit';
  if (required) return 'State law requires an audit';
  return required == null || riskLimiting == null ? 'Not recorded' : 'State law did not require an audit';
}

const COURT_STATUS_LABELS: Record<string, string> = {
  pending_or_open: 'Still open',
  terminated: 'Closed',
  decided: 'Decided',
  filed: 'Filed',
  appealed: 'Appealed',
  victory: 'Decided',
  active: 'Active',
  closed: 'Closed',
};

/**
 * Normalizes court status tokens and joins optional court name without stray separators.
 */
export function formatCourtDetail(courtName: unknown, status: unknown): string {
  const court = String(courtName ?? '').trim();
  const rawStatus = String(status ?? '').trim();
  const cleanStatus = rawStatus
    ? rawStatus
        .split(';')
        .map((part) => {
          const p = part.trim();
          const k = p.toLowerCase();
          return COURT_STATUS_LABELS[k] ?? p.replace(/_/g, ' ').replace(/^\w/, (c) => c.toUpperCase());
        })
        .filter((label, i, all) => label && all.indexOf(label) === i)
        .join('; ')
    : '';
  return [court, cleanStatus].filter(Boolean).join(' · ') || 'Court filing';
}

/**
 * Sorts items chronologically newest-first BEFORE taking a top-N slice so recent
 * laws and court filings are never truncated away by raw file order.
 */
export function sortEventsNewestFirst<T>(
  items: T[],
  getDate: (item: T) => string,
  limit?: number,
): T[] {
  const sorted = [...items].sort((a, b) => getDate(b).localeCompare(getDate(a)));
  return limit !== undefined ? sorted.slice(0, limit) : sorted;
}

export interface JargonMatch {
  questionSlug: string | null;
  topicSlug?: string;
  note: string;
  expandedTerms: string[];
}

const JARGON_MAP: Array<{ pattern: RegExp; match: JargonMatch }> = [
  {
    pattern: /\b(cure|curing|signature|nomatchsign|novotersign|usps|postmark|absentee|vbm)\b/i,
    match: {
      questionSlug: 'mail',
      note: 'Showing results for mail ballots (including ballot curing, signature checks, and postal delivery).',
      expandedTerms: ['mail', 'rejection', 'cure', 'absentee'],
    },
  },
  {
    pattern: /\b(purge|purges|a12e|a12d|nvra|eric|inactive|confirmation notice|list maintenance|churn)\b/i,
    match: {
      questionSlug: 'removals',
      note: 'Showing results for voter list removals (EAVS items A12a–A12e, NVRA confirmation notices, and ERIC membership).',
      expandedTerms: ['removals', 'purge', 'eric', 'list'],
    },
  },
  {
    pattern: /\b(prov|provisional|e1a|e1d|wrong precinct)\b/i,
    match: {
      questionSlug: 'provisional',
      note: 'Showing results for provisional ballots cast and rejected at the polls.',
      expandedTerms: ['provisional', 'rejected'],
    },
  },
  {
    pattern: /\b(uocava|fvap|fpca|fwab|military|overseas)\b/i,
    match: {
      questionSlug: 'uocava',
      note: 'Showing results for overseas and military voters (UOCAVA / FVAP records).',
      expandedTerms: ['uocava', 'overseas', 'military'],
    },
  },
  {
    pattern: /\b(dre|vvpat|bmd|rla|scanner|paperless|verified voting|audit|pollbook|epb)\b/i,
    match: {
      questionSlug: 'equipment',
      note: 'Showing results for voting equipment, paper trails (VVPAT), and post-election audits (RLA).',
      expandedTerms: ['equipment', 'dre', 'audit', 'paperless'],
    },
  },
  {
    pattern: /\b(errata|missing|sentinel|scorecard|completeness|blank)\b|(?:^|\s)(?:-99|-88)(?=\s|$)/i,
    match: {
      questionSlug: 'missing',
      note: 'Showing results for missing data, reporting completeness scores, and known EAVS errata.',
      expandedTerms: ['missing', 'reporting', 'scorecard', 'errata'],
    },
  },
  {
    pattern: /\b(purcell|shadow docket|covi|cost of voting|litigation|scotus)\b/i,
    match: {
      questionSlug: null,
      topicSlug: 'laws',
      note: 'Showing results for voting laws, court cases, and emergency Supreme Court orders.',
      expandedTerms: ['laws', 'courts', 'purcell', 'litigation'],
    },
  },
  {
    pattern: /\b(?:vra|sec203|section 203|disability|disabilities)\b|\bada\b(?!\s*(?:county\b|township\b|city\b|village\b|,|\bid\b|\bidaho\b|\bmi\b|\bmichigan\b|\boh\b|\bohio\b|\bok\b|\boklahoma\b))/i,
    match: {
      questionSlug: null,
      topicSlug: 'equal-access',
      note: 'Showing results for equal voting access, disability accommodations, and language assistance (Section 203 / VRA).',
      expandedTerms: ['equal', 'access', 'disability', 'language'],
    },
  },
];

export function expandSearchQuery(rawQuery: string): {
  tokens: string[];
  jargon: JargonMatch | null;
} {
  const cleaned = rawQuery.trim().toLowerCase();
  const tokens = cleaned
    .split(/[^a-z0-9]+/)
    .filter((t) => t.length >= 2);
  for (const entry of JARGON_MAP) {
    if (entry.pattern.test(cleaned)) {
      return {
        tokens: Array.from(new Set([...tokens, ...entry.match.expandedTerms])),
        jargon: entry.match,
      };
    }
  }
  return { tokens, jargon: null };
}

/**
 * Generates an RFC 4180 CSV string with formula-injection neutralization.
 */
export function toCsv(headers: string[], rows: Array<Array<string | number | boolean | null | undefined>>): string {
  const escapeCell = (val: string | number | boolean | null | undefined): string => {
    if (val === null || val === undefined) return '';
    let s = String(val);
    if (/^[=+\-@\t\r]/.test(s) && typeof val === 'string') {
      s = `'${s}`;
    }
    if (/[",\r\n]/.test(s)) {
      return `"${s.replace(/"/g, '""')}"`;
    }
    return s;
  };
  const lines = [headers.map(escapeCell).join(',')];
  for (const row of rows) {
    lines.push(row.map(escapeCell).join(','));
  }
  return lines.join('\r\n') + '\r\n';
}

/**
 * Where a place stands against its peers, as one number to sort by. Everything tagged "higher" comes above
 * everything "typical", and that above everything "lower". Inside a tag, the distance from typical decides.
 */
export function standing(m: { status: PeerStatus; zScore: number | null }): number | null {
  if (m.status === 'not_reported') return null;
  const z = m.zScore ?? 0;
  const tag = m.status === 'higher' ? 1 : m.status === 'lower' ? -1 : 0;
  return tag * 2 + z / (1 + Math.abs(z));
}
