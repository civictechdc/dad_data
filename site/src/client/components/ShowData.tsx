import React from 'react';
import type { DataLine } from '../../server/show-data';

/** The formula, counts and coverage behind one number. "Show the numbers" at the top of the page opens it. */
export function ShowData({ lines }: { lines: DataLine[] | undefined }) {
  if (!lines?.length) return null;
  return (
    <dl className="mt-3 mb-0 grid gap-x-4 gap-y-1.5 sm:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)] font-mono-data text-[12px]">
      {lines.map((line) => (
        <React.Fragment key={line.label}>
          <dt className="text-[var(--ink-muted)]">{line.label}</dt>
          <dd className="m-0 mb-1.5 sm:mb-0 text-[var(--ink)] break-words">{line.value}</dd>
        </React.Fragment>
      ))}
    </dl>
  );
}
