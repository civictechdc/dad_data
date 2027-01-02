/**
 * Background notes and rejection-reason summaries for mail findings.
 * Kept beside findings.ts so the mail-note seam stays small and independently testable.
 */
import { computeQuantiles, formatMeasureValue, MIN_PEERS } from './analytics.js';
import { SURVEY_ITEM_YEAR, type CountyYearRecord } from './core-store.js';
import { UNUSUAL } from '../inconsistent.js';
import type { MailReason } from './mail-reasons.js';
import { capitalize, joinWords, perHundred, perHundredShort } from './narrative.js';
import { isEligibleMailReasonCounty } from './site-integrity.js';
import type { ContextNote } from './types.js';

const num = (v: number | null) => (v ?? 0).toLocaleString('en-US');

/** Rejection reasons the county itself gave, largest first, each as a share of its rejected ballots. Withheld when counts contradict (B8). */
export function mailReasons(c: CountyYearRecord): Array<MailReason & { share: number }> {
  if (!isEligibleMailReasonCounty(c)) return [];
  return c.mailRejReasons!.filter((r) => r.count > 0).map((r) => ({ ...r, share: r.count / c.mailRej! }));
}

/** Names the largest reason. When that is a catch-all, says so and gives the largest one that explains something. */
export function topReasonSentence(reasons: Array<MailReason & { share: number }>): string {
  const top = reasons[0];
  if (!top) return '';
  if (top.unusual !== undefined) return `We leave out the most common reason here, because a number behind it is ${UNUSUAL.toLowerCase()}.`;
  if (top.specific) return `The most common reason the county gave: ${perHundred(top.share)} rejected ballots ${top.clause.replace(/ by the county$/, '')}.`;
  const named = reasons.find((r) => r.specific);
  if (!named) return `${capitalize(perHundred(top.share))} rejected ballots ${top.clause}.`;
  return (
    `${capitalize(perHundred(top.share))} rejected ballots ${top.clause}.` +
    (named.unusual !== undefined
      ? ` We leave out the most common single reason here, because a number behind it is ${UNUSUAL.toLowerCase()}.`
      : ` The most common single reason: ${perHundred(named.share)} ${named.clause}.`)
  );
}

/** How many reasons a finding lists in a sentence, without those below 1 in 100. The numbers below it list them all. */
const REASONS_LISTED = 4;

/** Background on a finding: the reasons the county itself gave, largest first. `of` is the question with all rejected ballots. */
export function reasonsNote(reasons: Array<MailReason & { share: number }>, rejected: number, of: string): ContextNote[] {
  if (reasons.length === 0) return [];
  const listed = reasons.slice(0, REASONS_LISTED).filter((r, i) => i === 0 || r.share >= 0.01);
  const doubted = listed.filter((r) => r.unusual !== undefined)
    .map((r) => ` That ${num(r.count)} ${r.clause} is ${UNUSUAL.toLowerCase()}${r.unusual && `: the county had ${r.unusual}`}.`);
  return [{
    id: 'reasons',
    source: 'Reasons the county reported',
    plainSummary: `Of the rejected ballots, ${joinWords(listed.map((r) => `${perHundredShort(r.share)} ${r.clause}`))}.${doubted.join('')}`,
    technicalDetail: `${reasons.map((r) => `${r.item ? `${r.item} ` : ''}${r.key.replace('own:', '')} ${num(r.count)}`).join(', ')}, of ${num(rejected)} rejected (${of}). EAVS ${SURVEY_ITEM_YEAR} question numbers.`,
  }];
}

/** The largest specific reason, left out when it is marked as unusual. */
function topSpecificReason(c: CountyYearRecord): (MailReason & { share: number }) | undefined {
  const named = mailReasons(c).find((r) => r.specific);
  return named?.unusual === undefined ? named : undefined;
}

/** What a voter can do about the county's largest reason. */
export function mailTip(c: CountyYearRecord): string {
  const top = topSpecificReason(c);
  if (top?.key === 'late') return 'send it back early, or return it in person';
  if (top?.key === 'no-document' || /\b(id|identification)\b/i.test(top?.key ?? '')) {
    return 'fill in every ID number and enclose every document the envelope asks for';
  }
  if (!top || top.key === 'unsigned' || top.key === 'mismatch' || /signature/.test(top.key)) {
    return 'sign the envelope the way you signed your registration';
  }
  if (/witness/i.test(top.clause)) return 'sign the envelope yourself, get a witness to sign it too';
  return 'follow every step on the envelope, and sign it the way you signed your registration';
}

/** A reason behind at least this share of rejected ballots is worth its own advice. */
const LARGE_REASON = 0.25;

/** Says to send the ballot early where many came too late, unless the first tip already does. */
export function lateTip(c: CountyYearRecord): string {
  const late = mailReasons(c).find((r) => r.key === 'late');
  if (!late || late.unusual !== undefined || late.share < LARGE_REASON || topSpecificReason(c)?.key === 'late') return '';
  return ` Send it early: in ${c.year}, ${Math.round(late.share * 100)} in every 100 ballots rejected here arrived too late.`;
}

/**
 * How often ballot problems got fixed is background, never a comparison that counts: it is another number, and where many ballots
 * are rejected it is no lower than elsewhere.
 */
export function ballotsFixedNote(fixed: number, peersNow: CountyYearRecord[]): ContextNote {
  const peers = computeQuantiles(peersNow.map((o) => o.mailCureSuccess));
  const enough = peers !== null && peers.count >= MIN_PEERS ? peers : null;
  const fixedShare = fixed === 0 ? 'no' : perHundredShort(fixed);
  return {
    id: 'ballots-fixed',
    source: 'Federal election survey, ballot-fixing questions',
    plainSummary: enough === null
      ? `In the federal survey, ${fixedShare} voters with a ballot problem got it fixed, but too few similar counties reported that to compare.`
      : `${fixed < enough.p25 ? 'Voters with a ballot problem got it fixed less often than in at least three in four similar counties' : 'The share of voters with a ballot problem who got it fixed was not unusually low'}: ${perHundredShort(fixed)}, compared with ${perHundredShort(enough.median)} in the typical one.`,
    technicalDetail: `eavs_mail_cure_success_rate=${formatMeasureValue(fixed, 'percent')} vs similar-county median ${formatMeasureValue(peers?.median ?? null, 'percent')}, 25th percentile ${formatMeasureValue(peers?.p25 ?? null, 'percent')} (n=${peers?.count ?? 0}).`,
  };
}

/**
 * How often mail is on time is background, never a comparison that counts. In 2024 the Postal Service scored whole districts, so
 * in some states every county is among the slowest, and within a state slow mail doesn't go with more rejected ballots.
 */
export function mailDeliveryNote(
  c: CountyYearRecord,
  onTime: number,
  postal: { p25: number; count: number } | null,
): ContextNote {
  const enough = postal !== null && postal.count >= MIN_PEERS ? postal : null;
  const late = isEligibleMailReasonCounty(c) ? c.mailRejReasons!.find((r) => r.key === 'late') : undefined;
  const cameLate = !late || late.unusual !== undefined ? ''
    : ` The county said that ${late.count === 0 ? 'none' : num(late.count)} of its ${num(c.mailRej)} rejected ballots came too late.`;
  return {
    id: 'mail-delivery',
    source: 'U.S. Postal Service delivery times',
    plainSummary:
      `The Postal Service scored ${c.year <= 2024 ? 'whole districts' : 'postal areas'} in ${c.year}, not single counties. Around here, ${perHundredShort(onTime)} pieces of mail were on time` +
      `${enough !== null && onTime < enough.p25 ? ', a lower share than in three out of four counties' : ''}.${cameLate}`,
    technicalDetail: `usps_spm_on_time_pct=${(onTime * 100).toFixed(2)}%; ${enough !== null ? `county 25th percentile ${(enough.p25 * 100).toFixed(2)}%` : 'county 25th percentile withheld'} (n=${postal?.count ?? 0}).`,
  };
}
