/** How many checks agree, in words. A check without data must not read as one that disagrees. */
export function checksWords(f: { checksAgree: number; checksTotal: number; checksNoData: number }): string {
  const withData = f.checksTotal - f.checksNoData;
  if (withData <= 0) return 'no check has data';
  const checkUnit = withData === 1 ? 'check agrees' : 'checks agree';
  const agree =
    f.checksAgree === withData && f.checksNoData > 0
      ? `${f.checksAgree} ${f.checksAgree === 1 ? 'check agrees' : 'checks agree'}`
      : `${f.checksAgree} of ${withData} ${checkUnit}`;
  return f.checksNoData > 0 ? `${agree}, ${f.checksNoData} ${f.checksNoData === 1 ? 'has' : 'have'} no data` : agree;
}

/** What a page says instead when it is kept but not on the list, so that "1 of 1" can't read as a perfect score. */
export const notListedWords = (f: { checksAgree: number; checksTotal: number; checksNoData: number }): string => {
  const withData = f.checksTotal - f.checksNoData;
  return `Not on our findings list: ${
    withData <= 0 ? 'no check has enough data' : f.checksTotal === 1 ? 'only 1 check' : `only ${checksWords(f)}`
  }`;
};
