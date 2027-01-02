/** Background on a county from the American Community Survey, each share with how far off it can be. */
import { cleanNumeric } from './analytics.js';
import { percent } from '../percent.js';
import type { CountyDetailResponse } from './types.js';

export interface CensusShare {
  label: string;
  share: number;
  /** The Census Bureau's margin of error, as a share. Null in releases without the column. */
  margin: number | null;
}

const SHARES = [
  ['Adults with a disability', 'acs_b18101_adult_disability_rate'],
  ['Adults who speak limited English', 'acs_adult_18plus_lep_share'],
  ['Homes without internet', 'acs_no_internet_share'],
] as const;

export const CENSUS_MARGIN_COLUMNS = SHARES.map(([, column]) => `${column}_moe`);

export function censusShares(row: Record<string, unknown>): CensusShare[] {
  return SHARES.flatMap(([label, column]) => {
    const share = cleanNumeric(row[column], { maxRate: 1 });
    return share === null ? [] : [{ label, share, margin: cleanNumeric(row[`${column}_moe`]) }];
  });
}

/** In a small county the survey asks so few people that the share alone would mislead. */
const ROUGH = 0.1;

function formatBound(bound: number, digits: number): string {
  const pct = bound * 100;
  const halfStep = 0.5 * Math.pow(10, -digits);
  if (pct < halfStep) return '0%';
  if ((1 - bound) * 100 < halfStep) return '100%';
  const formatted = pct.toFixed(digits);
  if (Number(formatted) === 0) return '0%';
  if (Number(formatted) === 100) return '100%';
  return `${formatted}%`;
}

export function censusFacts(shares: CensusShare[]): CountyDetailResponse['localContext'] {
  return shares.map(({ label, share, margin }) => {
    if (margin === null) return { label, value: percent(share, 1), detail: 'Census estimate' };
    if (margin === 0) {
      return { label, value: percent(share, 1), detail: 'Census estimate (90% margin is 0%).' };
    }
    const digits = margin < ROUGH ? 1 : 0;
    const low = formatBound(Math.max(0, share - margin), digits);
    const high = formatBound(Math.min(1, share + margin), digits);
    if (low === high) {
      return { label, value: percent(share, digits), detail: 'Census estimate (90% margin under 0.1%).' };
    }
    return {
      label,
      value: percent(share, digits),
      detail:
        margin < ROUGH
          ? `Census estimate (90% margin). Likely between ${low} and ${high}.`
          : `Census estimate (90% margin). Few people were asked here, so it could be anywhere between ${low} and ${high}.`,
    };
  });
}
