import React from 'react';
import { joinWords } from '../../server/narrative';

/** Under a number of registered voters: whether it leaves out inactive voters. */
export function ActiveOnly({ note, as: Tag = 'div' }: { note: string | undefined; as?: 'div' | 'dd' }) {
  return note ? <Tag className="m-0 mt-1 text-[12px] leading-snug text-[var(--ink-muted)]">{note}</Tag> : null;
}

/** Under a table of elections: in which of them the registered voters leave out the inactive ones, since that moves the shares of the list. */
export function ActiveOnlyYears({ history }: { history: ReadonlyArray<{ year: number; shown: Record<string, string> }> }) {
  const years = history.filter((h) => h.shown.activeOnly).map((h) => h.year);
  if (!years.length || years.length === history.length) return null;
  return (
    <p className="m-0 mt-3 text-[14px] text-[var(--ink-soft)]">
      In {joinWords(years.sort((a, b) => a - b).map(String))}, offices here gave only active voters as registered. So shares of registered voters, such as those
      taken off the list, come out higher in those years.
    </p>
  );
}
