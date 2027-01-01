import { str } from './analytics.js';
import type { AuditabilityDetails } from './types.js';

const SINGLE = 'tier_2a_single_source_outlier';
const CROSS = 'tier_2b_cross_source_divergence';
const REVIEW = 'tier_2c_human_reviewed_unresolved';

const SIGNALS = {
  far_from_state_count: [CROSS, 'state_admin_mail'],
  far_from_deaths: [CROSS, 'census_deaths'],
  checked_one_by_one: [REVIEW, 'manual_review'],
  active_voters_near_ballots: [SINGLE, 'eavs_internal_ratio'],
  contradicted_by_own_answers: [SINGLE, 'eavs_internal_ratio'],
  list_does_not_balance: [SINGLE, 'eavs_internal_ratio'],
  zero_unlike_similar_offices: [SINGLE, 'eavs_peer_size'],
  far_from_other_surveys: [SINGLE, 'eavs_longitudinal'],
  zero_unlike_other_surveys: [SINGLE, 'eavs_longitudinal'],
  state_far_from_other_surveys: [SINGLE, 'eavs_longitudinal'],
} as const;

const EXPLANATIONS = {
  state_admin_mail: "Differs from the state's own file",
  census_deaths: 'Differs from Census death estimates',
  manual_review: 'We looked into it and could not settle it',
  eavs_internal_ratio: 'Differs from another count in the same survey',
  eavs_peer_size: 'Differs from surveys of similar offices',
  eavs_longitudinal: "Differs from this office's other surveys",
} as const;

type Signal = (typeof SIGNALS)[keyof typeof SIGNALS];
export type CorroborationAnchor = Signal[1];

export function evidenceSignal(row: Record<string, unknown>): { tier: Signal[0]; anchor: CorroborationAnchor; label: string } | null {
  const reason = str(row.reason);
  const fallback = Object.hasOwn(SIGNALS, reason) ? SIGNALS[reason as keyof typeof SIGNALS] : undefined;
  const published = Object.values(SIGNALS).find(([tier, anchor]) => tier === row.signal_tier && anchor === row.corroboration_anchor);
  // An older release has no classification. A conflicting pair must not mislabel the comparison.
  const pair = published && (!fallback || (published[0] === fallback[0] && published[1] === fallback[1]))
    ? published : fallback;
  if (!pair) return null;
  const [tier, anchor] = pair;
  return {
    tier, anchor,
    label: anchor === 'eavs_longitudinal' && row.level === 'state'
      ? "Differs from this state's other surveys"
      : EXPLANATIONS[anchor],
  };
}

const PLAIN_WORDS: Record<string, string> = {
  HMPB: 'hand-marked paper ballot',
  BMD: 'ballot-marking machine',
  DRE: 'direct-recording voting machine',
  RLA: 'risk-limiting hand check',
  CVR: 'ballot-by-ballot record',
  EAVS: 'federal election survey',
};

export const plainEvidence = (value: string) => value
  .replace(/\b(HMPB|BMD|DRE|RLA|CVR|EAVS)(s?)\b/g, (_, word: string, plural: string) => `${PLAIN_WORDS[word]}${plural}`)
  .replace(/\bE[1-5]\b/g, 'survey question')
  .replace(/\bcatch-up purge\b/g, 'catch-up on voter list updates');

const MAIL = 'First-time voters can face additional identity checks. Where voters can fix a missing signature, some ballots that initially have a problem can still be counted.';
const DEATHS = 'An office can take voters off the list several years after they died. The Census estimate covers deaths during a two-year period.';
const COUNTING = 'State rules affect when officials can start processing mail ballots. Early results can include a different mix of ballots than the final count.';

/** Add a mechanism only where the page is already discussing the corresponding measure. */
export function possibleExplanations(measure: string, anchor?: CorroborationAnchor): string[] {
  if (measure === 'remov_death' && anchor === 'census_deaths') return [DEATHS];
  if (['mail_rejection_rate', 'mail_return_rate', 'mailRejected', 'mailReturned', 'mailSent', 'mailCounted'].includes(measure)) return [MAIL];
  if (['turnout_rate', 'turnout_of_registered', 'ballots'].includes(measure)) return [COUNTING];
  return [];
}

export function voteCountExplanation(auditability?: AuditabilityDetails): string[] {
  const difference = auditability?.voteCountDifference;
  if (!difference) return [];
  const scope = auditability?.county ? 'statewide ' : '';
  return [`A scanner and a person can read a faint mark differently. The published ${scope}check reports a total difference of ${difference.toLocaleString('en-US')} ${difference === 1 ? 'vote' : 'votes'}.`];
}
