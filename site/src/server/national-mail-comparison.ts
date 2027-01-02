/**
 * Server-only national no-cure vs. cure-state mail rejection comparison (`nationalMailComparison`).
 * Kept separate from browser-bundled `mail-essay-act1.ts` so importing `MIN_REPEATS` from
 * `repeat-ballots.ts` never pulls server parquet/filesystem modules into the Vite client bundle.
 */
import { cleanNumeric, sumPairedRatio } from './analytics.js';
import { MIN_TOWN_BASE, type CountyYearRecord } from './core-store.js';
import { MIN_REPEATS } from './repeat-ballots.js';
import { isEligibleMailReasonRow } from './site-integrity.js';
import { validPair, WITNESS_NOTARY_CAVEAT } from './mail-essay-act1.js';

/** A county's rejected mail ballots from voters who already had another ballot accepted, where its offices reported them. */
export type RepeatsOf = (county: CountyYearRecord) => number | null;

export interface NationalNoCureSummary {
  readonly year: number;
  readonly noCureStateCount: number;
  readonly cureStateCount: number;
  readonly noCureRejectionRate: number;
  readonly cureStateRejectionRate: number;
  readonly noCureRatio: number | null;
  readonly missingSignatureRatio: number | null;
  readonly cureReportingCounties: number;
  readonly offeredCures: number | null;
  readonly uncuredShare: number | null;
  readonly witnessNotaryCaveat: string;
  readonly smallMailGapNote?: string | null;
  readonly withFix: ReturnType<typeof rejectionTotals>;
  readonly withoutFix: ReturnType<typeof rejectionTotals>;
}

function rejectionTotals(
  rows: CountyYearRecord[],
  contradicted: ReadonlySet<string>,
  repeatsOf: RepeatsOf,
  smallGapCounties: ReadonlySet<string> = new Set(),
) {
  // Match county pages: drop any county with a contradicted office or no usable rejection rate,
  // and sum paired office numerator/denominator counts for multi-town counties.
  const usable = rows.filter((r) => !contradicted.has(r.fips) && r.rates.mail_rejection_rate?.value != null);
  const paired = sumPairedRatio(
    usable,
    (r) => r.rates.mail_rejection_rate?.numerator ?? null,
    (r) => r.rates.mail_rejection_rate?.denominator ?? null,
  );
  const counted = usable.filter((r) => validPair(r.rates.mail_rejection_rate?.numerator ?? null, r.rates.mail_rejection_rate?.denominator ?? null));
  let repeats = 0;
  let missingRepeats = 0;
  let missingRepeatReturned = 0;
  for (const r of counted) {
    const countyNum = r.rates.mail_rejection_rate!.numerator!;
    const countyDen = r.rates.mail_rejection_rate!.denominator!;
    const rep = repeatsOf(r);
    if (rep !== null && Number.isFinite(rep) && rep >= 0 && rep <= countyNum) {
      repeats += rep;
    } else if (countyNum > 0) {
      missingRepeats += 1;
      missingRepeatReturned += countyDen;
    }
  }
  const remaining = paired.denominator !== null ? paired.denominator - repeats : null;
  // Those ballots leave both the rejected and the returned ones. Fail closed when repeats are too few
  // (< MIN_REPEATS), exceed rejected ballots, or leave fewer than MIN_TOWN_BASE remaining ballots.
  const rateWithoutRepeats =
    paired.numerator !== null && paired.denominator !== null && remaining !== null && remaining >= MIN_TOWN_BASE &&
    (repeats === 0 || (repeats >= MIN_REPEATS && repeats <= paired.numerator))
      ? (paired.numerator - repeats) / remaining
      : null;
  const stateAbbrs = [...new Set(counted.map((r) => r.stateAbbr))].sort();
  const smallGapCount = counted.filter((r) => smallGapCounties.has(r.fips)).length;
  return {
    ...paired,
    smallGapCount,
    repeats,
    missingRepeats,
    missingRepeatReturned,
    missingRepeatReturnedShare: paired.denominator !== null && paired.denominator > 0 ? missingRepeatReturned / paired.denominator : null,
    rateWithoutRepeats,
    stateAbbrs,
    stateCount: stateAbbrs.length,
    totalCount: rows.length,
    unsignedRate: sumPairedRatio(
      usable.filter((r) => isEligibleMailReasonRow(r)),
      (r) => cleanNumeric(r.mailRejNoSig),
      (r) => cleanNumeric(r.mailRet),
    ).rate,
  };
}

/** Use every county with a known election rule, excluding contradicted or incomplete rejection rates. */
export function nationalMailComparison(
  year: number,
  rows: CountyYearRecord[],
  rules: ReadonlyMap<string, boolean>,
  contradicted: ReadonlySet<string> = new Set(),
  repeatsOf: RepeatsOf = () => null,
  smallGapCounties: ReadonlySet<string> = new Set(),
): NationalNoCureSummary | null {
  const withoutFix = rejectionTotals(rows.filter((r) => rules.get(r.stateAbbr) === false), contradicted, repeatsOf, smallGapCounties);
  const withFix = rejectionTotals(rows.filter((r) => rules.get(r.stateAbbr) === true), contradicted, repeatsOf, smallGapCounties);
  if (withoutFix.rate === null || withFix.rate === null) return null;
  const fixed = sumPairedRatio(rows, (r) => cleanNumeric(r.mailCureCount), (r) => cleanNumeric(r.mailCureTot));
  const smallMailGapNote =
    withoutFix.smallGapCount + withFix.smallGapCount > 0
      ? 'Includes counties whose counted and rejected mail ballots are off by less than 1%.'
      : null;
  return {
    year, withoutFix, withFix,
    noCureStateCount: withoutFix.stateCount,
    cureStateCount: withFix.stateCount,
    noCureRejectionRate: withoutFix.rate,
    cureStateRejectionRate: withFix.rate,
    noCureRatio: withFix.rate > 0 ? withoutFix.rate / withFix.rate : null,
    missingSignatureRatio: withoutFix.unsignedRate !== null && withFix.unsignedRate !== null && withFix.unsignedRate > 0
      ? withoutFix.unsignedRate / withFix.unsignedRate : null,
    cureReportingCounties: fixed.matchedCount,
    offeredCures: fixed.denominator,
    uncuredShare: fixed.rate === null ? null : 1 - fixed.rate,
    witnessNotaryCaveat: WITNESS_NOTARY_CAVEAT,
    smallMailGapNote,
  };
}
