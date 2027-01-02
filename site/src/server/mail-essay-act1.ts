/**
 * Act 1 (Mail Voting — postal hub distance, ballot deadlines, signature-mismatch check,
 * and who gets a flagged ballot fixed in North Carolina) pure functional builder (dd-nw0l).
 */
import { cleanNumeric, computeQuantiles, sumPairedRatio, wilsonInterval } from './analytics.js';
import { isEligibleMailReasonRow } from './site-integrity.js';
import type { CountyYearRecord } from './core-store.js';
import {
  applyK11CureSuppression,
  K_SUPPRESSION_THRESHOLD,
  type NcMailRaceInputRow,
  type NcMailRaceSuppressedRow,
} from './k11-suppression.js';

/** Banned alarmist or technical jargon that must never leak into public essay UI copy. */
export const BANNED_ESSAY_JARGON_RE =
  /\b(time\s*bomb|purge\s*fuse|a12e|bivariate|placebo|2d[- ]disclosure)\b|\bk\s*(?:>=|≥)\s*11\b/i;

export const SELF_REPORTED_RACE_FOOTER = 'Race as voters reported it';

export const LOST_VOTES_UNDERSTATEMENT_NOTE =
  'Rejection counts can miss ballots that never came back, went to the wrong address or arrived too late to be recorded. Time before voters mailed their ballots also affects delivery dates.';

export const WITNESS_NOTARY_CAVEAT =
  'Other rules differ too. Oklahoma, South Carolina and Alaska required a witness or notary signature. These figures cannot separate the effects of those rules.';

export const ACT1_COPY = {
  heading: 'Did ballots from far away arrive late?',
  signatureCheckHeading: 'How often did signatures fail to match?',
  privacyHeading: 'Small groups hidden to protect voter privacy',
} as const;

export type MailDeadlineRule = 'receipt' | 'postmark';

export interface CountyMailExposureRow {
  readonly countyFips: string;
  readonly countyName: string;
  readonly stateAbbr: string;
  readonly zipPrefixes: readonly string[];
  readonly zipCodes?: readonly string[];
  readonly distanceMiles: number;
  readonly rtoGt50MiShare: number;
  /** Null where the county gave no usable number of mail ballots or voters. */
  readonly mailBallotShare: number | null;
  readonly mailReturnedCount: number | null;
  readonly mailLateRejectedCount: number | null;
  readonly mailSignatureRejectedCount: number | null;
  readonly hasDropboxAccess: boolean | null;
  readonly deadlineRule: MailDeadlineRule | null;
  readonly lateRejectionRate: number | null;
  readonly signatureMismatchRate: number | null;
}

export interface CountyMailTrip extends CountyMailExposureRow {
  readonly isOver50Miles: boolean;
}

export interface DeadlineDistanceCell {
  readonly id: string;
  readonly deadlineRule: MailDeadlineRule;
  readonly distanceBand: 'over_50mi' | 'under_or_50mi';
  readonly label: string;
  readonly countyCount: number;
  readonly lateCoverage: ReturnType<typeof rejectionCoverage>;
  readonly signatureCoverage: ReturnType<typeof rejectionCoverage>;
  readonly weightedLateRejectionRate: number | null;
  readonly weightedSignatureMismatchRate: number | null;
}

export interface FixedBallots {
  readonly fixed: number;
  readonly flagged: number;
}

/** A group's flagged ballots, next to those of white voters in the same county or counties. */
export interface CureComparison {
  readonly voters: string;
  readonly own: FixedBallots;
  readonly white: FixedBallots;
}

export interface CureGroup extends CureComparison {
  readonly counties: ReadonlyArray<CureComparison & { readonly countyName: string }>;
}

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
  readonly withFix: ReturnType<typeof rejectionTotals>;
  readonly withoutFix: ReturnType<typeof rejectionTotals>;
}

/** A county's rejected mail ballots from voters who already had another ballot accepted, where its offices counted them. */
export type RepeatsOf = (county: CountyYearRecord) => number | null;

function rejectionTotals(rows: CountyYearRecord[], contradicted: ReadonlySet<string>, repeatsOf: RepeatsOf) {
  // Match county pages: drop any county with a contradicted office or no usable rejection rate,
  // and sum paired office numerator/denominator counts for multi-town counties.
  const usable = rows.filter((r) => !contradicted.has(r.fips) && r.rates.mail_rejection_rate?.value != null);
  const paired = sumPairedRatio(
    usable,
    (r) => r.rates.mail_rejection_rate?.numerator ?? null,
    (r) => r.rates.mail_rejection_rate?.denominator ?? null,
  );
  const counted = usable.filter((r) => validPair(r.rates.mail_rejection_rate?.numerator ?? null, r.rates.mail_rejection_rate?.denominator ?? null));
  const repeats = counted.reduce((sum, r) => sum + (repeatsOf(r) ?? 0), 0);
  return {
    ...paired,
    // Those ballots leave both the rejected and the returned ones.
    rateWithoutRepeats: repeats > 0 ? (paired.numerator! - repeats) / (paired.denominator! - repeats) : paired.rate,
    stateCount: new Set(counted.map((r) => r.stateAbbr)).size,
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
): NationalNoCureSummary | null {
  const withoutFix = rejectionTotals(rows.filter((r) => rules.get(r.stateAbbr) === false), contradicted, repeatsOf);
  const withFix = rejectionTotals(rows.filter((r) => rules.get(r.stateAbbr) === true), contradicted, repeatsOf);
  if (withoutFix.rate === null || withFix.rate === null) return null;
  const fixed = sumPairedRatio(rows, (r) => cleanNumeric(r.mailCureCount), (r) => cleanNumeric(r.mailCureTot));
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
  };
}

export interface Act1MailEssayInput {
  readonly counties: readonly CountyMailExposureRow[];
  readonly ncRaceRows: readonly NcMailRaceInputRow[];
  readonly ncElectionYear?: number | null;
  readonly upstreamSuppressedGroupCount?: number;
  readonly nationalNoCureSummary?: NationalNoCureSummary | null;
  readonly electionYear?: number;
}

export interface Act1MailEssayModel {
  readonly heading: string;
  readonly signatureCheckHeading: string;
  readonly privacyHeading: string;
  readonly ncElectionYear: number | null;
  readonly leadInsight: string;
  readonly cells: readonly DeadlineDistanceCell[];
  readonly countiesByName: readonly CountyMailTrip[];
  readonly cureRows: readonly CureGroup[];
  readonly cureAnswer: string | null;
  readonly suppressedRaceRows: readonly NcMailRaceSuppressedRow[];
  readonly suppressedGroupCount: number;
  readonly collapsedStratumCount: number;
  readonly lostVotesUnderstatementFlag: true;
  readonly lostVotesUnderstatementNote: string;
  readonly raceFooter: string;
  readonly nationalNoCureSummary: NationalNoCureSummary | null;
}

/** Fails closed if banned jargon slips into any user-facing essay text. */
export function assertPlainEnglishEssayCopy(text: string): void {
  const match = BANNED_ESSAY_JARGON_RE.exec(text);
  if (match) {
    throw new Error(`Disallowed public essay jargon detected: "${match[0]}"`);
  }
}

/** Two rates this close together, as a share of the lower one, say little about a rule. */
const SMALL_GAP = 0.25;
const per100 = (rate: number) => (rate * 100).toFixed(1);

function clampUnit(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return Math.max(0, Math.min(1, value));
}

function validPair(n: number | null, d: number | null): boolean {
  return n !== null && Number.isSafeInteger(n) && n >= 0 && d !== null && Number.isSafeInteger(d) && d > 0 && n <= d;
}

export function pairedBallotRate(n: number | null, d: number | null): number | null {
  return validPair(n, d) ? n! / d! : null;
}

/** Looks up county mail-hub exposure by 5-digit ZIP, 3-digit prefix or county name. */
export function lookupZipMailExposure(
  counties: readonly CountyMailTrip[],
  rawQuery: string,
): readonly CountyMailTrip[] {
  const q = rawQuery.trim().toLowerCase();
  if (!q) return [];
  const digits = q.replace(/\D/g, '');
  const prefix3 = digits.length >= 3 ? digits.slice(0, 3) : null;
  return counties.filter((c) => {
    if (digits.length === 5 && c.zipCodes) return c.zipCodes.includes(digits);
    if (prefix3 && c.zipPrefixes.includes(prefix3)) return true;
    return (
      c.countyName.toLowerCase().includes(q) ||
      `${c.countyName}, ${c.stateAbbr}`.toLowerCase().includes(q) ||
      c.countyFips === digits
    );
  });
}

/** Missing outcomes can differ by reason. Coverage uses all known returned ballots in this cell. */
function rejectionCoverage(rows: CountyMailTrip[], field: 'mailLateRejectedCount' | 'mailSignatureRejectedCount') {
  const valid = rows.filter((r) => validPair(r[field], r.mailReturnedCount));
  const paired = sumPairedRatio(valid, (r) => r[field], (r) => r.mailReturnedCount);
  const totalReturned = rows.reduce((sum, r) => sum + (validPair(0, r.mailReturnedCount) ? r.mailReturnedCount! : 0), 0);
  return {
    ...paired, totalCount: rows.length, totalReturned,
    mailBallotShare: totalReturned > 0 && paired.denominator !== null ? paired.denominator / totalReturned : null,
    wilsonCI: wilsonInterval(paired.numerator, paired.denominator),
    amongCounties: computeQuantiles(valid.map((r) => r[field]! / r.mailReturnedCount!)),
  };
}

/** The same comparisons work within a state and across all reporting counties. */
export function buildDeadlineCells(ranked: readonly CountyMailTrip[]): DeadlineDistanceCell[] {
  const cellDefs: ReadonlyArray<{
    readonly id: string;
    readonly deadlineRule: MailDeadlineRule;
    readonly distanceBand: 'over_50mi' | 'under_or_50mi';
    readonly label: string;
  }> = [
    {
      id: 'receipt_over_50mi',
      deadlineRule: 'receipt',
      distanceBand: 'over_50mi',
      label: 'Over 50 miles from a mail plant · Due on or before Election Day',
    },
    {
      id: 'receipt_under_50mi',
      deadlineRule: 'receipt',
      distanceBand: 'under_or_50mi',
      label: '50 miles or closer · Due on or before Election Day',
    },
    {
      id: 'postmark_over_50mi',
      deadlineRule: 'postmark',
      distanceBand: 'over_50mi',
      label: 'Over 50 miles from a mail plant · Later arrival allowed with a timely postmark',
    },
    {
      id: 'postmark_under_50mi',
      deadlineRule: 'postmark',
      distanceBand: 'under_or_50mi',
      label: '50 miles or closer · Later arrival allowed with a timely postmark',
    },
  ];

  return cellDefs.map((def) => {
    const subset = ranked.filter(
      (r) =>
        r.deadlineRule === def.deadlineRule &&
        (def.distanceBand === 'over_50mi' ? r.isOver50Miles : !r.isOver50Miles),
    );
    const lateCoverage = rejectionCoverage(subset, 'mailLateRejectedCount');
    const signatureCoverage = rejectionCoverage(subset, 'mailSignatureRejectedCount');
    return {
      ...def, lateCoverage, signatureCoverage,
      countyCount: subset.length,
      weightedLateRejectionRate: lateCoverage.rate,
      weightedSignatureMismatchRate: signatureCoverage.rate,
    };
  });
}

const LATE_RULE_WORDS: Readonly<Record<MailDeadlineRule, string>> = {
  receipt: 'where ballots were due on or before Election Day',
  postmark: 'where later arrival was allowed with a timely postmark',
};
const MIN_LATE_DIFF_WITHOUT_CI = 0.001;

/**
 * Whether late ballots were more common far from a mail plant, under each kind of deadline that has both rates. Null
 * where none has. A difference is not a cause, so the page says so next to it.
 */
export function lateByDistance(cells: readonly DeadlineDistanceCell[]): string | null {
  const cellOf = (rule: MailDeadlineRule, band: DeadlineDistanceCell['distanceBand']) =>
    cells.find((c) => c.deadlineRule === rule && c.distanceBand === band);
  const pairs = (['receipt', 'postmark'] as const)
    .map((rule) => {
      const farCell = cellOf(rule, 'over_50mi');
      const nearCell = cellOf(rule, 'under_or_50mi');
      const far = farCell?.weightedLateRejectionRate ?? null;
      const near = nearCell?.weightedLateRejectionRate ?? null;
      if (far === null || near === null) return null;
      const farCi = farCell?.lateCoverage?.wilsonCI;
      const nearCi = nearCell?.lateCoverage?.wilsonCI;
      const notByChance = farCi && nearCi ? farCi.low > nearCi.high : far - near >= MIN_LATE_DIFF_WITHOUT_CI;
      const isHigher = notByChance && far >= near * (1 + SMALL_GAP);
      return { rule, isHigher };
    })
    .filter((p): p is { rule: MailDeadlineRule; isHigher: boolean } => p !== null);
  if (pairs.length === 0) return null;
  const higher = pairs.filter((p) => p.isHigher);
  const under = pairs.length === 2 ? ', under either kind of deadline' : '';
  if (higher.length === 0) return `Late ballots were no more common in counties with long trips${under}.`;
  if (higher.length === pairs.length) return `Late ballots were more common in counties with long trips${under}. Other differences between the counties could be behind that.`;
  const notHigher = pairs.find((p) => !p.isHigher)!;
  return `Late ballots were more common in counties with long trips ${LATE_RULE_WORDS[higher[0]!.rule]}, but not ${LATE_RULE_WORDS[notHigher.rule]}. Other differences between the counties could be behind that.`;
}

const rateOf = (b: FixedBallots) => b.fixed / b.flagged;
const addUp = (all: readonly FixedBallots[]): FixedBallots => ({
  fixed: all.reduce((sum, b) => sum + b.fixed, 0),
  flagged: all.reduce((sum, b) => sum + b.flagged, 0),
});

/** North Carolina's file writes the groups in capitals, such as "BLACK OR AFRICAN AMERICAN". */
export const sayVoters = (race: string) =>
  race.toUpperCase() === 'UNDESIGNATED' ? 'voters who gave no race' : `${race.toLowerCase().replace(/\b(?!or\b)[a-z]/g, (c) => c.toUpperCase())} voters`;

/**
 * Counties differ a lot in how many flagged ballots get fixed: in one, all of them were. So each group stands next to
 * white voters in the same counties, and only counties where both can be shown count.
 */
export function compareCures(rows: readonly NcMailRaceSuppressedRow[]): CureGroup[] {
  const counties = new Map<string, { name: string; byRace: Map<string, FixedBallots> }>();
  for (const r of rows) {
    if (
      r.isSuppressed ||
      r.race.toUpperCase() === 'ALL_SUPPRESSED' ||
      (r.mailChannel && r.mailChannel !== 'domestic_mail') ||
      r.ballotsFlagged === null ||
      r.ballotsFlagged <= 0 ||
      r.ballotsCured === null ||
      r.ballotsCured < 0 ||
      r.ballotsCured > r.ballotsFlagged
    ) continue;
    const county = counties.get(r.countyFips) ?? { name: r.countyName, byRace: new Map<string, FixedBallots>() };
    const race = r.race.toUpperCase();
    const before = county.byRace.get(race);
    county.byRace.set(race, addUp([...(before ? [before] : []), { fixed: r.ballotsCured, flagged: r.ballotsFlagged }]));
    counties.set(r.countyFips, county);
  }
  const groups = new Map<string, Array<CureGroup['counties'][number]>>();
  for (const { name, byRace } of counties.values()) {
    const white = byRace.get('WHITE');
    if (!white) continue;
    for (const [race, own] of byRace) {
      if (race !== 'WHITE') groups.set(race, [...(groups.get(race) ?? []), { countyName: name, voters: sayVoters(race), own, white }]);
    }
  }
  return [...groups.values()]
    .map((pairs) => ({
      voters: pairs[0]!.voters,
      own: addUp(pairs.map((p) => p.own)),
      white: addUp(pairs.map((p) => p.white)),
      counties: pairs.sort((a, b) => a.countyName.localeCompare(b.countyName)),
    }))
    .sort((a, b) => b.counties.length - a.counties.length || a.voters.localeCompare(b.voters));
}

/** A group in one or two counties is shown, but says nothing about the state. */
const MIN_CURE_COUNTIES = 3;

function cureAnswer(groups: readonly CureGroup[]): string | null {
  const said = groups.filter((g) => g.counties.length >= MIN_CURE_COUNTIES).map((g) => {
    const lower = g.counties.filter((c) => rateOf(c.own) < rateOf(c.white)).length;
    const higher = g.counties.filter((c) => rateOf(c.own) > rateOf(c.white)).length;
    const total = g.counties.length;
    if (lower > total / 2) {
      return `In ${lower === total ? `all ${total}` : `${lower} of the ${total}`} counties where we can show both, ballots of ${g.voters} were fixed less often than those of white voters.`;
    }
    if (higher > total / 2) {
      return `In ${higher === total ? `all ${total}` : `${higher} of the ${total}`} counties where we can show both, ballots of ${g.voters} were fixed more often than those of white voters.`;
    }
    return `In the ${total} counties where we can show both, whether ballots of ${g.voters} were fixed more or less often than those of white voters varied by county.`;
  });
  return said.length > 0 ? said.join(' ') : null;
}

/** Builds the complete Act 1 (Mail Voting) view model from county exposure and NC race rows. */
export function buildAct1MailEssay(input: Act1MailEssayInput): Act1MailEssayModel {
  const national = input.nationalNoCureSummary ?? null;

  const counties: CountyMailTrip[] = input.counties
    .map((c) => {
      const distanceMiles = Number.isFinite(c.distanceMiles) && c.distanceMiles >= 0 ? c.distanceMiles : 0;
      const rtoShare = clampUnit(c.rtoGt50MiShare);
      const mailShare = cleanNumeric(c.mailBallotShare, { maxRate: 1 });
      return {
        ...c,
        distanceMiles,
        rtoGt50MiShare: rtoShare,
        mailBallotShare: mailShare,
        lateRejectionRate: pairedBallotRate(c.mailLateRejectedCount, c.mailReturnedCount),
        signatureMismatchRate: pairedBallotRate(c.mailSignatureRejectedCount, c.mailReturnedCount),
        isOver50Miles: distanceMiles > 50 || rtoShare >= 0.5,
      };
    })
    .sort((a, b) => a.countyName.localeCompare(b.countyName) || a.stateAbbr.localeCompare(b.stateAbbr) || a.countyFips.localeCompare(b.countyFips));

  const cells = buildDeadlineCells(counties);

  const suppression = applyK11CureSuppression(input.ncRaceRows, K_SUPPRESSION_THRESHOLD);
  const cureRows = compareCures(suppression.rows);

  const asFiled = national && [per100(national.noCureRejectionRate), per100(national.cureStateRejectionRate)];
  const fairer = national && [national.withoutFix.rateWithoutRepeats, national.withFix.rateWithoutRepeats].map((rate) => per100(rate!));
  const sayFairer = national !== null && String(asFiled) !== String(fairer);
  // The last sentence sums up the rates without the second ballots, where they are shown.
  const ratio = sayFairer ? national.withoutFix.rateWithoutRepeats! / national.withFix.rateWithoutRepeats! : (national?.noCureRatio ?? null);
  const leadInsight = national
    ? `In ${national.year}, offices rejected ${per100(national.noCureRejectionRate)} of every 100 returned mail ballots in the ` +
      `${national.noCureStateCount} states without a rule letting voters fix a ballot problem. ` +
      `In the states that let voters fix one, they rejected ${per100(national.cureStateRejectionRate)}.` +
      (sayFairer
        ? ` Some of these ballots came from voters who already had another ballot accepted. Without the ones that offices counted, it was ${fairer![0]} and ${fairer![1]}.`
        : '') +
      (ratio !== null && Math.abs(ratio - 1) < SMALL_GAP ? ' That is a small difference.' : '')
    : 'We lack comparable reports for states with and without a rule letting voters fix a ballot problem.';

  const ncElectionYear =
    input.ncElectionYear ?? (input.ncRaceRows.length > 0 ? input.ncRaceRows[0]!.year : null);
  const upstreamSuppressed = Math.max(0, Math.round(input.upstreamSuppressedGroupCount ?? 0));

  return {
    heading: ACT1_COPY.heading,
    signatureCheckHeading: ACT1_COPY.signatureCheckHeading,
    privacyHeading: ACT1_COPY.privacyHeading,
    ncElectionYear,
    leadInsight,
    cells,
    countiesByName: counties,
    cureRows,
    cureAnswer: cureAnswer(cureRows),
    suppressedRaceRows: suppression.rows,
    suppressedGroupCount: upstreamSuppressed + suppression.suppressedRowCount,
    collapsedStratumCount: suppression.collapsedStratumCount,
    lostVotesUnderstatementFlag: true,
    lostVotesUnderstatementNote: LOST_VOTES_UNDERSTATEMENT_NOTE,
    raceFooter: SELF_REPORTED_RACE_FOOTER,
    nationalNoCureSummary: national,
  };
}
