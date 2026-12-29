/**
 * The mail voting topic's section on distance, deadlines and fixed ballots. Pure, no I/O.
 * Its sentences are chosen by the numbers, so a heading can't say something the bars below it don't.
 */
import {
  applyK11CureSuppression,
  K_SUPPRESSION_THRESHOLD,
  type NcMailRaceInputRow,
  type NcMailRaceSuppressedRow,
} from './k11-suppression.js';

/** Banned alarmist or technical jargon that must never leak into public essay UI copy. */
export const BANNED_ESSAY_JARGON_RE =
  /\b(time\s*bomb|purge\s*fuse|a12e|bivariate|placebo|2d[- ]disclosure)\b|\bk\s*(?:>=|≥)\s*11\b/i;

export const SELF_REPORTED_RACE_FOOTER = 'Race is what voters wrote on their registration form. We don’t guess it.';

export const LOST_VOTES_UNDERSTATEMENT_NOTE =
  "Rejected ballots aren't every vote lost by mail. Some ballots are never delivered or never sent back.";

export const ACT1_COPY = {
  heading: 'Were more mail ballots late far from a mail hub?',
  signatureCheckHeading: 'Ballots rejected for a signature that didn’t match',
  signatureCheckNote:
    'Distance can’t cause a signature problem. A gap here means the two groups of counties also differ in other ways.',
  privacyHeading: 'Small groups are hidden to protect voters’ privacy',
  adjustmentModes: {
    unadjusted: 'Plain counts',
    controlled: 'Same county, same experience with mail',
  },
} as const;

export type CureAdjustmentMode = 'unadjusted' | 'controlled';
export type MailDeadlineRule = 'receipt' | 'postmark';

export interface CountyMailExposureRow {
  readonly countyFips: string;
  readonly countyName: string;
  readonly stateAbbr: string;
  readonly zipPrefixes: readonly string[];
  readonly distanceMiles: number;
  readonly rtoGt50MiShare: number;
  /** Null where the county gave no usable number of mail ballots or voters. */
  readonly mailBallotShare: number | null;
  readonly hasDropboxAccess: boolean;
  readonly deadlineRule: MailDeadlineRule;
  readonly lateRejectionRate: number | null;
  readonly signatureMismatchRate: number | null;
  /** Mail ballots sent back. Counties are added up, so a small one doesn't count as much as a large one. */
  readonly mailReturned: number | null;
}

export interface RankedCountyMailExposure extends CountyMailExposureRow {
  readonly isOver50Miles: boolean;
}

export interface DeadlineDistanceCell {
  readonly id: string;
  readonly deadlineRule: MailDeadlineRule;
  readonly distanceBand: 'over_50mi' | 'under_or_50mi';
  readonly label: string;
  readonly countyCount: number;
  readonly weightedLateRejectionRate: number | null;
  readonly weightedSignatureMismatchRate: number | null;
}

export interface CureGapDumbbellRow {
  readonly groupLabel: string;
  readonly race: string;
  readonly unadjustedCureRate: number;
  readonly controlledCureRate: number | null;
  readonly hasControlledRate: boolean;
  readonly activeCureRate: number;
  readonly flaggedCount: number;
  readonly curedCount: number;
}

/** Rejected and returned mail ballots, added up over the states with and without a rule for fixing a problem. */
export interface FixRuleTotals {
  readonly states: number;
  readonly rejected: number;
  readonly returned: number;
}
export interface FixRuleComparison {
  readonly withRule: FixRuleTotals;
  readonly withoutRule: FixRuleTotals;
}

export interface Act1MailEssayInput {
  readonly counties: readonly CountyMailExposureRow[];
  readonly ncRaceRows: readonly NcMailRaceInputRow[];
  readonly ncElectionYear?: number | null;
  readonly upstreamSuppressedGroupCount?: number;
  /** The election the late ballots are from. */
  readonly year?: number;
  readonly adjustmentMode?: CureAdjustmentMode;
  readonly fixRule?: FixRuleComparison | null;
}

export interface Act1MailEssayModel {
  readonly heading: string;
  readonly signatureCheckHeading: string;
  readonly privacyHeading: string;
  readonly ncElectionYear: number | null;
  readonly adjustmentMode: CureAdjustmentMode;
  readonly adjustmentModeLabel: string;
  readonly leadInsight: string | null;
  readonly fixRuleNote: string | null;
  readonly cells: readonly DeadlineDistanceCell[];
  readonly allCountiesRanked: readonly RankedCountyMailExposure[];
  readonly cureDumbbellRows: readonly CureGapDumbbellRow[];
  readonly suppressedRaceRows: readonly NcMailRaceSuppressedRow[];
  readonly suppressedGroupCount: number;
  readonly collapsedStratumCount: number;
  readonly lostVotesUnderstatementFlag: true;
  readonly lostVotesUnderstatementNote: string;
  readonly raceFooter: string;
}

/** Fails closed if banned jargon slips into any user-facing essay text. */
export function assertPlainEnglishEssayCopy(text: string): void {
  const match = BANNED_ESSAY_JARGON_RE.exec(text);
  if (match) {
    throw new Error(`Disallowed public essay jargon detected: "${match[0]}"`);
  }
}

function clampUnit(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return Math.max(0, Math.min(1, value));
}

function cleanRate(value: number | null): number | null {
  if (value === null || !Number.isFinite(value) || value < 0 || value > 1) return null;
  return value;
}

/** Looks up county mail-hub exposure by 5-digit ZIP, 3-digit prefix, FIPS, or county name. */
export function lookupZipMailExposure(
  counties: readonly RankedCountyMailExposure[],
  rawQuery: string,
): readonly RankedCountyMailExposure[] {
  const q = rawQuery.trim().toLowerCase();
  if (!q) return [];
  const digits = q.replace(/\D/g, '');
  const prefix3 = digits.length >= 3 ? digits.slice(0, 3) : null;
  return counties.filter((c) => {
    if (digits && c.zipPrefixes.some((p) => digits.startsWith(p) || p === prefix3)) return true;
    return (
      c.countyName.toLowerCase().includes(q) ||
      `${c.countyName}, ${c.stateAbbr}`.toLowerCase().includes(q) ||
      c.countyFips === digits
    );
  });
}

function weightedAverage(
  rows: readonly RankedCountyMailExposure[],
  valueOf: (r: RankedCountyMailExposure) => number | null,
  weightOf: (r: RankedCountyMailExposure) => number,
): number | null {
  let num = 0;
  let den = 0;
  for (const r of rows) {
    const v = valueOf(r);
    const w = weightOf(r);
    if (v !== null && Number.isFinite(v) && Number.isFinite(w) && w > 0) {
      num += v * w;
      den += w;
    }
  }
  return den > 0 ? num / den : null;
}

const per1000 = (rate: number) => (rate * 1000).toFixed(1);

/** Answers the heading from the two bars of each deadline. Null when a bar is missing. */
export function lateByDistance(cells: readonly DeadlineDistanceCell[]): string | null {
  const pair = (rule: MailDeadlineRule) => {
    const rate = (band: DeadlineDistanceCell['distanceBand']) =>
      cells.find((c) => c.deadlineRule === rule && c.distanceBand === band)?.weightedLateRejectionRate ?? null;
    const far = rate('over_50mi');
    const near = rate('under_or_50mi');
    return far === null || near === null ? null : { far: per1000(far), near: per1000(near), more: Number(per1000(far)) > Number(per1000(near)) };
  };
  const receipt = pair('receipt');
  const postmark = pair('postmark');
  if (!receipt || !postmark) return null;
  const answer = receipt.more === postmark.more ? (receipt.more ? 'Yes.' : 'No.') : 'It depends on the deadline.';
  return (
    `${answer} Where ballots had to arrive by Election Day, ${receipt.far} in every 1,000 were rejected as late in counties more than 50 miles from a mail hub, and ${receipt.near} in closer ones. ` +
    `Where a postmark by Election Day was enough, it was ${postmark.far} and ${postmark.near}.`
  );
}

/** What was rejected in states with and without a rule, and why that alone proves nothing. */
export function fixRuleNote(rule: FixRuleComparison | null): string | null {
  if (!rule || rule.withRule.returned <= 0 || rule.withoutRule.returned <= 0) return null;
  const per100 = (t: FixRuleTotals) => ((t.rejected / t.returned) * 100).toFixed(1);
  const [withRule, without] = [Number(per100(rule.withRule)), Number(per100(rule.withoutRule))];
  const answer = withRule === without ? 'No, about the same.' : withRule < without ? 'Yes.' : 'No, more were.';
  return (
    `${answer} Among places with usable numbers, ${per100(rule.withoutRule)} in every 100 mail ballots were rejected in the ${rule.withoutRule.states} states without a statewide rule for fixing a problem` +
    `, and ${per100(rule.withRule)} in the ${rule.withRule.states} with a rule. The rule may not be the reason: states also differ in what a ballot needs, such as a witness.`
  );
}

/** Builds the complete Act 1 (Mail Voting) view model from county exposure and NC race rows. */
export function buildAct1MailEssay(input: Act1MailEssayInput): Act1MailEssayModel {
  const adjustmentMode: CureAdjustmentMode = input.adjustmentMode ?? 'unadjusted';

  const ranked: RankedCountyMailExposure[] = input.counties
    .map((c) => {
      const distanceMiles = Number.isFinite(c.distanceMiles) && c.distanceMiles >= 0 ? c.distanceMiles : 0;
      const rtoShare = clampUnit(c.rtoGt50MiShare);
      const mailShare = c.mailBallotShare === null ? null : clampUnit(c.mailBallotShare);
      return {
        ...c,
        distanceMiles,
        rtoGt50MiShare: rtoShare,
        mailBallotShare: mailShare,
        lateRejectionRate: cleanRate(c.lateRejectionRate),
        signatureMismatchRate: cleanRate(c.signatureMismatchRate),
        isOver50Miles: distanceMiles > 50 || rtoShare >= 0.5,
      };
    })
    .sort((a, b) => b.distanceMiles - a.distanceMiles || a.countyFips.localeCompare(b.countyFips));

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
      label: 'Over 50 miles · must arrive by Election Day',
    },
    {
      id: 'receipt_under_50mi',
      deadlineRule: 'receipt',
      distanceBand: 'under_or_50mi',
      label: '50 miles or closer · must arrive by Election Day',
    },
    {
      id: 'postmark_over_50mi',
      deadlineRule: 'postmark',
      distanceBand: 'over_50mi',
      label: 'Over 50 miles · postmark by Election Day is enough',
    },
    {
      id: 'postmark_under_50mi',
      deadlineRule: 'postmark',
      distanceBand: 'under_or_50mi',
      label: '50 miles or closer · postmark by Election Day is enough',
    },
  ];

  const weightOf = (r: RankedCountyMailExposure) =>
    r.mailReturned !== null && Number.isFinite(r.mailReturned) ? r.mailReturned : 0;

  const cells: DeadlineDistanceCell[] = cellDefs.map((def) => {
    const subset = ranked.filter(
      (r) =>
        r.deadlineRule === def.deadlineRule &&
        (def.distanceBand === 'over_50mi' ? r.isOver50Miles : !r.isOver50Miles),
    );
    return {
      ...def,
      countyCount: subset.length,
      weightedLateRejectionRate: weightedAverage(subset, (r) => r.lateRejectionRate, weightOf),
      weightedSignatureMismatchRate: weightedAverage(subset, (r) => r.signatureMismatchRate, weightOf),
    };
  });

  const suppression = applyK11CureSuppression(input.ncRaceRows, K_SUPPRESSION_THRESHOLD);
  const byRace = new Map<
    string,
    { flagged: number; cured: number; controlledNum: number; controlledDen: number }
  >();
  for (const row of suppression.rows) {
    if (row.isSuppressed || row.race === 'ALL_SUPPRESSED') continue;
    if (row.ballotsFlagged === null || row.ballotsCured === null || row.ballotsFlagged <= 0) continue;
    const agg = byRace.get(row.race) ?? { flagged: 0, cured: 0, controlledNum: 0, controlledDen: 0 };
    agg.flagged += row.ballotsFlagged;
    agg.cured += row.ballotsCured;
    if (row.controlledCureRate !== null && Number.isFinite(row.controlledCureRate)) {
      agg.controlledNum += row.controlledCureRate * row.ballotsFlagged;
      agg.controlledDen += row.ballotsFlagged;
    }
    byRace.set(row.race, agg);
  }

  const cureDumbbellRows: CureGapDumbbellRow[] = [...byRace.entries()]
    .map(([race, agg]) => {
      const unadjustedCureRate = agg.cured / agg.flagged;
      const controlledCureRate =
        agg.controlledDen > 0 ? agg.controlledNum / agg.controlledDen : null;
      const hasControlledRate = controlledCureRate !== null;
      const activeCureRate =
        adjustmentMode === 'controlled' && hasControlledRate
          ? controlledCureRate
          : unadjustedCureRate;
      return {
        groupLabel: race,
        race,
        unadjustedCureRate,
        controlledCureRate,
        hasControlledRate,
        activeCureRate,
        flaggedCount: agg.flagged,
        curedCount: agg.cured,
      };
    })
    .sort((a, b) => a.activeCureRate - b.activeCureRate || a.race.localeCompare(b.race));

  const ncElectionYear =
    input.ncElectionYear ?? (input.ncRaceRows.length > 0 ? input.ncRaceRows[0]!.year : null);
  const upstreamSuppressed = Math.max(0, Math.round(input.upstreamSuppressedGroupCount ?? 0));

  return {
    heading: ACT1_COPY.heading,
    signatureCheckHeading: ACT1_COPY.signatureCheckHeading,
    privacyHeading: ACT1_COPY.privacyHeading,
    ncElectionYear,
    adjustmentMode,
    adjustmentModeLabel: ACT1_COPY.adjustmentModes[adjustmentMode],
    leadInsight: lateByDistance(cells),
    fixRuleNote: fixRuleNote(input.fixRule ?? null),
    cells,
    allCountiesRanked: ranked,
    cureDumbbellRows,
    suppressedRaceRows: suppression.rows,
    suppressedGroupCount: upstreamSuppressed + suppression.suppressedRowCount,
    collapsedStratumCount: suppression.collapsedStratumCount,
    lostVotesUnderstatementFlag: true,
    lostVotesUnderstatementNote: LOST_VOTES_UNDERSTATEMENT_NOTE,
    raceFooter: SELF_REPORTED_RACE_FOOTER,
  };
}
