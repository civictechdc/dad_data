/**
 * Zero-dependency browser- and server-safe helpers for measures that compare a county only with
 * other counties in the same state (never across state lines).
 */

/** Measures that compare a county with the other counties in its state, and not with similar ones anywhere. */
export const isWithinState = (measureKey: string): boolean => measureKey === 'spending_per_voter';

export const WITHIN_STATE_PEERS = 'other counties in its state';
export const WITHIN_STATE_STATE_PEERS = 'other counties in the state';

/** Plain-English comparison group label for CSV exports and tooltips. */
export function comparisonGroupFor(measureKey: string, level: 'county' | 'state' | 'town'): string {
  if (level === 'state') {
    if (isWithinState(measureKey)) return 'not compared across states';
    return measureKey === 'mail_return_rate' ? 'states with same mail-ballot rule' : 'other states';
  }
  if (level === 'town') return 'other offices in state';
  if (isWithinState(measureKey)) return 'other counties in state';
  if (measureKey === 'wait_minutes') return 'not compared across counties';
  if (measureKey === 'mail_return_rate') return 'similar counties (same mail-ballot rule)';
  return 'similar counties';
}
