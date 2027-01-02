/**
 * Cross-source 2026 mail-ballot squeeze panel for `/topics/mail-voting`.
 * Joins USPS plant-distance exposure, single-year USPS election-mail delivery scores, state
 * receipt-deadline/fix-a-ballot rules, and eligible late-ballot rejections without composite scoring.
 */
import { percent } from '../../percent.js';
import { countyPath } from '../../places.js';
import { cleanNumeric } from '../analytics.js';
import { boolVal, is50StateOrDc, normalizeFips, str, type CoreStore } from '../core-store.js';
import { wrongCounts } from '../held-back.js';
import { countOf, countStates, joinWords } from '../narrative.js';
import { isEligibleMailReasonRow } from '../site-integrity.js';
import { loadOptionalParquetTable } from '../sources.js';
import type { OptionalPanelLoader, Row } from '../topic-panels.js';
import type { DataPanel } from '../types.js';

export type MailDeadlineKind = 'strict_receipt' | 'postmark_grace' | 'unknown';
export type MailCureKind = 'no_cure' | 'has_cure' | 'unknown';

interface StateMailRules {
  readonly deadlineKind: MailDeadlineKind;
  readonly deadlineRaw: string;
  readonly cureKind: MailCureKind;
  readonly cureRaw: string;
}

interface SpmCountyScore {
  readonly avgDays: number | null;
  readonly avgOnTimePct: number | null;
  readonly avgZcta3Share: number | null;
}

interface FunnelLateCount {
  readonly returned: number;
  readonly late: number;
  readonly year: number;
}

interface MailSqueezeCounty {
  readonly fips: string;
  readonly name: string;
  readonly stateAbbr: string;
  readonly rtoShare: number;
  readonly distMiles: number;
  readonly tier: string;
  readonly crossStateShare: number | null;
  readonly facilityState: string;
  readonly spm: SpmCountyScore | null;
  readonly rules: StateMailRules;
  readonly histReturned: number | null;
  readonly histLate: number | null;
  readonly funnelFallback: FunnelLateCount | null;
}

const MAX_ROWS = 15;
const fmtInt = (v: number) => Math.round(v).toLocaleString('en-US');
const fmtLatePct = (late: number, ret: number) => percent(late / ret, late / ret > 0 && late / ret < 0.01 ? 2 : 1);
const titleCase = (raw: string) => raw.toLowerCase().replace(/\b[a-z]/g, (c) => c.toUpperCase());

function classifyDeadline(raw: unknown): MailDeadlineKind {
  const v = str(raw).toLowerCase();
  if (v === 'election_day' || v === 'before_election_day') return 'strict_receipt';
  return v === 'postmark_grace' ? 'postmark_grace' : 'unknown';
}

function classifyCure(raw: unknown): MailCureKind {
  const v = str(raw).toLowerCase();
  if (v === 'no_notice' || v === 'notice_only') return 'no_cure';
  return v === 'notice_and_cure' || v === 'cure_mismatch_only' ? 'has_cure' : 'unknown';
}

/**
 * Guard against false-positive `funnel_identity_ok = true` on all-NULL rows (e.g., Washoe 32031).
 * Requires non-null positive returned ballots and non-negative counted/rejected counts within returned.
 */
export function hasUsableFunnelCounts(r: Row): boolean {
  if (boolVal(r.funnel_identity_ok) !== true) return false;
  const returned = cleanNumeric(r.stage_4_returned, { allowNegative: true });
  const counted = cleanNumeric(r.stage_7_counted, { allowNegative: true });
  const rejected = cleanNumeric(r.stage_8_rejected_total, { allowNegative: true });
  return returned !== null && returned > 0 && counted !== null && counted >= 0 && rejected !== null && rejected >= 0 && counted + rejected <= returned;
}

/**
 * Extracts county late-arrival counts from `mail-lifecycle-funnel-7state` for one general election.
 * Drops an entire county if any channel fails `hasUsableFunnelCounts` or lacks a valid `rej_postal_late`.
 */
export function extractUsableFunnelLateCounts(rows: readonly Row[], targetYear: number): Map<string, FunnelLateCount> {
  const eid = `${targetYear}_general`;
  const byFips = new Map<string, { returned: number; late: number; invalid: boolean }>();
  for (const r of rows) {
    if (cleanNumeric(r.Year) !== targetYear || str(r.election_id).toLowerCase() !== eid) continue;
    const fips = normalizeFips(r.county_fips_2022);
    if (!/^\d{5}$/.test(fips)) continue;
    const entry = byFips.get(fips) ?? { returned: 0, late: 0, invalid: false };
    if (!hasUsableFunnelCounts(r)) {
      entry.invalid = true;
    } else {
      const returned = cleanNumeric(r.stage_4_returned)!;
      const rejected = cleanNumeric(r.stage_8_rejected_total)!;
      const late = cleanNumeric(r.rej_postal_late, { allowNegative: true });
      if (late === null || late < 0 || late > rejected) entry.invalid = true;
      else {
        entry.returned += returned;
        entry.late += late;
      }
    }
    byFips.set(fips, entry);
  }
  const usable = new Map<string, FunnelLateCount>();
  for (const [fips, e] of byFips) {
    if (!e.invalid && e.returned > 0) usable.set(fips, { returned: e.returned, late: e.late, year: targetYear });
  }
  return usable;
}

function selectLawRules(rows: readonly Row[]): { lawYear: number | null; byState: Map<string, StateMailRules> } {
  const years = rows
    .filter((r) => classifyDeadline(r.tpm_mail_receipt_deadline) !== 'unknown' || classifyCure(r.tpm_mail_cure) !== 'unknown')
    .map((r) => cleanNumeric(r.Year))
    .filter((yr): yr is number => yr !== null && Number.isInteger(yr));
  if (years.length === 0) return { lawYear: null, byState: new Map() };
  const lawYear = years.includes(2026) ? 2026 : Math.max(...years);
  const byState = new Map<string, StateMailRules>();
  for (const r of rows) {
    if (cleanNumeric(r.Year) !== lawYear) continue;
    const abbr = str(r.State_Abbr).toUpperCase();
    if (!abbr) continue;
    byState.set(abbr, {
      deadlineKind: classifyDeadline(r.tpm_mail_receipt_deadline),
      deadlineRaw: str(r.tpm_mail_receipt_deadline).toLowerCase(),
      cureKind: classifyCure(r.tpm_mail_cure),
      cureRaw: str(r.tpm_mail_cure).toLowerCase(),
    });
  }
  return { lawYear, byState };
}

function selectSpmScores(rows: readonly Row[], preferredYear: number): { spmYear: number | null; byFips: Map<string, SpmCountyScore> } {
  const electionRows = rows.filter((r) => str(r.mail_class) === 'election_mail');
  const years = electionRows.map((r) => cleanNumeric(r.Year)).filter((yr): yr is number => yr !== null && Number.isInteger(yr));
  if (years.length === 0) return { spmYear: null, byFips: new Map() };
  const spmYear = years.includes(preferredYear) ? preferredYear : Math.max(...years);
  const acc = new Map<string, { dSum: number; dN: number; oSum: number; oN: number; zSum: number; zN: number }>();
  for (const r of electionRows) {
    if (cleanNumeric(r.Year) !== spmYear) continue;
    const fips = normalizeFips(r.county_fips_2022);
    if (!/^\d{5}$/.test(fips)) continue;
    const g = acc.get(fips) ?? { dSum: 0, dN: 0, oSum: 0, oN: 0, zSum: 0, zN: 0 };
    const dy = cleanNumeric(r.weighted_avg_days_to_deliver);
    const ot = cleanNumeric(r.weighted_on_time_pct, { maxRate: 100 });
    const z3 = cleanNumeric(r.native_zcta3_weight_share, { maxRate: 1 });
    if (dy !== null) { g.dSum += dy; g.dN += 1; }
    if (ot !== null) { g.oSum += ot; g.oN += 1; }
    if (z3 !== null) { g.zSum += z3; g.zN += 1; }
    acc.set(fips, g);
  }
  const byFips = new Map<string, SpmCountyScore>();
  for (const [fips, g] of acc) {
    if (g.dN === 0 && g.oN === 0) continue;
    byFips.set(fips, {
      avgDays: g.dN > 0 ? g.dSum / g.dN : null,
      avgOnTimePct: g.oN > 0 ? g.oSum / g.oN : null,
      avgZcta3Share: g.zN > 0 ? g.zSum / g.zN : null,
    });
  }
  return { spmYear, byFips };
}

function contradictedMailFips(store: CoreStore, year: number): Set<string> {
  const contradicted = new Set<string>();
  for (const offices of store.officesByStateYear.values()) {
    for (const o of offices) {
      if (o.year === year && o.countyFips && (o.rejected.has('mail_return_rate') || o.rejected.has('mail_rejection_rate'))) {
        contradicted.add(o.countyFips);
      }
    }
  }
  return contradicted;
}

/**
 * Builds the 2026 Mail-Ballot Squeeze panel for `/topics/mail-voting`.
 * Returns `[]` cleanly when required exposure or state-rule tables are empty or yield zero qualifying counties.
 */
export async function mailSqueezePanel(
  store: CoreStore,
  loadOptional: OptionalPanelLoader = loadOptionalParquetTable,
): Promise<DataPanel[]> {
  const loadTable = (alias: string, columns: string[]): Promise<Row[]> =>
    loadOptional === loadOptionalParquetTable && !store.catalog?.tableMap?.has(alias) ? Promise.resolve([]) : loadOptional(alias, columns);
  const [rtoRows, spmRows, lawRows, funnelRows] = await Promise.all([
    loadTable('usps-rto-county-exposure-2026', ['county_fips_2022', 'State_Abbr', 'county_name', 'res_weighted_dist_to_hub_miles', 'rto_gt50mi_res_share', 'is_rto_gt50mi_majority_county', 'cross_state_processing_res_share', 'primary_processing_facility_state', 'rto_postmark_lag_risk_tier']),
    loadTable('usps-spm-county-rollup', ['Year', 'county_fips_2022', 'mail_class', 'weighted_on_time_pct', 'weighted_avg_days_to_deliver', 'native_zcta3_weight_share']),
    loadTable('law-in-force-master-panel', ['State_Abbr', 'Year', 'tpm_mail_receipt_deadline', 'tpm_mail_cure']),
    loadTable('mail-lifecycle-funnel-7state', ['Year', 'election_id', 'State_Abbr', 'county_fips_2022', 'mail_channel', 'stage_4_returned', 'stage_7_counted', 'stage_8_rejected_total', 'rej_postal_late', 'funnel_identity_ok']),
  ]);

  if (rtoRows.length === 0 || lawRows.length === 0) return [];
  const { lawYear, byState: lawByState } = selectLawRules(lawRows);
  if (lawYear === null) return [];

  const { spmYear, byFips: spmByFips } = selectSpmScores(spmRows, lawYear);
  const funnelLateByFips = extractUsableFunnelLateCounts(funnelRows, lawYear);
  const histYear = store.latestYear;
  const contradicted = contradictedMailFips(store, histYear);

  let compared = 0;
  let postmarkExcluded = 0;
  let cureExcluded = 0;
  let bothExcluded = 0;
  let unknownExposureOrLaw = 0;
  const triple: MailSqueezeCounty[] = [];

  for (const r of rtoRows) {
    const abbr = str(r.State_Abbr).toUpperCase();
    const fips = normalizeFips(r.county_fips_2022);
    if (!is50StateOrDc(store, abbr) || !/^\d{5}$/.test(fips)) continue;

    const rtoShare = cleanNumeric(r.rto_gt50mi_res_share, { maxRate: 1 });
    const distMiles = cleanNumeric(r.res_weighted_dist_to_hub_miles);
    const isMajority = boolVal(r.is_rto_gt50mi_majority_county);
    const rules = lawByState.get(abbr);
    if (
      rtoShare === null || distMiles === null || isMajority === null ||
      !rules || rules.deadlineKind === 'unknown' || rules.cureKind === 'unknown'
    ) {
      unknownExposureOrLaw += 1;
      continue;
    }

    compared += 1;
    if (rules.deadlineKind === 'postmark_grace') postmarkExcluded += 1;
    if (rules.cureKind === 'has_cure') cureExcluded += 1;
    if (rules.deadlineKind === 'postmark_grace' && rules.cureKind === 'has_cure') bothExcluded += 1;
    if (!isMajority || rules.deadlineKind !== 'strict_receipt' || rules.cureKind !== 'no_cure') continue;

    const rec = store.countyYearMap.get(`${histYear}:${fips}`);
    const held = wrongCounts(rec?.heldBack);
    const mailHeld =
      held.has('mail') ||
      held.has('mail_returned') ||
      held.has('mail_rejected') ||
      Boolean(rec?.heldBack?.counts.includes('mail_rejected'));
    const eligibleHist =
      !contradicted.has(fips) && !mailHeld && rec != null && isEligibleMailReasonRow(rec) &&
      rec.mailRet !== null && rec.mailRet > 0 &&
      rec.mailRejLate !== null && rec.mailRejLate >= 0 && rec.mailRejLate <= rec.mailRet &&
      (rec.mailRej === null || rec.mailRejLate <= rec.mailRej);

    const rawName = str(r.county_name);
    triple.push({
      fips,
      name: store.countiesByFips.get(fips)?.name ?? (rawName ? titleCase(rawName) : fips),
      stateAbbr: abbr,
      rtoShare,
      distMiles,
      tier: str(r.rto_postmark_lag_risk_tier).toLowerCase(),
      crossStateShare: cleanNumeric(r.cross_state_processing_res_share, { maxRate: 1 }),
      facilityState: str(r.primary_processing_facility_state).toUpperCase(),
      spm: spmByFips.get(fips) ?? null,
      rules,
      histReturned: eligibleHist ? rec.mailRet! : null,
      histLate: eligibleHist ? rec.mailRejLate! : null,
      funnelFallback: eligibleHist ? null : (funnelLateByFips.get(fips) ?? null),
    });
  }

  if (triple.length === 0) return [];

  const tripleStates = [...new Set(triple.map((c) => c.stateAbbr))].sort();
  const criticalCount = triple.filter((c) => c.tier === 'critical').length;
  const histPaired = triple.filter((c) => c.histLate !== null && c.histReturned !== null && c.histReturned > 0);
  const histLateSum = histPaired.reduce((s, c) => s + c.histLate!, 0);
  const histRetSum = histPaired.reduce((s, c) => s + c.histReturned!, 0);
  const nonReportingStates = tripleStates
    .filter((abbr) => !histPaired.some((c) => c.stateAbbr === abbr))
    .map((abbr) => {
      const total = triple.filter((c) => c.stateAbbr === abbr).length;
      return `${store.statesByAbbr.get(abbr)?.name ?? abbr} (${total} of ${total} not reported)`;
    });
  const scoredSpm = triple.filter((c) => c.spm?.avgDays != null);
  const slowest = [...scoredSpm]
    .sort((a, b) => (b.spm!.avgDays! - a.spm!.avgDays!) || a.fips.localeCompare(b.fips))[0];
  const spmGranularityNote =
    spmYear === null || scoredSpm.length === 0
      ? ''
      : scoredSpm.every((c) => c.spm!.avgZcta3Share === 0)
        ? `${spmYear} postal scores cover whole postal districts, so counties in the same district show the same delivery score.`
        : scoredSpm.some((c) => c.spm!.avgZcta3Share !== null && c.spm!.avgZcta3Share < 1)
          ? `${spmYear} postal scores are weighted mainly by three-digit ZIP area (falling back to the wider postal district where a ZIP area has no score), so neighboring counties sharing an area can show the same delivery score.`
          : `${spmYear} postal scores are averaged by three-digit ZIP area, so neighboring counties sharing one three-digit ZIP area show the same delivery score.`;
  const shown = [...triple]
    .sort((a, b) =>
      (b.histLate ?? -1) - (a.histLate ?? -1) ||
      (b.spm?.avgDays ?? -1) - (a.spm?.avgDays ?? -1) ||
      b.rtoShare - a.rtoShare || a.fips.localeCompare(b.fips),
    )
    .slice(0, MAX_ROWS);

  const scopeRef = triple.length === 1 ? 'that county' : `those ${fmtInt(triple.length)} counties`;
  const histSummary =
    histPaired.length > 0 && histRetSum > 0
      ? ` Of ${scopeRef}, ${fmtInt(histPaired.length)} reported consistent ${histYear} returned and late-arrival counts (${fmtInt(histLateSum)} late out of ${fmtInt(histRetSum)} returned, ${fmtLatePct(histLateSum, histRetSum)}).`
      : ` ${triple.length === 1 ? 'That county had no' : `None of those ${fmtInt(triple.length)} counties had`} consistent ${histYear} returned and late-arrival counts.`;
  const showingNote =
    histPaired.length === 0
      ? `Showing ${shown.length === triple.length ? (shown.length === 1 ? 'the 1 qualifying county' : `all ${shown.length} qualifying counties`) : `${shown.length} of ${fmtInt(triple.length)} qualifying counties`}.`
      : `Showing ${shown.length === triple.length ? (shown.length === 1 ? 'the 1 county' : `all ${shown.length} counties`) : `the ${shown.length} of ${fmtInt(triple.length)} counties`} with the most late-arriving ballots rejected in ${histYear}.`;
  const note = [
    showingNote,
    'Each factor stands side by side, with no combined score.',
    `Across all ${fmtInt(compared)} compared ${compared === 1 ? 'county' : 'counties'}, ${countOf(postmarkExcluded, 'county', 'counties')} ${postmarkExcluded === 1 ? 'allows' : 'allow'} later arrival with a timely postmark under ${lawYear} rules and ${countOf(cureExcluded, 'county', 'counties')} ${cureExcluded === 1 ? 'lets' : 'let'} voters fix a ballot problem${bothExcluded > 0 ? ` (${fmtInt(bothExcluded)} ${bothExcluded === 1 ? 'has' : 'have'} both)` : ''}.`,
    unknownExposureOrLaw > 0 ? `${countOf(unknownExposureOrLaw, 'county', 'counties')} lacked complete distance or rule records and ${unknownExposureOrLaw === 1 ? 'is' : 'are'} excluded.` : '',
    nonReportingStates.length > 0 ? `States where none of these counties reported usable ${histYear} late counts: ${joinWords(nonReportingStates)}.` : '',
    slowest && spmYear !== null
      ? `By ${spmYear} postal delivery averages alone, the slowest score ${triple.length === 1 ? 'for that county' : 'among these counties'} was ${slowest.name}, ${slowest.stateAbbr} (${slowest.spm!.avgDays!.toFixed(1)} days${slowest.spm!.avgOnTimePct !== null ? `, ${slowest.spm!.avgOnTimePct.toFixed(1)}% on time` : ''}).`
      : '',
    spmGranularityNote,
    `Distance and rules show where delays could matter in ${lawYear}, not why past ballots arrived late. Postal routes come from 2026 while ballot rejections come from ${histYear}. State rules are summarized for reference, not legal advice.`,
  ].filter(Boolean).join(' ');

  return [{
    id: 'mail-squeeze-2026',
    eyebrow: `Postal routes, ${lawYear} state rules and ${histYear} mail ballots`,
    heading: `Which counties face all three mail-ballot pressures in ${lawYear}?`,
    text:
      `${fmtInt(triple.length)} of ${fmtInt(compared)} ${compared === 1 ? 'county' : 'counties'} across ${countStates(tripleStates)} ${triple.length === 1 ? 'sits' : 'sit'} where most residents live more than 50 straight-line miles from a mail plant, ` +
      'ballots must arrive on or before Election Day with no postmark grace period, and state law offers no right to fix a ballot problem.' +
      (criticalCount > 0 ? (triple.length === 1 ? ' That county also sits where within-state first-class mail standards are three days or longer.' : ` ${fmtInt(criticalCount)} of those counties also ${criticalCount === 1 ? 'sits' : 'sit'} where within-state first-class mail standards are three days or longer.`) : '') +
      histSummary,
    table: {
      columns: ['County', 'Over 50 miles from plant', spmYear !== null ? `${spmYear} mail delivery` : 'Mail delivery', `${lawYear} deadline`, 'Fix-a-ballot rule', `Late ballots (${histYear})`],
      rows: shown.map((c) => {
        const facilityStateName = store.statesByAbbr.get(c.facilityState)?.name ?? c.facilityState;
        const outOfState = c.crossStateShare !== null && c.crossStateShare >= 0.5 && c.facilityState && c.facilityState !== c.stateAbbr ? ` · sorted in ${facilityStateName}` : '';
        const spmText = c.spm?.avgDays != null ? `${c.spm.avgDays.toFixed(1)} days${c.spm.avgOnTimePct !== null ? ` · ${c.spm.avgOnTimePct.toFixed(1)}% on time` : ''}` : null;
        const lateCell = c.histLate !== null && c.histReturned !== null && c.histReturned > 0
          ? { text: `${fmtInt(c.histLate)} of ${fmtInt(c.histReturned)} (${fmtLatePct(c.histLate, c.histReturned)})`, sort: c.histLate }
          : c.funnelFallback !== null
            ? { text: `${fmtInt(c.funnelFallback.late)} of ${fmtInt(c.funnelFallback.returned)} (${fmtLatePct(c.funnelFallback.late, c.funnelFallback.returned)}, ${c.funnelFallback.year} file)`, missing: true as const }
            : { text: 'Not reported', missing: true as const };
        return [
          { text: `${c.name}, ${c.stateAbbr}`, to: countyPath(c.stateAbbr, c.fips) },
          { text: `${Math.round(c.rtoShare * 100)}% (${Math.round(c.distMiles)} miles avg.)${c.tier === 'critical' ? ' · 3+ day mail standard' : ''}${outOfState}`, sort: c.rtoShare },
          spmText !== null ? { text: spmText, sort: c.spm!.avgDays! } : { text: 'Not recorded', missing: true as const },
          { text: c.rules.deadlineRaw === 'before_election_day' ? 'Before Election Day' : 'On Election Day' },
          { text: c.rules.cureRaw === 'notice_only' ? 'Notice only, no fix' : 'No notice or fix' },
          lateCell,
        ];
      }),
    },
    note,
    link: { label: 'Open state voting rules over time', to: '/data/law-in-force-master-panel' },
  }];
}
