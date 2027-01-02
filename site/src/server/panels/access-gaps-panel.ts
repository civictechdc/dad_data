/**
 * Story 6 `/topics/equal-access` panels: multi-cycle k >= 11 mail-ballot outcome gaps across
 * voter groups (`mail-lifecycle-birdie-disparities-k11`) and VRA Section 203 language-help
 * counties paired with Rule-3-verified mail-ballot rejection rates from `CoreStore`.
 * Pure builders with injected loader; enforces k >= 11 defense-in-depth and race-basis disclosure.
 */
import { countyPath } from '../../places.js';
import { cleanNumeric, formatMeasureValue } from '../analytics.js';
import { boolVal, is50StateOrDc, normalizeFips, str, type CoreStore, type CountyYearRecord } from '../core-store.js';
import type { LoadParquetOptions } from '../ddk-client.js';
import { countyLanguageHelp } from '../equal-access-panels.js';
import { K_SUPPRESSION_THRESHOLD } from '../k11-suppression.js';
import { countOf, joinWords, yearSpan } from '../narrative.js';
import { loadOptionalParquetTable } from '../sources.js';
import type { DataPanel } from '../types.js';

export const ACCESS_GAPS_TABLE_ALIAS = 'mail-lifecycle-birdie-disparities-k11';
export const ACCESS_GAPS_REQUIRED_COLUMNS = [
  'Year', 'election_type', 'State_Abbr', 'geo_level', 'geo_id', 'county_fips_2022',
  'return_channel_scope', 'outcome_metric', 'race_group', 'estimator_method',
  'denominator_n', 'numerator_n', 'rate_est', 'disparity_vs_white_pp',
  'disparity_ci95_lo_pp', 'disparity_ci95_hi_pp', 'is_k11_suppressed', 'suppression_reason',
] as const;
export const ACCESS_GAPS_OPTIONAL_COLUMNS = [
  'birdie_validation_mae_pp', 'birdie_race_free_states_status', 'source_dataset_id',
] as const;

type Row = Record<string, unknown>;
export type AccessGapsLoader = (alias: string, columns?: string[], options?: LoadParquetOptions) => Promise<Row[]>;

interface SafeDisparityRow {
  readonly year: number;
  readonly electionType: string;
  readonly stateAbbr: string;
  readonly geoLevel: 'county' | 'state';
  readonly geoId: string;
  readonly countyFips: string | null;
  readonly channelScope: string;
  readonly outcomeMetric: string;
  readonly raceGroup: string;
  readonly estimatorMethod: string;
  readonly isModeled: boolean;
  readonly denominator: number;
  readonly numerator: number;
  readonly rate: number;
  readonly disparityPp: number | null;
  readonly ciLoPp: number | null;
  readonly ciHiPp: number | null;
  readonly maePp: number | null;
}

const MIN_COUNTY_BALLOTS = 100;
const MIN_VRA_RETURNED_BALLOTS = 5_000;
const MAX_ROWS_PER_BUCKET = 5;
const MAX_DISPARITY_ROWS = 18;
const MAX_VRA_ROWS = 12;
const LEP_LABEL = 'Adults who speak limited English';

const METRIC_LABELS: Readonly<Record<string, string>> = {
  rej_total_mail_rate: 'Mail ballots rejected',
  rej_objective_envelope_rate: 'Envelope or ID rejection',
  rej_postal_late_rate: 'Arrived after deadline',
  rej_signature_mismatch_rate: 'Signature mismatch rejection',
  late_arrival_t3_t0_share: 'Arrived in final 3 days',
  cure_completion_rate: 'Fixed after flag',
};

const METRIC_PROSE: Readonly<Record<string, string>> = {
  rej_total_mail_rate: 'the mail-ballot rejection rate',
  rej_objective_envelope_rate: 'the envelope or ID rejection rate',
  rej_postal_late_rate: 'the late-arrival rejection rate',
  rej_signature_mismatch_rate: 'the signature-mismatch rejection rate',
  late_arrival_t3_t0_share: 'the share of mail ballots arriving in the final 3 days',
  cure_completion_rate: 'the share of flagged ballots fixed',
};

const GROUP_LABELS: Readonly<Record<string, string>> = {
  black_nh: 'Black',
  hispanic: 'Hispanic',
  asian_nh: 'Asian',
  aian_other_nh: 'American Indian or other',
  white_nh: 'White',
};

const n = (v: number) => Math.round(v).toLocaleString('en-US');
const pct = (v: number | null) => formatMeasureValue(v, 'percent');
const metricLabel = (m: string) => METRIC_LABELS[m] ?? m.replace(/_/g, ' ');
const metricProse = (m: string) => METRIC_PROSE[m] ?? metricLabel(m).toLowerCase();
const groupLabel = (g: string) => GROUP_LABELS[g] ?? g.replace(/_/g, ' ');
const stateName = (store: CoreStore, abbr: string) => store.statesByAbbr.get(abbr)?.name ?? abbr;

function formatPp(pp: number): string {
  const rounded = Number(pp.toFixed(1));
  return rounded === 0 ? '0.0 pts' : `${rounded > 0 ? '+' : '\u2212'}${Math.abs(rounded).toFixed(1)} pts`;
}

const formatCiRange = (lo: number | null, hi: number | null) =>
  lo === null || hi === null || hi < lo ? 'Not recorded' : `${formatPp(lo)} to ${formatPp(hi)}`;

function isSafeK11Count(num: number | null, den: number | null): num is number {
  if (num === null || den === null || !Number.isSafeInteger(num) || !Number.isSafeInteger(den)) return false;
  if (den < K_SUPPRESSION_THRESHOLD || num < 0 || num > den) return false;
  const comp = den - num;
  return (num === 0 || num >= K_SUPPRESSION_THRESHOLD) && (comp === 0 || comp >= K_SUPPRESSION_THRESHOLD);
}

const hasValidRate = (c: CountyYearRecord) => {
  const m = c.rates.mail_rejection_rate;
  return Boolean(m && m.value !== null && m.denominator !== null && m.numerator !== null && m.denominator > 0 && m.numerator >= 0 && m.numerator <= m.denominator);
};

const sliceKey = (r: SafeDisparityRow) =>
  `${r.year}|${r.electionType}|${r.stateAbbr}|${r.geoLevel}|${r.geoId}|${r.channelScope}|${r.outcomeMetric}|${r.estimatorMethod}`;

function parseSafeRows(rawRows: readonly Row[], store: CoreStore): { safe: SafeDisparityRow[]; suppressedCount: number } {
  const safe: SafeDisparityRow[] = [];
  let suppressedCount = 0;

  for (const r of rawRows) {
    if (boolVal(r.is_k11_suppressed) !== false || str(r.suppression_reason) !== 'none') {
      suppressedCount += 1;
      continue;
    }
    const year = cleanNumeric(r.Year);
    const abbr = str(r.State_Abbr).toUpperCase();
    const geoRaw = str(r.geo_level);
    const geoLevel = geoRaw === 'county' || geoRaw === 'state' ? geoRaw : null;
    const outcomeMetric = str(r.outcome_metric);
    const raceGroup = str(r.race_group);
    const estimatorMethod = str(r.estimator_method);
    const denominator = cleanNumeric(r.denominator_n);
    const numerator = cleanNumeric(r.numerator_n);
    const rate = cleanNumeric(r.rate_est, { maxRate: 1 });
    const fips = normalizeFips(r.county_fips_2022);
    const geoId = geoLevel === 'county' ? fips : str(r.geo_id) || abbr;
    if (
      !year || !Number.isSafeInteger(year) || !is50StateOrDc(store, abbr) || !geoLevel ||
      !outcomeMetric || !raceGroup || !estimatorMethod || !geoId ||
      (geoLevel === 'county' && !/^\d{5}$/.test(fips)) ||
      !isSafeK11Count(numerator, denominator) || denominator === null || rate === null
    ) {
      suppressedCount += 1;
      continue;
    }
    const dispRaw = cleanNumeric(r.disparity_vs_white_pp);
    const ciLo = cleanNumeric(r.disparity_ci95_lo_pp);
    const ciHi = cleanNumeric(r.disparity_ci95_hi_pp);
    const validCi = ciLo !== null && ciHi !== null && ciHi >= ciLo;
    safe.push({
      year, electionType: str(r.election_type) || 'election', stateAbbr: abbr, geoLevel, geoId,
      countyFips: geoLevel === 'county' ? fips : null,
      channelScope: str(r.return_channel_scope) || 'unknown',
      outcomeMetric, raceGroup, estimatorMethod,
      isModeled: estimatorMethod !== 'self_reported_exact',
      denominator, numerator, rate,
      disparityPp: dispRaw !== null && Number.isFinite(dispRaw) ? dispRaw : null,
      ciLoPp: validCi ? ciLo : null,
      ciHiPp: validCi ? ciHi : null,
      maePp: cleanNumeric(r.birdie_validation_mae_pp),
    });
  }
  return { safe, suppressedCount };
}

function buildStateSummary(rows: readonly SafeDisparityRow[], store: CoreStore): string {
  const bySlice = new Map<string, SafeDisparityRow[]>();
  for (const r of rows) {
    if (r.geoLevel !== 'state' || r.raceGroup === 'white_nh' || !r.disparityPp) continue;
    const key = `${r.stateAbbr}|${r.outcomeMetric}`;
    bySlice.set(key, [...(bySlice.get(key) ?? []), r]);
  }
  const bits: string[] = [];
  for (const [, list] of [...bySlice.entries()].sort()) {
    const latestYear = Math.max(...list.map((r) => r.year));
    const top = list.filter((r) => r.year === latestYear).sort((a, b) => Math.abs(b.disparityPp!) - Math.abs(a.disparityPp!))[0];
    if (!top) continue;
    const dir = top.disparityPp! > 0 ? 'higher than' : 'lower than';
    bits.push(`In ${stateName(store, top.stateAbbr)}'s ${top.year} ${top.electionType} election, ${metricProse(top.outcomeMetric)} for ${groupLabel(top.raceGroup)} voters was ${pct(top.rate)} (${formatPp(top.disparityPp!)} ${dir} White voters, ${formatCiRange(top.ciLoPp, top.ciHiPp)}).`);
    if (bits.length >= 2) break;
  }
  return bits.join(' ');
}

function buildMailDisparityPanel(rawRows: readonly Row[], store: CoreStore): DataPanel | null {
  if (rawRows.length === 0) return null;
  const { safe, suppressedCount } = parseSafeRows(rawRows, store);
  if (safe.length === 0) return null;

  const whiteRefs = new Set(safe.filter((r) => r.raceGroup === 'white_nh').map(sliceKey));
  // Never surface a disparity against a missing, suppressed, or differently-estimated White reference row.
  const compared = safe.filter((r) => r.raceGroup !== 'white_nh' && r.disparityPp !== null && whiteRefs.has(sliceKey(r)));
  const allZeroSlices = [...new Set(
    compared
      .filter((r) => {
        const g = compared.filter((x) => x.stateAbbr === r.stateAbbr && x.year === r.year && x.outcomeMetric === r.outcomeMetric);
        return g.length > 0 && g.every((x) => x.disparityPp === 0 && x.numerator === 0);
      })
      .map((r) => `${r.stateAbbr} ${r.year} ${r.electionType} (${metricLabel(r.outcomeMetric).toLowerCase()})`),
  )].sort();

  const buckets = new Map<string, SafeDisparityRow[]>();
  for (const r of compared) {
    if (r.geoLevel !== 'county' || r.denominator < MIN_COUNTY_BALLOTS || (r.disparityPp === 0 && r.numerator === 0)) continue;
    const key = `${r.stateAbbr}|${r.outcomeMetric}`;
    buckets.set(key, [...(buckets.get(key) ?? []), r]);
  }
  const selected = [...buckets.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .flatMap(([, list]) => list.sort((a, b) => b.denominator - a.denominator || Math.abs(b.disparityPp!) - Math.abs(a.disparityPp!)).slice(0, MAX_ROWS_PER_BUCKET))
    .slice(0, MAX_DISPARITY_ROWS);
  if (selected.length === 0) return null;

  const hasModeled = safe.some((r) => r.isModeled);
  const hasSelf = safe.some((r) => !r.isModeled);
  const maes = safe.map((r) => r.maePp).filter((v): v is number => v !== null);
  const maeText = maes.length ? ` (validation error up to ${Math.max(...maes).toFixed(1)} points)` : '';
  const raceBasisNote = hasModeled && hasSelf
    ? `Rows labeled “Self-reported” use voter registration race; rows labeled “Modeled estimate” use statistical estimates from names and Census geography${maeText} and are never compared directly against self-reported reference groups.`
    : hasModeled
      ? `All figures here are modeled statistical estimates from names and Census geography${maeText}, not self-reported voter registration race.`
      : 'Every row shown uses self-reported race from state voter registration files; no modeled race estimates (such as BISG or BIRDiE) are included in this release.';

  const stateSummary = buildStateSummary(compared, store);
  const coveredStates = joinWords([...new Set(safe.map((r) => stateName(store, r.stateAbbr)))].sort());
  const hasDropBoxSplit = safe.some((r) => r.channelScope === 'mail_only_excl_dropbox_uocava') && safe.some((r) => r.channelScope === 'all_mail_absentee_county_agg');

  return {
    id: 'mail-outcome-gaps-by-race',
    eyebrow: `State voter files, ${yearSpan(safe.map((r) => r.year))}`,
    heading: 'Where did mail-ballot rates differ across voter groups?',
    text: `${stateSummary ? `${stateSummary} ` : ''}The table lists the largest county groups with at least ${n(MIN_COUNTY_BALLOTS)} ballots where race is recorded, alongside a 95% range. ${raceBasisNote}`,
    table: {
      columns: ['County', 'Election', 'Measure', 'Group', 'Race basis', 'Rate', 'Gap vs. White', '95% range', 'Ballots'],
      rows: selected.map((r) => [
        { text: `${store.countiesByFips.get(r.countyFips!)?.name ?? r.countyFips!}, ${r.stateAbbr}`, to: countyPath(r.stateAbbr, r.countyFips!) },
        { text: `${r.stateAbbr} ${r.year} ${r.electionType}` },
        { text: metricLabel(r.outcomeMetric) },
        { text: groupLabel(r.raceGroup) },
        { text: r.isModeled ? 'Modeled estimate' : 'Self-reported' },
        { text: pct(r.rate), sort: r.rate },
        { text: formatPp(r.disparityPp!), sort: r.disparityPp },
        { text: formatCiRange(r.ciLoPp, r.ciHiPp), sort: r.ciLoPp },
        { text: n(r.denominator), sort: r.denominator },
      ]),
    },
    note: [
      `Covers only ${coveredStates}, where voters report race when registering. Differences show where outcomes diverged alongside group membership, not why.`,
      `Small groups (fewer than ${K_SUPPRESSION_THRESHOLD} ballots) and nearby totals that could reveal them are hidden to protect voter privacy (${n(suppressedCount)} of ${n(rawRows.length)} entries in this file are hidden).`,
      hasDropBoxSplit ? 'Do not rank states against each other here: North Carolina excludes drop-box and overseas ballots, while Florida includes drop boxes and covers presidential primaries.' : '',
      'Groups marked Black, Asian, or American Indian/other in North Carolina exclude voters recorded as Hispanic and can include undesignated ethnicity.',
      allZeroSlices.length > 0 ? `Unsuppressed groups in ${joinWords(allZeroSlices)} currently show 0 recorded events; some are early preliminary filings.` : '',
      'Rejected ballots do not count ballots that voters never received or never returned.',
    ].filter(Boolean).join(' '),
    link: { label: 'Open the full table and limits', to: `/data/${ACCESS_GAPS_TABLE_ALIAS}` },
  };
}

function pooledRejection(list: readonly CountyYearRecord[]) {
  let [valid, missing, ret, rej] = [0, 0, 0, 0];
  for (const c of list) {
    if (!hasValidRate(c)) { missing += 1; continue; }
    valid += 1;
    ret += c.rates.mail_rejection_rate!.denominator!;
    rej += c.rates.mail_rejection_rate!.numerator!;
  }
  return { valid, missing, rate: ret > 0 ? rej / ret : null };
}

function buildVraMailRejectionsPanel(store: CoreStore, yr: number, counties: readonly CountyYearRecord[]): DataPanel | null {
  const inScope = counties.filter((c) => is50StateOrDc(store, c.stateAbbr) && c.languageTowns !== null);
  const whole = inScope.filter((c) => c.languageTowns!.scope === 'county');
  if (whole.length === 0) return null;

  const tableRows = whole
    .filter((c) => hasValidRate(c) && c.rates.mail_rejection_rate!.denominator! >= MIN_VRA_RETURNED_BALLOTS)
    .sort((a, b) => (b.rates.mail_rejection_rate!.value ?? 0) - (a.rates.mail_rejection_rate!.value ?? 0) || (b.rates.mail_rejection_rate!.denominator ?? 0) - (a.rates.mail_rejection_rate!.denominator ?? 0))
    .slice(0, MAX_VRA_ROWS);
  if (tableRows.length === 0) return null;

  const [wholeAgg, subsetAgg, statewideAgg, noneAgg] = (['county', 'mcd_subset', 'statewide', 'none'] as const)
    .map((scope) => pooledRejection(inScope.filter((c) => c.languageTowns!.scope === scope)));
  const missingStates = [...new Set(whole.filter((c) => !hasValidRate(c)).map((c) => c.stateAbbr))].sort();
  const summaryBits = [
    wholeAgg!.rate !== null ? `${pct(wholeAgg!.rate)} in ${countOf(wholeAgg!.valid, 'whole-county VRA Section 203 county', 'whole-county VRA Section 203 counties')}` : '',
    subsetAgg!.rate !== null ? `${pct(subsetAgg!.rate)} in ${countOf(subsetAgg!.valid, 'part-county covered county', 'part-county covered counties')}` : '',
    statewideAgg!.rate !== null ? `${pct(statewideAgg!.rate)} in ${countOf(statewideAgg!.valid, 'county in statewide-covered states', 'counties in statewide-covered states')}` : '',
    noneAgg!.rate !== null ? `${pct(noneAgg!.rate)} in ${countOf(noneAgg!.valid, 'uncovered county', 'uncovered counties')}` : '',
  ].filter(Boolean);

  return {
    id: 'vra203-mail-rejections',
    eyebrow: `Federal election survey & Census language list, ${yr}`,
    heading: 'How do mail-ballot rejections look where language help is required?',
    text: `Weighted by returned mail ballots in ${yr}, rejections were ${joinWords(summaryBits)}. Below are whole-county Section 203 counties with at least ${n(MIN_VRA_RETURNED_BALLOTS)} returned mail ballots.`,
    table: {
      columns: ['County', 'Languages required', 'Adults, limited English', 'Returned mail ballots', 'Mail ballots rejected', 'Can fix mail ballot?'],
      rows: tableRows.map((c) => {
        const m = c.rates.mail_rejection_rate!;
        const lep = c.censusShares.find((s) => s.label === LEP_LABEL);
        const lang = countyLanguageHelp(store, c).value;
        return [
          { text: `${c.countyName}, ${c.stateAbbr}`, to: countyPath(c.stateAbbr, c.fips) },
          lang ? { text: lang } : { text: 'Not listed', missing: true as const },
          lep ? { text: pct(lep.share), sort: lep.share } : { text: 'No number', missing: true as const },
          { text: n(m.denominator!), sort: m.denominator },
          { text: pct(m.value), sort: m.value },
          c.lifMailCure === null ? { text: 'Not recorded', missing: true as const } : { text: c.lifMailCure ? 'Yes' : 'No', sort: c.lifMailCure ? 1 : 0 },
        ];
      }),
    },
    note: [
      'Higher rejection rates appearing alongside language-help rules do not show why ballots were rejected.',
      'Averages weight counties by returned mail ballots, keeping whole-county, part-county, and statewide-covered counties separate. Contradictory office filings are excluded.',
      wholeAgg!.missing > 0
        ? `${countOf(wholeAgg!.missing, 'whole-county Section 203 county', 'whole-county Section 203 counties')} (${joinWords(missingStates)}) had no usable mail-rejection rate in ${yr} and ${wholeAgg!.missing === 1 ? 'is' : 'are'} left out rather than treated as zero.`
        : '',
      'Limited-English shares are Census survey estimates (margins vary widely in smaller counties).',
    ].filter(Boolean).join(' '),
  };
}

/** Builds Story 6 non-duplicative `/topics/equal-access` panels with graceful empty fallback. */
export async function buildAccessGapsPanels(
  store: CoreStore,
  yr: number,
  counties: readonly CountyYearRecord[],
  loadOptional: AccessGapsLoader = loadOptionalParquetTable,
): Promise<DataPanel[]> {
  const rawRows = await loadOptional(
    ACCESS_GAPS_TABLE_ALIAS,
    [...ACCESS_GAPS_REQUIRED_COLUMNS],
    { optionalColumns: [...ACCESS_GAPS_OPTIONAL_COLUMNS] },
  );
  const disparityPanel = buildMailDisparityPanel(rawRows, store);
  const vraPanel = buildVraMailRejectionsPanel(store, yr, counties);
  return [disparityPanel, vraPanel].filter((p): p is DataPanel => p !== null);
}
