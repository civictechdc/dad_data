/**
 * Act 1 (Mail Voting — postal hub distance, ballot deadlines, signature-mismatch check,
 * and self-reported NC cure-gap dumbbell) pure functional builder (dd-nw0l).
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

export const SELF_REPORTED_RACE_FOOTER = 'Self-reported race · Zero algorithmic guessing';

export const LOST_VOTES_UNDERSTATEMENT_NOTE =
  'Documented mail ballot rejections understate true lost votes by mail because unreturned requested ballots, undeliverable mail, and uncounted late arrivals often sit outside rejection counts. Send-to-return days also include time at home before mailing, not postal transit alone.';

export const WITNESS_NOTARY_CAVEAT =
  'Some states without ballot curing (including Oklahoma, South Carolina, and Alaska) also require witness or notary signatures, which can raise rejections separately from curing rules.';

export const ACT1_COPY = {
  heading: 'Longer mail-hub trips & tight ballot deadlines',
  signatureCheckHeading: 'Check: ballots rejected for signature issues (not mail speed)',
  privacyHeading: 'Small groups hidden to protect voter privacy',
  exposureModes: {
    mail_weighted: 'Mail-weighted risk (Default)',
    raw_route: 'Raw route exposure',
  },
  exposureHeadingLabels: {
    mail_weighted: 'mail-weighted risk',
    raw_route: 'raw route exposure',
  },
  adjustmentModes: {
    unadjusted: 'Unadjusted',
    controlled: 'First-time mail & county-controlled',
  },
} as const;

export type MailExposureMode = 'mail_weighted' | 'raw_route';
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
}

export interface RankedCountyMailExposure extends CountyMailExposureRow {
  readonly exposureScore: number;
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

export interface NationalNoCureSummary {
  readonly noCureStateCount: number;
  readonly noCureRejectionRate: number;
  readonly cureStateRejectionRate: number;
  readonly noCureRatio: number;
  readonly missingSignatureRatio: number;
  readonly cureReportingOffices: number;
  readonly offeredCures: number;
  readonly uncuredShare: number;
  readonly witnessNotaryCaveat: string;
}

export interface Act1MailEssayInput {
  readonly counties: readonly CountyMailExposureRow[];
  readonly ncRaceRows: readonly NcMailRaceInputRow[];
  readonly ncElectionYear?: number | null;
  readonly upstreamSuppressedGroupCount?: number;
  readonly exposureMode?: MailExposureMode;
  readonly adjustmentMode?: CureAdjustmentMode;
  readonly nationalNoCureSummary?: NationalNoCureSummary;
}

export interface Act1MailEssayModel {
  readonly heading: string;
  readonly signatureCheckHeading: string;
  readonly privacyHeading: string;
  readonly ncElectionYear: number | null;
  readonly exposureMode: MailExposureMode;
  readonly adjustmentMode: CureAdjustmentMode;
  readonly exposureModeLabel: string;
  readonly exposureModeHeadingLabel: string;
  readonly adjustmentModeLabel: string;
  readonly leadInsight: string;
  readonly cells: readonly DeadlineDistanceCell[];
  readonly top15Lollipop: readonly RankedCountyMailExposure[];
  readonly allCountiesRanked: readonly RankedCountyMailExposure[];
  readonly cureDumbbellRows: readonly CureGapDumbbellRow[];
  readonly suppressedRaceRows: readonly NcMailRaceSuppressedRow[];
  readonly suppressedGroupCount: number;
  readonly collapsedStratumCount: number;
  readonly lostVotesUnderstatementFlag: true;
  readonly lostVotesUnderstatementNote: string;
  readonly raceFooter: string;
  readonly nationalNoCureSummary: NationalNoCureSummary;
}

export const DEFAULT_NATIONAL_NO_CURE_SUMMARY: NationalNoCureSummary = {
  noCureStateCount: 7,
  noCureRejectionRate: 0.02163,
  cureStateRejectionRate: 0.01184,
  noCureRatio: 1.83,
  missingSignatureRatio: 2.43,
  cureReportingOffices: 1_489,
  offeredCures: 578_326,
  uncuredShare: 0.466,
  witnessNotaryCaveat: WITNESS_NOTARY_CAVEAT,
};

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

/** Builds the complete Act 1 (Mail Voting) view model from county exposure and NC race rows. */
export function buildAct1MailEssay(input: Act1MailEssayInput): Act1MailEssayModel {
  const exposureMode: MailExposureMode = input.exposureMode ?? 'mail_weighted';
  const adjustmentMode: CureAdjustmentMode = input.adjustmentMode ?? 'unadjusted';
  const national = input.nationalNoCureSummary ?? DEFAULT_NATIONAL_NO_CURE_SUMMARY;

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
        exposureScore: exposureMode === 'mail_weighted' ? rtoShare * (mailShare ?? 0) : rtoShare,
      };
    })
    .sort((a, b) => b.exposureScore - a.exposureScore || a.countyFips.localeCompare(b.countyFips));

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
      label: 'Over 50 miles from hub · Must arrive by Election Day',
    },
    {
      id: 'receipt_under_50mi',
      deadlineRule: 'receipt',
      distanceBand: 'under_or_50mi',
      label: '50 miles or closer · Must arrive by Election Day',
    },
    {
      id: 'postmark_over_50mi',
      deadlineRule: 'postmark',
      distanceBand: 'over_50mi',
      label: 'Over 50 miles from hub · Postmark grace period',
    },
    {
      id: 'postmark_under_50mi',
      deadlineRule: 'postmark',
      distanceBand: 'under_or_50mi',
      label: '50 miles or closer · Postmark grace period',
    },
  ];

  const weightOf = (r: RankedCountyMailExposure) =>
    exposureMode === 'mail_weighted' ? Math.max(r.mailBallotShare ?? 0, 0.001) : 1;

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

  const leadInsight =
    `Counties more than 50 miles from a regional mail hub face tighter delivery margins when ballots must arrive by Election Day. ` +
    `Across ${national.noCureStateCount} states without ballot curing, mail ballots are rejected ${national.noCureRatio.toFixed(2)}× more often ` +
    `(${(national.noCureRejectionRate * 100).toFixed(2)}% vs ${(national.cureStateRejectionRate * 100).toFixed(2)}%), and even across ` +
    `${national.cureReportingOffices.toLocaleString('en-US')} cure-reporting offices offering ${national.offeredCures.toLocaleString('en-US')} cures, ` +
    `${(national.uncuredShare * 100).toFixed(1)}% went uncured.`;

  const ncElectionYear =
    input.ncElectionYear ?? (input.ncRaceRows.length > 0 ? input.ncRaceRows[0]!.year : null);
  const upstreamSuppressed = Math.max(0, Math.round(input.upstreamSuppressedGroupCount ?? 0));

  return {
    heading: ACT1_COPY.heading,
    signatureCheckHeading: ACT1_COPY.signatureCheckHeading,
    privacyHeading: ACT1_COPY.privacyHeading,
    ncElectionYear,
    exposureMode,
    adjustmentMode,
    exposureModeLabel: ACT1_COPY.exposureModes[exposureMode],
    exposureModeHeadingLabel: ACT1_COPY.exposureHeadingLabels[exposureMode],
    adjustmentModeLabel: ACT1_COPY.adjustmentModes[adjustmentMode],
    leadInsight,
    cells,
    top15Lollipop: ranked.filter((c) => exposureMode === 'raw_route' || c.mailBallotShare !== null).slice(0, 15),
    allCountiesRanked: ranked,
    cureDumbbellRows,
    suppressedRaceRows: suppression.rows,
    suppressedGroupCount: upstreamSuppressed + suppression.suppressedRowCount,
    collapsedStratumCount: suppression.collapsedStratumCount,
    lostVotesUnderstatementFlag: true,
    lostVotesUnderstatementNote: LOST_VOTES_UNDERSTATEMENT_NOTE,
    raceFooter: SELF_REPORTED_RACE_FOOTER,
    nationalNoCureSummary: national,
  };
}
