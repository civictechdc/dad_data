/** Tells the reader why some of the page's numbers are missing. */
export function HeldBackNote({ note }: { note: string }) {
  return (
    <div role="note" aria-label="Numbers left out" className="mt-5 bg-[var(--orange-soft)] border-l-4 border-[var(--orange)] p-4 rounded-r-[6px] text-[15px] text-[var(--ink)]">
      {note}
    </div>
  );
}
