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

export function censusFacts(shares: CensusShare[]): CountyDetailResponse['localContext'] {
  return shares.map(({ label, share, margin }) => {
    if (margin === null) return { label, value: percent(share, 1), detail: 'Census estimate' };
    const digits = margin < ROUGH ? 1 : 0;
    const [low, high] = [Math.max(0, share - margin), Math.min(1, share + margin)].map((end) => percent(end, end % 1 === 0 ? 0 : digits));
    return {
      label,
      value: percent(share, digits),
      detail:
        margin < ROUGH
          ? `Census estimate. Likely between ${low} and ${high}.`
          : `Census estimate. Few people were asked here, so it could be anywhere between ${low} and ${high}.`,
    };
  });
}
