/**
 * Barrel facade for the Two-Act Mail & Voter-Roll Visual Essay (dd-nw0l).
 * Re-exports cohesive sibling modules (`k11-suppression`, `mail-essay-act1`,
 * `voter-roll-essay-act2`) while keeping each domain seam well within CODE_STYLE.md budgets.
 */
export {
  applyK11CureSuppression,
  K_SUPPRESSION_THRESHOLD,
  k11StratumKey,
  validateKThreshold,
  type K11CureSuppressionResult,
  type K11SuppressionOptions,
  type NcMailRaceInputRow,
  type NcMailRaceSuppressedRow,
} from './k11-suppression.js';

export {
  ACT1_COPY,
  assertPlainEnglishEssayCopy,
  BANNED_ESSAY_JARGON_RE,
  buildAct1MailEssay,
  buildDeadlineCells,
  lateByDistance,
  pairedBallotRate,
  nationalMailComparison,
  lookupZipMailExposure,
  LOST_VOTES_UNDERSTATEMENT_NOTE,
  SELF_REPORTED_RACE_FOOTER,
  WITNESS_NOTARY_CAVEAT,
  type Act1MailEssayInput,
  type Act1MailEssayModel,
  type CountyMailExposureRow,
  type CureAdjustmentMode,
  type CureGapDumbbellRow,
  type DeadlineDistanceCell,
  type MailDeadlineRule,
  type NationalNoCureSummary,
  type CountyMailTrip,
} from './mail-essay-act1.js';

export {
  ACT2_COPY,
  buildAct2VoterRollEssay,
  isImpossibleNoticeFiling,
  statesToExplain,
  type Act2VoterRollInput,
  type Act2VoterRollModel,
  type EricExitStateSparkline,
  type EricGroup,
  type EricNoticeStateRow,
  type EricSlopeGroupSummary,
  type ImpossibleCountyNoticeFiling,
  type NoticeAccountingAnomaly,
  type NoticeRateState,
} from './voter-roll-essay-act2.js';
