/**
 * Picks the three findings on the front page. Pure, no React.
 * The rule, which the page states: two counties with a check from outside the federal survey, about
 * different topics, and one pattern across states. Each is the first of its kind in the ranked list.
 */
import type { FindingCardSummary } from '../server/types';

const COUNTIES = 2;

export function homeFindings(ranked: FindingCardSummary[]): { cards: FindingCardSummary[]; keepsRule: boolean } {
  const topics = new Set<string>();
  const counties = ranked
    .filter((f) => f.kind === 'place' && f.outsideAgree > 0 && !topics.has(f.topicSlug) && topics.add(f.topicSlug))
    .slice(0, COUNTIES);
  const pattern = ranked.find((f) => f.kind === 'pattern');
  const picked = pattern ? [...counties, pattern] : counties;
  const rest = ranked.filter((f) => !picked.includes(f));
  return {
    cards: [...picked, ...rest].slice(0, COUNTIES + 1),
    keepsRule: counties.length === COUNTIES && pattern !== undefined,
  };
}
