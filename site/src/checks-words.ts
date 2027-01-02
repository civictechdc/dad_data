/**
 * What a finding's comparisons came to, in words. A county stands out in one; a pattern across states holds up in one.
 * A comparison without data must not read as one that disagrees.
 */
export interface CheckCounts {
  kind: 'place' | 'pattern';
  checksAgree: number;
  checksTotal: number;
  checksNoData: number;
}

const inComparisons = (f: CheckCounts): string => {
  const withData = f.checksTotal - f.checksNoData;
  return `${f.checksAgree} of ${withData} ${withData === 1 ? 'comparison' : 'comparisons'}${f.checksNoData > 0 ? `, too little data for ${f.checksNoData} more` : ''}`;
};

export function checksWords(f: CheckCounts): string {
  if (f.checksTotal - f.checksNoData <= 0) return 'No data to compare with';
  return `${f.kind === 'place' ? 'Stands out' : 'Holds up'} in ${inComparisons(f)}`;
}

/** What a page says instead when it is kept but not on the list, so that "1 of 1" can't read as a perfect score. */
export const notListedWords = (f: CheckCounts): string => {
  if (f.checksTotal - f.checksNoData <= 0) return 'Not on our findings list: no data to compare with';
  if (f.checksTotal === 1) return 'Not on our findings list: only 1 comparison';
  return `Not on our findings list: ${f.kind === 'place' ? 'stands out' : 'holds up'} in only ${inComparisons(f)}`;
};
