// Pure data-integrity predicates shared across mail reasons, subset-proportion CIs,
// unusual-number qualification, mismatch arithmetic, and voter-removal eligibility.
// Leaf module (no CoreStore or I/O imports) so any server or client module can import safely.

import { UNUSUAL } from '../inconsistent.js';
import { cleanNumeric } from './analytics.js';
import type { MailReason } from './mail-reasons.js';
import type { Office, RateKey } from './offices.js';
import { impossibleMail } from './state-rate-math.js';
import type { StateMeasureCompare } from './types.js';

/**
 * Measures whose numerator is a genuine subset of the denominator (0 <= k <= n from the same
 * cohort), where binomial Wilson confidence intervals and beta-binomial EB shrinkage apply.
 * Excludes voter-list removals (R / T where removed voters are no longer on the list T),
 * rejected provisionals per 1,000 votes cast (rejected provisionals are not counted votes),
 * and non-proportion ratios.
 */
export const GENUINE_SUBSET_MEASURES: ReadonlySet<string> = new Set([
  'mail_rejection_rate',
  'mail_return_rate',
  'provisional_share_rejected',
  'uocava_return_rate',
  'uocava_rejection_rate',
  'turnout_of_registered',
  'no_president_vote_rate',
]);

export const isGenuineSubsetMeasure = (key: string): boolean => GENUINE_SUBSET_MEASURES.has(key);

/**
 * Shared B8 eligibility predicate for mail-ballot rejection reason breakdowns.
 * Requires usable return/rejection counts (passing strict mail checks), non-null reason >= 0,
 * and `0 <= reason <= sum(known_reasons) <= rejected <= returned`.
 */
export function isEligibleMailReasonCounts(args: {
  returned: number | null;
  rejected: number | null;
  reasonSum: number;
  reasonValue?: number | null;
  counted?: number | null;
  sent?: number | null;
  voters?: number | null;
}): boolean {
  const { returned, rejected, reasonSum, reasonValue, counted = null, sent = null, voters = null } = args;
  if (rejected === null || !Number.isFinite(rejected) || rejected <= 0) return false;
  if (!Number.isFinite(reasonSum) || reasonSum < 0 || reasonSum > rejected) return false;
  if (reasonValue !== undefined) {
    if (reasonValue === null || !Number.isFinite(reasonValue) || reasonValue < 0 || reasonValue > reasonSum) return false;
  }
  if (returned !== null) {
    if (!Number.isFinite(returned) || returned < 0 || rejected > returned) return false;
    if (impossibleMail({ sent, returned, counted, rejected, voters })) return false;
    if (sent !== null && returned > sent) return false;
  }
  return true;
}

/**
 * Shared B8 county-level eligibility predicate used identically by the national mail-reasons
 * chart, the "Arrived too late" topic KPI, and county finding reason breakdowns.
 */
export function isEligibleMailReasonCounty(c: {
  rates: Partial<Record<RateKey, { value: number | null }>>;
  mailRet: number | null;
  mailRej: number | null;
  mailRejReasons: MailReason[] | null;
}): boolean {
  if (c.rates.mail_rejection_rate?.value == null) return false;
  if (c.mailRet === null || c.mailRej === null || c.mailRej <= 0 || c.mailRej > c.mailRet) return false;
  if (!c.mailRejReasons || c.mailRejReasons.length === 0) return false;
  let sum = 0;
  for (const r of c.mailRejReasons) {
    if (!Number.isFinite(r.count) || r.count < 0 || r.count > c.mailRej) return false;
    sum += r.count;
  }
  return isEligibleMailReasonCounts({ returned: c.mailRet, rejected: c.mailRej, reasonSum: sum });
}

/**
 * B8 mail-reason eligibility for CountyYearRecord rows across both full-reason views
 * (`mailRejReasons` populated) and mart2-only summaries (`mailRejLate` / `mailRejNoSig` / `mailRejMismatch`).
 */
export function isEligibleMailReasonRow(c: {
  rates: Partial<Record<RateKey, { value: number | null }>>;
  mailRet: number | null;
  mailRej: number | null;
  mailRejReasons: MailReason[] | null;
  mailRejLate?: number | null;
  mailRejNoSig?: number | null;
  mailRejMismatch?: number | null;
}): boolean {
  if (c.rates.mail_rejection_rate?.value == null) return false;
  if (c.mailRet === null || c.mailRej === null || c.mailRej < 0 || c.mailRej > c.mailRet) return false;
  if (c.mailRej === 0) {
    if (c.mailRejReasons && c.mailRejReasons.length > 0) {
      return c.mailRejReasons.every((r) => Number.isFinite(r.count) && r.count === 0);
    }
    const parts = [c.mailRejLate ?? null, c.mailRejNoSig ?? null, c.mailRejMismatch ?? null].filter(
      (v): v is number => v !== null,
    );
    return parts.length > 0 && parts.every((v) => v === 0);
  }
  if (c.mailRejReasons && c.mailRejReasons.length > 0) {
    return isEligibleMailReasonCounty(c);
  }
  const parts = [c.mailRejLate ?? null, c.mailRejNoSig ?? null, c.mailRejMismatch ?? null].filter(
    (v): v is number => v !== null,
  );
  if (parts.length === 0) return false;
  let sum = 0;
  for (const v of parts) {
    if (!Number.isFinite(v) || v < 0 || v > c.mailRej) return false;
    sum += v;
  }
  return isEligibleMailReasonCounts({ returned: c.mailRet, rejected: c.mailRej, reasonSum: sum });
}

/** True when a county's stored mail rejection reasons contradict its total rejected count (B8). */
export function mailReasonsContradict(c: {
  rates: Partial<Record<RateKey, { value: number | null }>>;
  mailRet: number | null;
  mailRej: number | null;
  mailRejReasons: MailReason[] | null;
  mailRejLate?: number | null;
  mailRejNoSig?: number | null;
  mailRejMismatch?: number | null;
}): boolean {
  const hasAny =
    (c.mailRejReasons !== null && c.mailRejReasons.length > 0) ||
    c.mailRejLate != null ||
    c.mailRejNoSig != null ||
    c.mailRejMismatch != null;
  if (!hasAny) return false;
  if (c.mailRej === 0) {
    const sumReasons = (c.mailRejReasons ?? []).reduce((s, r) => s + r.count, 0);
    return sumReasons > 0 || (c.mailRejLate ?? 0) > 0 || (c.mailRejNoSig ?? 0) > 0 || (c.mailRejMismatch ?? 0) > 0;
  }
  return !isEligibleMailReasonRow(c);
}

/**
 * Shared T5 county-level eligibility predicate aligning the voter-removal reasons bar chart
 * with the voter-rolls topic KPI population.
 */
export function isEligibleRemovalReasonCounty(c: {
  rates: Partial<Record<RateKey, { value: number | null }>>;
  removTot: number | null;
}): boolean {
  return c.rates.purge_rate?.value != null && c.removTot !== null && c.removTot > 0;
}

/** Single public qualification line placed directly beside any rate resting on an unusual count (Decision A2). */
export const UNUSUAL_RATE_QUALIFICATION =
  'Based on an unusual reported count. We show this rate so you can examine it. We did not use it to select a finding. See why.';

/** What a page's opening says instead of calling a place higher than most on rejected mail ballots alone. */
export const REPEATS_LEFT_OUT =
  'Here we leave out the rate of rejected mail ballots. It stands out only because of ballots from voters who already had another ballot accepted.';

/**
 * Applies the Decision A2 public rule to a single measure: keep the reported rate visible,
 * never badge it as an unqualified "Higher than most" / "Lower than most" outlier, and place
 * the plain-English qualification directly beside the rate.
 */
export function qualifyUnusualMeasure(m: StateMeasureCompare, isUnusual: boolean): StateMeasureCompare {
  if (!isUnusual || m.value === null) return m;
  const wasExtreme = m.status === 'higher' || m.status === 'lower';
  return {
    ...m,
    usesUnusual: true,
    ...(wasExtreme ? { status: 'no_comparison' as const, statusLabel: UNUSUAL } : {}),
    plainSentence: `${m.plainSentence} ${UNUSUAL_RATE_QUALIFICATION}`,
  };
}

/**
 * Formats concrete arithmetic for a "Doesn't add up" (`mismatch`) explanation on mail or
 * provisional measures so visitors immediately see the exact filed figures that conflict.
 */
export function mismatchArithmeticSentence(
  key: string,
  year: number,
  place: string,
  offices: readonly Office[],
): string | null {
  // Only cite exact filed figures when a single office backs the place (county/town);
  // never quote one small town's counts as if they were a multi-office state or county total.
  if (offices.length !== 1) return null;
  const fmt = (n: number) => n.toLocaleString('en-US');

  if (key === 'mail_rejection_rate' || key === 'mail_return_rate') {
    for (const o of offices) {
      const sent = o.held.has('mail_sent') ? null : (o.mailSent ?? null);
      const ret = o.held.has('mail_returned') ? null : (o.mailReturned ?? null);
      const counted = o.held.has('mail_counted') ? null : (o.mailCounted ?? null);
      const rej = o.held.has('mail_rejected') ? null : (o.mailRejected ?? null);
      const voters = o.held.has('mail_voters') ? null : (o.mailVoters ?? null);
      if (ret !== null && counted !== null && counted > ret) {
        return `The federal survey lists ${fmt(ret)} returned mail ballots and ${fmt(counted)} counted. We can't reconcile those figures, so we don't calculate either mail rate.`;
      }
      if (ret !== null && rej !== null && rej > ret) {
        return `The federal survey lists ${fmt(ret)} returned mail ballots and ${fmt(rej)} rejected. We can't reconcile those figures, so we don't calculate either mail rate.`;
      }
      if (ret !== null && counted !== null && rej !== null && counted + rej > ret && impossibleMail({ sent, returned: ret, counted, rejected: rej, voters })) {
        return `The federal survey lists ${fmt(ret)} returned mail ballots, ${fmt(counted)} counted, and ${fmt(rej)} rejected (${fmt(counted + rej)} together). We can't reconcile those figures, so we don't calculate either mail rate.`;
      }
      if (sent !== null && ret !== null && ret > sent) {
        return `The federal survey lists ${fmt(sent)} mail ballots sent out and ${fmt(ret)} returned. We can't reconcile those figures, so we don't calculate this mail rate.`;
      }
      if (sent === 0 && ret === 0 && (voters ?? 0) > 0) {
        return `The federal survey lists 0 mail ballots sent and 0 returned, alongside ${fmt(voters!)} people voting by mail. We can't reconcile those figures, so we don't calculate either mail rate.`;
      }
    }
  }

  if (key === 'provisional_rejection_per_1k' || key === 'provisional_share_rejected') {
    for (const o of offices) {
      const cast = o.held.has('provisional_cast') ? null : (o.provisionalCast ?? null);
      const rej = o.held.has('provisional') ? null : (o.provisionalRejected ?? null);
      const ballots = o.held.has('ballots') ? null : (o.ballots ?? null);
      if (cast !== null && rej !== null && rej > cast) {
        return `The federal survey lists ${fmt(cast)} provisional ballots cast and ${fmt(rej)} rejected. We can't reconcile those figures, so we don't show a provisional rate.`;
      }
      if (ballots !== null && rej !== null && rej > ballots) {
        return `The federal survey lists ${fmt(ballots)} total ballots cast and ${fmt(rej)} rejected provisional ballots. We can't reconcile those figures, so we don't show a provisional rate.`;
      }
    }
  }

  if (key === 'nonvoting_removal_rate') {
    for (const o of offices) {
      const tot = o.held.has('removed') ? null : (o.removed ?? null);
      const nv = o.held.has('removed_not_voting') ? null : (o.removedNotVoting ?? null);
      if (tot !== null && nv !== null && nv > tot) {
        return `The federal survey lists ${fmt(tot)} total voters taken off the list and ${fmt(nv)} removed after no reply and no vote. We can't reconcile those figures, so we don't show this rate.`;
      }
    }
  }

  // Fallback for other share mismatches when a single office has clean numerator > denominator.
  const first = offices.length === 1 ? offices[0] : null;
  if (first && year > 0 && place) {
    const reg = cleanNumeric(first.registered);
    const rem = cleanNumeric(first.removed);
    if (key === 'purge_rate' && reg !== null && rem !== null && rem > reg) {
      return `The federal survey lists ${fmt(reg)} registered voters and ${fmt(rem)} voters taken off the list. We can't reconcile those figures, so we don't show a rate.`;
    }
  }

  return null;
}

/** Measures whose denominator is registered voters (affected when an office reports active voters only). */
export const REGISTERED_DENOMINATOR_MEASURES: ReadonlySet<string> = new Set([
  'purge_rate',
  'nonvoting_removal_rate',
  'turnout_of_registered',
]);

/** Measures whose denominator is explicitly active registered voters. */
export const ACTIVE_DENOMINATOR_MEASURES: ReadonlySet<string> = new Set([
  'dropboxes_per_100k',
  'spending_per_voter',
]);
