// What a county is compared with, in the words of its page. Browser- and server-safe.

import { MIN_PEERS } from './server/analytics.js';

export interface ComparedWith {
  /** With "the" where it needs one, such as "the District of Columbia". */
  name: string;
  year: number;
  /** Null when we don't know how many voters the county had. */
  peerGroupLabel: string | null;
  peerGroupRange?: string | null;
  peerCount: number;
}

/** Whether there are enough similar counties to say what is typical. */
export const canCompare = (c: Pick<ComparedWith, 'peerGroupLabel' | 'peerCount'>): boolean =>
  Boolean(c.peerGroupLabel) && Number.isFinite(c.peerCount) && c.peerCount >= MIN_PEERS;

/** Which counties count as similar, in numbers, and whether there are enough of them. */
export function similarWords(c: ComparedWith): string {
  if (!c.peerGroupLabel) return `We don't know how many voters ${c.name} had in ${c.year}, so we can't say which counties are similar.`;
  const similar = `Similar here means ${c.peerGroupLabel}${c.peerGroupRange ? `: ${c.peerGroupRange}` : ''}.`;
  if (canCompare(c)) return `The shaded bar is where the middle half of similar counties fall. The line is the typical one. ${similar}`;
  const others =
    !Number.isFinite(c.peerCount) || c.peerCount <= 0
      ? 'No other one is like that, so we'
      : `Only ${c.peerCount} other${c.peerCount === 1 ? ' one is' : 's are'} like that, too few to compare with. We`;
  return `${similar} ${others} can't say what is typical.`;
}
