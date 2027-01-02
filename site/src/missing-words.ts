// What a table shows where it has no number, and what those words mean. Shared by the server and the pages.

import { INCONSISTENT } from './inconsistent.js';
import { percent } from './percent.js';
import { EAVS_SENTINEL_LABELS } from './server/analytics.js';
import { MIN_COVERAGE } from './server/state-rate-math.js';

export const DOES_NOT_ADD_UP = "Doesn't add up";
export const NOT_IN_FULL = 'Not reported in full';
export const TOO_FEW_REPORTED = 'Too few reported';
/** Under the year, where a number of that year is one that we doubt. */
export const UNUSUAL_NOTED = 'Unusual count noted';

/** The words that don't explain themselves. "No number", "Not asked" and "None to count" do. */
export const WORD_MEANINGS: ReadonlyArray<readonly [word: string, meaning: string]> = [
  [INCONSISTENT, 'the numbers in the federal survey conflict with other records.'],
  [DOES_NOT_ADD_UP, "the counts behind this number can't all be right, such as more ballots rejected than sent back."],
  [NOT_IN_FULL, 'the survey has only some of the counts that we need for this number.'],
  [TOO_FEW_REPORTED, `the offices with numbers we can use have less than ${percent(MIN_COVERAGE)} of the voters.`],
  [UNUSUAL_NOTED, "we doubt a number behind that year, but can't prove it wrong."],
  [EAVS_SENTINEL_LABELS.not_available, 'this is the answer in the survey. It is not the same as zero.'],
  [EAVS_SENTINEL_LABELS.not_applicable, 'this is the answer in the survey. It is not the same as zero.'],
];
