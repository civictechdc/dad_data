/**
 * Turns computed facts into plain sentences. Every number, place, year and direction in a
 * sentence is an argument, so the words can only say what the data says.
 */
import type { CheckItem, CheckVerdict } from './types.js';

/** From here on a share would round to 100 in every 100, as if nothing were missing. */
const NEARLY_ALL = 0.995;

/** "about 4 in every 100". Small rates switch to every 1,000 or 10,000 so they never read as zero, and only a full share reads as all. */
export function perHundred(rate: number): string {
  if (rate >= 1) return 'all';
  if (rate >= NEARLY_ALL) return 'more than 99 in every 100';
  const per100 = rate * 100;
  if (per100 >= 9.95) return `about ${Math.round(per100)} in every 100`;
  if (per100 >= 0.95) return `about ${Number(per100.toFixed(1))} in every 100`;
  if (per100 >= 0.095) return `about ${Math.round(rate * 1000)} in every 1,000`;
  if (rate >= 0.00005) return `about ${Math.round(rate * 10_000)} in every 10,000`;
  if (rate > 0) return 'fewer than 1 in every 10,000';
  return 'none';
}

/** Same as perHundred, without "about" and shortened for the second half of a comparison. */
export function perHundredShort(rate: number): string {
  return perHundred(rate).replace(/^about /, '').replace('in every', 'in');
}

export function capitalize(s: string): string {
  return s ? s[0]!.toUpperCase() + s.slice(1) : s;
}

/** How much was answered: "93 in every 100", "more than 99 in every 100" or "all". */
export const answeredShare = (share: number): string => (share >= NEARLY_ALL ? perHundred(share) : `${Math.round(share * 100)} in every 100`);

/** "about 1 in every 100 mail ballots", "no mail ballots" for a rate of zero, or "all mail ballots" for a full one. */
export function shareOf(rate: number, plural: string, nextTo: number | null = null): string {
  if (rate === 0) return `no ${plural}`;
  return `${rate < NEARLY_ALL && needSameBase(rate, nextTo) ? `about ${(rate * 100).toFixed(1)} in every 100` : perHundred(rate)} ${plural}`;
}

/** "7 in 1,000" next to "1.2 in 100" reads as the larger number, so a pair like that is said per 100. */
export function needSameBase(a: number, b: number | null): boolean {
  const base = (rate: number) => (rate >= 1 ? '100' : perHundredShort(rate).split(' in ')[1]);
  return b !== null && Math.min(a, b) >= 0.0005 && base(a) !== base(b);
}

/** perHundredShort, on the same base as the number it stands next to. */
export function perHundredNextTo(rate: number, nextTo: number): string {
  return rate < NEARLY_ALL && needSameBase(rate, nextTo) ? `${(rate * 100).toFixed(1)} in 100` : perHundredShort(rate);
}

/** Compares a number with a typical one, e.g. "about 2.5 times". Null when it is too close to say so. */
export function timesAs(value: number, typical: number | null): string | null {
  const ratio = typical === null || typical <= 0 ? 0 : value / typical;
  if (ratio >= 10) return `about ${Math.round(ratio)} times`;
  // To the nearest tenth, so that a headline about a named office never makes its number larger than it is.
  const tenths = Math.round(ratio * 10) / 10;
  if (tenths === 2) return 'about twice';
  if (ratio >= 1.25) return `about ${tenths} times`;
  return null;
}

/** "about 2.5 times as often as", or "more often than". Needs value > typical. */
export function timesAsOften(value: number, typical: number | null): string {
  const times = timesAs(value, typical);
  return times ? `${times} as often as` : 'more often than';
}

export type Direction = 'rose' | 'fell' | 'steady';

/** A change smaller than `tolerance` (a share of the earlier value) is called steady. */
export function changeDirection(before: number, after: number, tolerance: number): Direction {
  const band = Math.abs(before) * tolerance;
  if (after - before > band) return 'rose';
  if (before - after > band) return 'fell';
  return 'steady';
}

export function joinWords(items: readonly string[]): string {
  if (items.length <= 1) return items[0] ?? '';
  if (items.length === 2) return `${items[0]} and ${items[1]}`;
  return `${items.slice(0, -1).join(', ')} and ${items[items.length - 1]}`;
}

/** "Texas, Ohio and 7 others" when the list is long. */
export function joinWithLimit(items: string[], limit: number): string {
  if (items.length <= limit) return joinWords(items);
  const rest = items.length - limit;
  return `${items.slice(0, limit).join(', ')} and ${rest} ${rest === 1 ? 'other' : 'others'}`;
}

export function countOf(n: number, singular: string, plural = `${singular}s`): string {
  return `${n.toLocaleString('en-US')} ${n === 1 ? singular : plural}`;
}

/** "22 states and D.C.", from state abbreviations. */
export function countStates(abbrs: string[]): string {
  const states = abbrs.filter((a) => a !== 'DC').length;
  const dc = states < abbrs.length;
  return states === 0 && dc ? 'D.C.' : `${countOf(states, 'state')}${dc ? ' and D.C.' : ''}`;
}

export function yearSpan(years: number[]): string {
  if (years.length === 0) return 'No years reported';
  const lo = Math.min(...years);
  const hi = Math.max(...years);
  return lo === hi ? String(lo) : `${lo}–${hi}`;
}

/** Says a share as a common fraction where one fits: 0.2 is "a fifth". */
export function fractionWords(share: number): string {
  const known: Array<[number, string]> = [
    [0.5, 'half'],
    [1 / 3, 'a third'],
    [0.25, 'a quarter'],
    [0.2, 'a fifth'],
    [0.1, 'a tenth'],
  ];
  const hit = known.find(([v]) => Math.abs(v - share) < 0.005);
  return hit ? hit[1] : `${Math.round(share * 100)} in every 100`;
}

/** Builds a check. A check without data is shown, and counted as one that does not agree. */
export function makeCheck(
  id: string,
  source: string,
  agrees: boolean | null,
  plainSummary: string,
  technicalDetail: string,
): CheckItem {
  const verdict: CheckVerdict = agrees === null ? 'no_data' : agrees ? 'agrees' : 'differs';
  return { id, source, verdict, agrees: agrees === true, plainSummary, technicalDetail };
}
