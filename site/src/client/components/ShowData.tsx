import React from 'react';
import type { DataLine } from '../../server/show-data';

/** The formula, counts and coverage behind one number, closed until the reader asks. */
export function ShowData({ lines, measure }: { lines: DataLine[] | undefined; measure: string }) {
  if (!lines?.length) return null;
  return (
    <details className="mt-1">
      <summary className="w-fit min-h-[44px] flex items-center cursor-pointer text-[14px] text-[var(--blue)] underline">
        Show the data<span className="sr-only"> behind {measure}</span>
      </summary>
      <dl className="m-0 mb-1 grid gap-x-4 gap-y-1.5 sm:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)] font-mono-data text-[12px]">
        {lines.map((line) => (
          <React.Fragment key={line.label}>
            <dt className="text-[var(--ink-muted)]">{line.label}</dt>
            <dd className="m-0 mb-1.5 sm:mb-0 text-[var(--ink)] break-words">{line.value}</dd>
          </React.Fragment>
        ))}
      </dl>
    </details>
  );
}
