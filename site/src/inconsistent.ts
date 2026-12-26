// The marks on survey numbers: one for a number that conflicts with another record, and a softer one for a number that
// is only far from the office's other surveys. Shared by the server, the pages and the AI message.

export const INCONSISTENT = 'Inconsistent';
export const UNUSUAL = 'Unusual, not proven wrong';
const MARK = ` (${INCONSISTENT.toLowerCase()})`;

/** A number as the federal file has it, marked. */
export const markInconsistent = (count: number): string => `${count.toLocaleString('en-US')}${MARK}`;

/** Splits a marked number, so that a page can set the mark apart. */
export function splitMark(text: string): { text: string; marked: boolean } {
  return text.endsWith(MARK) ? { text: text.slice(0, -MARK.length), marked: true } : { text, marked: false };
}
