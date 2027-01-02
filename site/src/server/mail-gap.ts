// Mail ballot counts that don't quite add up: an office counted and rejected slightly more ballots than it said came
// back. Under 1% too many, its rates are shown, next to the ballots that they are off by.

import { heldIn, whyUnusable, type Metric, type Office, type RateKey } from './offices.js';
import { mailOverlap, type Area } from './state-rate-math.js';
import type { ContextNote } from './types.js';

const MAIL_RATES: readonly RateKey[] = ['mail_rejection_rate', 'mail_return_rate'];
const MAIL_COUNTS = ['mail_returned', 'mail_counted', 'mail_rejected'] as const;

/**
 * How many more ballots an office counted and rejected than came back. 0 where one of the three numbers is marked as
 * wrong, also where it only sits on a neighbor's row: then the three aren't about the same office.
 */
const overlapOf = (o: Office): number =>
  MAIL_COUNTS.some((count) => o.held.has(count))
    ? 0
    : mailOverlap({ returned: o.mailReturned ?? null, counted: o.mailCounted ?? null, rejected: o.mailRejected ?? null });

/**
 * The data release of January 1, 2027 left these rates out, even where the counts were off by a single ballot. Until
 * the next release, this takes such gaps out of a table's rates, so that they don't rule out the rate on the page. The
 * tables have another ground to leave out the share rejected: a county that gave more reasons than rejected ballots.
 */
export function giveBackMailRates(
  rates: Partial<Record<RateKey, number | null>> | undefined,
  offices: readonly Office[],
  hasTooManyReasons = false,
): void {
  for (const key of MAIL_RATES) {
    if (rates?.[key] !== null || (key === 'mail_rejection_rate' && hasTooManyReasons)) continue;
    if (offices.some((o) => overlapOf(o) > 0 && !o.rejected.has(key))) delete rates[key];
  }
}

/** The offices behind an area's mail rate, and by how many ballots the counts of some of them are off. */
function gapsBehind(key: RateKey, offices: readonly Office[], area: Area) {
  const used = offices.filter((o) => whyUnusable(o, key, heldIn(o, area), o.rejected, o) === null);
  const off = used.filter((o) => overlapOf(o) > 0);
  return { used, off, ballots: off.reduce((sum, o) => sum + overlapOf(o), 0) };
}

export const isMailRate = (key: string): key is RateKey => (MAIL_RATES as readonly string[]).includes(key);

/** By how many ballots the counts behind a mail rate are off. Null where a place has no such rate. */
export const mailGap = (key: string, metric: Metric, offices: () => readonly Office[], area: Area): number | null =>
  isMailRate(key) && metric.value !== null ? gapsBehind(key, offices(), area).ballots : null;

/** Says by how many ballots the counts behind a mail rate are off, and what that can change. Empty where they add up. */
export function mailGapNote(key: string, metric: Metric, offices: readonly Office[], area: Area): string {
  if (!isMailRate(key) || metric.value === null || !metric.denominator) return '';
  const { used, off, ballots } = gapsBehind(key, offices, area);
  if (!ballots) return '';
  const say = (n: number) => n.toLocaleString('en-US');
  const [{ mailReturned, mailCounted, mailRejected }] = off as [Office];
  const what =
    used.length === 1
      ? `The counts behind this number don't quite add up: ${say(mailCounted!)} counted and ${say(mailRejected!)} rejected ${mailRejected === 1 ? 'ballot' : 'ballots'} make ${say(mailCounted! + mailRejected!)}, but only ${say(mailReturned!)} came back.`
      : `In ${say(off.length)} of the ${say(used.length)} election offices behind this number, the counted and rejected ballots add up to more than came back, by ${say(ballots)} ${ballots === 1 ? 'ballot' : 'ballots'}${off.length === 1 ? '' : ' in all'}.`;
  // If rejected ballots are too many or returned ones too few, the share rejected is too high. If returned ones are too few, the share sent back is too low.
  const points = (ballots / metric.denominator) * 100;
  return points < 0.01
    ? `${what} That can change the share by less than 0.01 percentage points.`
    : `${what} So the true share could be up to ${(Math.ceil(points * 100) / 100).toFixed(2)} percentage points ${key === 'mail_rejection_rate' ? 'lower' : 'higher'}.`;
}

/** The same for the page of a finding about a county. */
export function mailGapContext(key: string, metric: Metric, offices: () => readonly Office[]): ContextNote[] {
  const plainSummary = isMailRate(key) ? mailGapNote(key, metric, offices(), 'county') : '';
  if (!plainSummary) return [];
  return [{ id: 'mail-counts', source: 'Federal survey', plainSummary, technicalDetail: `mail_count + mail_rej_tot is ${mailGap(key, metric, offices, 'county')!.toLocaleString('en-US')} more than mail_ret.` }];
}
