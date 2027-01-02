/**
 * What a finding's comparisons came to, in words. A county stands out in one; a pattern across states holds up in one.
 * A comparison that couldn't be made must not read as one that disagrees.
 */
export interface CheckCounts {
  kind: 'place' | 'pattern';
  checksAgree: number;
  checksTotal: number;
  checksNoData: number;
}

const inComparisons = (f: CheckCounts): string => {
  const withData = f.checksTotal - f.checksNoData;
  return `${f.checksAgree} of ${withData} ${withData === 1 ? 'comparison' : 'comparisons'}${f.checksNoData > 0 ? `, ${f.checksNoData} not compared` : ''}`;
};

export function checksWords(f: CheckCounts): string {
  if (f.checksTotal - f.checksNoData <= 0) return 'Nothing compared';
  return `${f.kind === 'place' ? 'Stands out' : 'Holds up'} in ${inComparisons(f)}`;
}

/** What a page says instead when it is kept but not on the list, so that "1 of 1" can't read as a perfect score. */
export const notListedWords = (f: CheckCounts): string => {
  if (f.checksTotal - f.checksNoData <= 0) return 'Not on our findings list: nothing compared';
  if (f.checksTotal === 1) return 'Not on our findings list: only 1 comparison';
  return `Not on our findings list: ${f.kind === 'place' ? 'stands out' : 'holds up'} in only ${inComparisons(f)}`;
};
