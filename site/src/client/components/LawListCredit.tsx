import React from 'react';
import { NewTabLink } from './UiPrimitives';

/** Who wrote the words next to each rule change, and how they worked. */
export function LawListCredit({ className }: { className: string }) {
  return (
    <p className={className}>
      The rule changes, and the words on what each one did, are from{' '}
      <NewTabLink href="https://timesplacesandmanner.org/about" className="text-[var(--blue)] underline underline-offset-2">
        Times, Places and Manner
      </NewTabLink>
      . Its authors researched them with the help of AI tools. They say that they checked them against the text of the law, order or
      ruling wherever it could be read.
    </p>
  );
}
