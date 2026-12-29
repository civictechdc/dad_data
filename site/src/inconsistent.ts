// The marks on survey numbers: one for a number that conflicts with another record, and a softer one for a number that
// is only far from the office's other surveys. Shared by the server, the pages and the AI message.

export const INCONSISTENT = 'Inconsistent';
export const UNUSUAL = 'Unusual, not proven wrong';
/** Closes the reason for a mark that rests on our judgment and not on a contradiction. */
export const JUDGMENT_NOTE = "This is our judgment call: we can't prove that this number is the wrong one.";
const MARK = ` (${INCONSISTENT.toLowerCase()})`;

/** "question A9 (Voters taken off the list)", for the questions that an office's comment is about. */
export const questionsOf = ({ questions, topic }: { questions: string; topic: string }): string =>
  `${questions.includes(' to ') ? 'questions' : 'question'} ${questions} (${topic})`;

export const NAMES_SHOWN = 5;

/** An office's comment on one line, for texts without a layout. */
export const quoteOf = (comment: { questions: string; topic: string; words: string; offices: string[] }): string => {
  const who = comment.offices.length > NAMES_SHOWN ? `${comment.offices.length} offices here` : comment.offices.join(', ') || 'the office';
  return `On ${questionsOf(comment)}, ${who} wrote: “${comment.words}” (unchecked comment on the whole group of questions)`;
};

/** A number as the federal file has it, marked. */
export const markInconsistent = (count: number): string => `${count.toLocaleString('en-US')}${MARK}`;

/** Splits a marked number, so that a page can set the mark apart. */
export function splitMark(text: string): { text: string; marked: boolean } {
  return text.endsWith(MARK) ? { text: text.slice(0, -MARK.length), marked: true } : { text, marked: false };
}
