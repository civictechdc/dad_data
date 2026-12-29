// Drop boxes, compared the same way everywhere. The survey's total (C3a) counts a box used on any day. All of Virginia,
// most of Rhode Island and some counties elsewhere have one for each Election Day polling place in it. Nearly all others don't,
// so by the total those places seemed to have far more boxes. The boxes used before Election Day (C5a) can be compared.

import { partOf, type Office, type OfficeCounts } from './offices.js';
import type { Area } from './state-rate-math.js';

/** The boxes that the rate counts. Where an office left the days before Election Day blank, as all in Oregon do, that is its total. */
export const dropBoxesCompared = (c: OfficeCounts): number | null => c.dropBoxesEarly ?? c.dropBoxes ?? null;

const more = (n: number) => (n === 1 ? 'one more box' : `${n.toLocaleString('en-US')} more boxes`);

/** How the boxes in the rate differ from the offices' totals. Empty where the two are the same. */
export function dropBoxNote(offices: readonly Office[], area: Area): string {
  let [onlyThatDay, aboveTotal, onlyTotal] = [0, 0, 0];
  for (const o of offices) {
    if (o.dropBoxes == null || partOf(o, 'dropboxes_per_100k', area).missing !== null) continue;
    const difference = o.dropBoxes - (o.dropBoxesEarly ?? 0);
    if (o.dropBoxesEarly == null) onlyTotal += difference;
    else if (difference > 0) onlyThatDay += difference;
    else aboveTotal -= difference;
  }
  return [
    onlyThatDay ? `This leaves out ${more(onlyThatDay)} that ${onlyThatDay === 1 ? 'was' : 'were'} there on Election Day only.` : '',
    aboveTotal ? `The survey has ${more(aboveTotal)} for these days than in all, so one of the two numbers is off.` : '',
    onlyTotal ? 'Where an office gave no number for the days before Election Day, this counts all of its boxes.' : '',
  ]
    .filter(Boolean)
    .join(' ');
}
