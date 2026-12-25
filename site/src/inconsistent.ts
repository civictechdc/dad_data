// The mark on a survey number that conflicts with another record. Shared by the server, the pages and the AI message.

export const INCONSISTENT = 'Inconsistent';
const MARK = ` (${INCONSISTENT.toLowerCase()})`;

/** A number as the federal file has it, marked. */
export const markInconsistent = (count: number): string => `${count.toLocaleString('en-US')}${MARK}`;

/** Splits a marked number, so that a page can set the mark apart. */
export function splitMark(text: string): { text: string; marked: boolean } {
  return text.endsWith(MARK) ? { text: text.slice(0, -MARK.length), marked: true } : { text, marked: false };
}
