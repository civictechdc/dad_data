// Mail ballot counts that don't quite add up: an office counted and rejected slightly more ballots than it said came
// back. Under 1% too many, its rates are shown, next to the ballots that they are off by.

import { cleanNumeric, normalizeFips } from './analytics.js';
import { heldIn, whyUnusable, type Metric, type Office, type RateKey } from './offices.js';
import { mailOverlap, type Area } from './state-rate-math.js';
import type { ContextNote } from './types.js';

const MAIL_RATES: readonly RateKey[] = ['mail_rejection_rate', 'mail_return_rate'];
const MAIL_COUNTS = ['mail_returned', 'mail_counted', 'mail_rejected'] as const;

export interface MailGapSummary {
  readonly ballots: number;
  readonly offCount: number;
  readonly usedCount: number;
}

/**
 * How many more ballots an office counted and rejected than came back. 0 where one of the three numbers is marked as
 * wrong, also where it only sits on a neighbor's row: then the three aren't about the same office.
 */
const overlapOf = (o: Office): number =>
  MAIL_COUNTS.some((count) => o.held.has(count))
    ? 0
    : mailOverlap({ returned: o.mailReturned ?? null, counted: o.mailCounted ?? null, rejected: o.mailRejected ?? null });

/** Whether an office has a positive counted+rejected overage above returned ballots. */
export const hasMailOverlap = (o: Office): boolean => overlapOf(o) > 0;

/**
 * County-years (`${year}:${fips}`) where `mart_2_mail_rejection_lost_votes` withholds `mail_rejection_rate` for a
 * reason independent of a <1% counted+rejected overlap: rejected cure counts exceeding total rejections
 * (`cure_rej_bad`) or rejection reasons exceeding total rejections (`rej_reasons_bad`).
 */
export function mailRejectionBlockedKeys(mart2: readonly Record<string, unknown>[]): Set<string> {
  const blocked = new Set<string>();
  for (const r of mart2) {
    const yr = cleanNumeric(r.Year);
    const fips = normalizeFips(r.county_fips_2022);
    const rej = cleanNumeric(r.eavs_mail_rej_tot);
    if (!yr || !fips || rej === null) continue;
    const cureRej = cleanNumeric(r.eavs_mail_cure_rej);
    const late = cleanNumeric(r.eavs_mail_rej_late);
    const noSig = cleanNumeric(r.eavs_mail_rej_novotersign);
    const mismatch = cleanNumeric(r.eavs_mail_rej_nomatchsign);
    if (
      (cureRej !== null && cureRej > rej) ||
      (late !== null && late > rej) ||
      (noSig !== null && noSig > rej) ||
      (mismatch !== null && mismatch > rej) ||
      (late ?? 0) + (noSig ?? 0) + (mismatch ?? 0) > rej
    ) {
      blocked.add(`${yr}:${fips}`);
    }
  }
  return blocked;
}

/**
 * The data release of January 1, 2027 left these rates out, even where the counts were off by a single ballot. Until
 * the next release, this takes such gaps out of a table's rates, so that they don't rule out the rate on the page. The
 * tables have other grounds to leave out the share rejected: more reasons or rejected cures than rejected ballots.
 */
export function giveBackMailRates(
  rates: Partial<Record<RateKey, number | null>> | undefined,
  offices: readonly Office[],
  rejectionBlockedByTable = false,
): void {
  for (const key of MAIL_RATES) {
    if (rates?.[key] !== null || (key === 'mail_rejection_rate' && rejectionBlockedByTable)) continue;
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

/** Summary of offices with a <1% counted+rejected overage behind a mail rate. Null where a place has no such rate. */
export function mailGapSummary(
  key: string,
  metric: Metric,
  offices: () => readonly Office[],
  area: Area,
): MailGapSummary | null {
  if (!isMailRate(key) || metric.value === null) return null;
  const { used, off, ballots } = gapsBehind(key, offices(), area);
  return { ballots, offCount: off.length, usedCount: used.length };
}

/** By how many ballots the counts behind a mail rate are off. Null where a place has no such rate. */
export const mailGap = (key: string, metric: Metric, offices: () => readonly Office[], area: Area): number | null =>
  mailGapSummary(key, metric, offices, area)?.ballots ?? null;

/** Compact Explore-table & CSV disclosure of a mail-count overage, distinguishing 1-office vs multi-office areas. */
export function exploreMailGapNote(gap: MailGapSummary | null): string | null {
  if (!gap || gap.ballots === 0) return null;
  const say = (n: number) => n.toLocaleString('en-US');
  if (gap.usedCount === 1) {
    return `Its counted and rejected ballots add up to ${say(gap.ballots)} more than came back.`;
  }
  const officeWord = gap.usedCount === 1 ? 'office' : 'offices';
  return `In ${say(gap.offCount)} of ${say(gap.usedCount)} ${officeWord}, counted and rejected ballots add up to ${say(gap.ballots)} more than came back.`;
}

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
  if (key === 'mail_return_rate') {
    const perOfficeUp = off.reduce(
      (sum, o) => sum + Math.min(overlapOf(o), Math.max(0, (o.mailSent ?? 0) - (o.mailReturned ?? 0))),
      0,
    );
    const maxUp = Math.min(perOfficeUp, Math.max(0, metric.denominator - (metric.numerator ?? 0)));
    if (maxUp === 0) {
      const scope =
        used.length === 1 || metric.numerator === metric.denominator
          ? 'Every ballot sent was already reported returned'
          : 'In those offices, every ballot sent was already reported returned';
      return `${what} ${scope}, so the mismatch is in the counted or rejected ballots and cannot raise the return share.`;
    }
    const points = (maxUp / metric.denominator) * 100;
    return points < 0.01
      ? `${what} That can change the share by less than 0.01 percentage points.`
      : `${what} So the true share could be up to ${(Math.ceil((points - 1e-12) * 100) / 100).toFixed(2)} percentage points higher.`;
  }
  const maxDown = Math.min(ballots, metric.numerator ?? ballots);
  const points = (maxDown / metric.denominator) * 100;
  return points < 0.01
    ? `${what} That can change the share by less than 0.01 percentage points.`
    : `${what} So the true share could be up to ${(Math.ceil((points - 1e-12) * 100) / 100).toFixed(2)} percentage points lower.`;
}

/** The same for the page of a finding about a county. */
export function mailGapContext(key: string, metric: Metric, offices: () => readonly Office[]): ContextNote[] {
  if (!isMailRate(key)) return [];
  const list = offices();
  const plainSummary = mailGapNote(key, metric, list, 'county');
  if (!plainSummary) return [];
  const gap = mailGapSummary(key, metric, () => list, 'county')!;
  const say = (n: number) => n.toLocaleString('en-US');
  const technicalDetail =
    gap.usedCount === 1
      ? `mail_count + mail_rej_tot is ${say(gap.ballots)} more than mail_ret.`
      : `In ${say(gap.offCount)} of ${say(gap.usedCount)} offices, mail_count + mail_rej_tot exceeds mail_ret by ${say(gap.ballots)} ballots.`;
  return [{ id: 'mail-counts', source: 'Federal survey', plainSummary, technicalDetail }];
}
