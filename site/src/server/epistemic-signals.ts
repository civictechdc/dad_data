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

// Each of these stands under "What don't we know?". So it starts with what the numbers leave open, then says what could be behind it.
const REJECTED = 'How many rejected mail ballots came from first-time voters, who can face extra identity checks. The survey doesn\'t ask.';
const NOT_BACK = "Why some mail ballots never came back. The survey doesn't ask. Some of those voters may have voted in person.";
const DEATHS = "Why the number of voters taken off the list after they died doesn't fit the Census estimate of deaths. An office can take a voter off several years after they died, and the estimate covers only two years.";
const TURNOUT = "Why people did or didn't vote. These numbers count ballots. Nobody asked the voters.";

/** Add an open question only where the page is already discussing the corresponding measure. */
export function possibleExplanations(measure: string, anchor?: CorroborationAnchor, value?: number | null): string[] {
  if (measure === 'remov_death' && anchor === 'census_deaths') return [DEATHS];
  if (['mail_rejection_rate', 'mailRejected'].includes(measure)) return value === 0 ? [] : [REJECTED];
  if (['mail_return_rate', 'mailReturned', 'mailSent'].includes(measure)) {
    return measure === 'mail_return_rate' && value !== null && value !== undefined && value >= 1 ? [] : [NOT_BACK];
  }
  if (['turnout_rate', 'turnout_of_registered', 'ballots'].includes(measure)) return [TURNOUT];
  return [];
}

export function voteCountExplanation(auditability?: AuditabilityDetails): string[] {
  const difference = auditability?.voteCountDifference;
  if (!difference) return [];
  const where = auditability?.county ? 'across the state in the check after the election' : "in the state's check after the election";
  return [`Why people and machines counted ${difference.toLocaleString('en-US')} ${difference === 1 ? 'vote' : 'votes'} differently ${where}. A person and a scanner can read a faint mark differently, for example.`];
}
