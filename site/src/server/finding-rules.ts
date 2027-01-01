/**
 * What counts as a check, which findings are listed, and in what order. The cut-offs are in finding-parts.ts.
 * No network and no pages here. Used by findings.ts (counties) and pattern-findings.ts (states).
 */
import { withArticle } from '../place-name.js';
import { measureOfCounties } from './place-words.js';
import type { CoreStore } from './core-store.js';
import { FINDING_RULES } from './finding-parts.js';
import { buildStateReportingSummary } from './reporting.js';
import type { FindingDetail } from './types.js';

export * from './finding-parts.js';

export const stateNameOf = (store: CoreStore, abbr: string) => store.statesByAbbr.get(abbr)?.name ?? abbr;

/**
 * A finding is listed only if more than half of its checks agree, and a pattern also needs two. The rest keep
 * a page, because "the records disagree" is an answer too, but they are never counted or shown as something
 * that stands out.
 */
export function isListed(f: Pick<FindingDetail, 'kind' | 'checksAgree' | 'checksTotal'>): boolean {
  return f.checksAgree * 2 > f.checksTotal && (f.kind === 'place' || f.checksAgree >= FINDING_RULES.minPatternChecks);
}

type Strength = Pick<FindingDetail, 'checksAgree' | 'checksTotal' | 'outsideAgree' | 'zScore'>;

/**
 * Most agreeing checks first, then the larger share. On a tie, one that a second source supports comes first, then the
 * one furthest from similar counties. The same order picks the counties of each question and ranks the whole list.
 */
export function byStrength(a: Strength, b: Strength): number {
  const share = (f: Strength) => (f.checksTotal > 0 ? f.checksAgree / f.checksTotal : 0);
  return (
    b.checksAgree - a.checksAgree ||
    share(b) - share(a) ||
    Number(b.outsideAgree > 0) - Number(a.outsideAgree > 0) ||
    Math.abs(b.zScore ?? 0) - Math.abs(a.zScore ?? 0)
  );
}

/** Patterns that still tie go by how many states they name. */
export const byChecks = (a: FindingDetail, b: FindingDetail): number => byStrength(a, b) || b.statesNamed.length - a.statesNamed.length;

/** What a state's page says above its findings. Null when a county finding is there to speak for itself. */
export function findingsNote(store: CoreStore, stateAbbr: string, year: number): string | null {
  if (store.findings.some((f) => f.kind === 'place' && f.stateAbbr === stateAbbr)) return null;
  const counties = (store.countiesByYear.get(year) ?? []).filter((c) => c.stateAbbr === stateAbbr);
  const lowest = year === store.latestYear ? buildStateReportingSummary(store, year).lowestState : null;
  return [
    lowest?.stateAbbr === stateAbbr ? `No state answered a smaller share of the federal survey in ${year}.` : '',
    // Where a state files one report, or is one county, no county could have been listed.
    counties.length > 1 && measureOfCounties(store, counties)
      ? 'No single county here is on our findings list.'
      : `No finding on our list is about ${withArticle(store.statesByAbbr.get(stateAbbr)?.name ?? stateAbbr)} alone.`,
  ]
    .filter(Boolean)
    .join(' ');
}
