/** What the newest test of our survey checks came to, in words. A line of `answers/assets/check_tests.csv`. */
export interface CheckTest {
  date?: string;
  planted?: string;
  caught?: string;
  voter_weighted_recall?: string;
  shock_cases?: string;
  shock_false_positives?: string;
  rules_checked?: string;
  seed?: string;
  git_sha?: string;
}

/** An empty cell is no number, and not 0. */
export function finiteNumber(value: string | undefined): number | null {
  const parsed = value?.trim() ? Number(value) : NaN;
  return Number.isFinite(parsed) ? parsed : null;
}

export const longDate = (day?: string) => new Date(`${day}T00:00:00Z`).toLocaleDateString('en-US', { dateStyle: 'long', timeZone: 'UTC' });

/** "To test our checks, we put 60 made-up mistakes into a copy of the survey …, and the checks caught 45." Null without a test. */
export function checkTestWords(test?: CheckTest | null): string | null {
  const planted = finiteNumber(test?.planted);
  const caught = finiteNumber(test?.caught);
  if (!test || !planted || caught === null) return null;
  const real = finiteNumber(test.shock_cases);
  const mistaken = finiteNumber(test.shock_false_positives);
  return (
    `To test our checks, we put ${planted} made-up mistakes into a copy of the survey${test.date ? ` on ${longDate(test.date)}` : ''}. The checks caught ${caught}.` +
    (real && mistaken !== null
      ? ` We also made up ${real} changes that can really happen, such as a state's switch to voting by mail. The checks took ${mistaken === 0 ? 'none' : mistaken} of them for ${mistaken === 1 ? 'a mistake' : 'mistakes'}.`
      : '')
  );
}
