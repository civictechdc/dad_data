import React from 'react';
import { INCONSISTENT, splitMark } from '../../inconsistent';
import { UNUSUAL_NOTED, WORD_MEANINGS } from '../../missing-words';

type Row = { shown: Record<string, string>; unusualMeasures?: readonly string[] };

/** Under a table: what the words mean that stand in it in place of a number. `open` says where each row's details are. */
export function WordsInTable({ rows, columns, open }: { rows: readonly Row[]; columns: readonly string[]; open: string }) {
  const cells = new Set(rows.flatMap((r) => columns.map((c) => r.shown[c] ?? '')));
  const isMarked = [...cells].some((cell) => splitMark(cell).marked);
  const used = WORD_MEANINGS.filter(([word]) => cells.has(word) || (word === INCONSISTENT && isMarked) || (word === UNUSUAL_NOTED && rows.some((r) => r.unusualMeasures?.length)));
  if (!used.length) return null;
  return (
    <div className="mt-3 text-[14px] text-[var(--ink-soft)] max-w-[72ch]">
      <ul className="list-none p-0 m-0 flex flex-col gap-1" role="list" aria-label="What the words in this table mean">
        {used.map(([word, meaning]) => (
          <li key={word}>
            <strong className="font-semibold text-[var(--ink)]">{word}:</strong> {meaning}
          </li>
        ))}
      </ul>
      <p className="m-0 mt-1">{open}</p>
    </div>
  );
}
