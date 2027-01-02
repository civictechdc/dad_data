/**
 * Sentences on place pages. Uses canonical `law_in_force` fields for mail-fixing rules and a fail-closed
 * allowlist (`site/src/data/offices_asked.json`) for counties whose election office has been asked. Reads src/data, no network.
 */
import { cleanNumeric, hasBallotCuring, waitSource, type SurveyWait } from './analytics.js';
import { countOf, joinWords } from './narrative.js';
import { loadOfficesAsked } from './sources.js';

const ASKED = new Set((loadOfficesAsked() as { countyFips: string[] }).countyFips);

/** What the state's rule was, for a finding, derived strictly from canonical `law_in_force` fields. */
export function fixRuleSentence(stateName: string, year: number, rule: unknown, daysRaw: unknown): string {
  if (!hasBallotCuring(rule)) {
    return `In ${year}, ${stateName} had no statewide rule giving voters a chance to fix a problem with their ballot.`;
  }
  const days = cleanNumeric(daysRaw);
  const problem = String(rule) === 'cure_mismatch_only' ? "a signature that didn't match" : 'a ballot problem';
  const told = `In ${year}, ${stateName} had a statewide rule for telling voters about ${problem}`;
  // The table counts the days from Election Day, not from when the voter was told.
  return days ? `${told}. They had until ${countOf(Math.round(days), 'day')} after Election Day to fix it.` : `${told} and giving them time to fix it.`;
}

/** Said on a finding unless the county appears in the `offices_asked.json` allowlist. */
export const notAskedYet = (fips: string, asked: ReadonlySet<string> = ASKED): string[] =>
  asked.has(fips) ? [] : ["How the county explains this number. We haven't asked its election office."];

/** Says when a county's wait is really its state's average, next to the number as well as in the sentence. */
export function sayWhoseWait(
  line: { formattedValue: string; plainSentence: string },
  wait: SurveyWait | null | undefined,
  stateName: string,
): { formattedValue: string; plainSentence: string } {
  if (wait?.of !== 'state') return { formattedValue: line.formattedValue, plainSentence: `${line.plainSentence} ${waitSource(wait)}.` };
  return {
    formattedValue: `${line.formattedValue}, all of ${stateName}`,
    plainSentence: `This is ${stateName}’s average, because too few in-person voters here answered: ${line.plainSentence[0]!.toLowerCase()}${line.plainSentence.slice(1)} ${waitSource(wait)}.`,
  };
}

/** Where everyone gets a ballot in the mail, a low share sent back is normal, not a sign that ballots went missing. */
export const sayEveryoneMailed = ({ plainSentence, peerMedian }: { plainSentence: string; peerMedian: number | null }, tooFew = false): string =>
  `${plainSentence} Every voter here is mailed a ballot, so many go unused.${tooFew ? '' : ` ${peerMedian === null ? 'Too few similar places do the same to compare it with.' : 'We compare it only with places that do the same.'}`}`;

export { withArticle } from '../place-name.js';

/** Joins measure names. Some hold an "and" of their own, so those lists need semicolons. */
export const joinMeasures = (labels: string[]): string =>
  !labels.some((l) => l.includes(' and ')) || labels.length < 2 ? joinWords(labels) : labels.length === 2 ? labels.join('; ') : `${labels.slice(0, -1).join('; ')}; and ${labels.at(-1)}`;
