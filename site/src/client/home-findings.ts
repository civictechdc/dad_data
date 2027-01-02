/**
 * Picks the three findings on the front page. Pure, no React.
 * The rule, which the page states: a county that stands out in a record from outside the federal survey, a county
 * on another topic, and a pattern across states. Each is the first of its kind in the ranked list.
 */
import type { FindingCardSummary } from '../server/types';

const COUNTIES = 2;

export function homeFindings(ranked: FindingCardSummary[]): { cards: FindingCardSummary[]; keepsRule: boolean } {
  const places = ranked.filter((f) => f.kind === 'place');
  const outside = places.find((f) => f.outsideAgree > 0);
  const counties = outside ? [outside, ...places.filter((f) => f.topicSlug !== outside.topicSlug)].slice(0, COUNTIES) : [];
  const pattern = ranked.find((f) => f.kind === 'pattern');
  const picked = pattern ? [...counties, pattern] : counties;
  const rest = ranked.filter((f) => !picked.includes(f));
  return {
    cards: [...picked, ...rest].slice(0, COUNTIES + 1),
    keepsRule: counties.length === COUNTIES && pattern !== undefined,
  };
}
