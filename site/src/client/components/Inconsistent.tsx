import type { InconsistentNumbers } from '../../server/types';
import { INCONSISTENT, splitMark } from '../../inconsistent';

/** A count, with a mark when it conflicts with another record. */
export function Count({ children }: { children: string | undefined }) {
  const { text, marked } = splitMark(children ?? '');
  if (!marked) return <>{text}</>;
  return (
    <span className="inline-flex flex-wrap items-baseline gap-x-2">
      {text}
      <span className="font-mono-data text-[12px] font-medium text-[var(--orange-deep)] bg-[var(--orange-soft)] px-1.5 py-0.5 rounded whitespace-nowrap">
        {INCONSISTENT}
      </span>
    </span>
  );
}

/** The numbers that conflict with other records: what the file has, what it conflicts with, and why. */
export function InconsistentBox({ data }: { data: InconsistentNumbers }) {
  return (
    <section
      aria-label="Inconsistent numbers"
      className="mt-5 bg-[var(--orange-soft)] border-l-4 border-[var(--orange)] p-4 rounded-r-[6px] text-[15px] text-[var(--ink)]"
    >
      <p className="m-0 max-w-[80ch]">{data.note}</p>
      {data.numbers.length > 0 && (
        <dl className="m-0 mt-4 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-x-8 gap-y-4">
          {data.numbers.map((n) => (
            <div key={n.label} className="border-t border-[var(--orange)] pt-2">
              <dt className="font-semibold">{n.label}</dt>
              <dd className="m-0 flex justify-between gap-4">
                <span>In the federal file</span>
                <strong className="font-mono-data">{n.filed}</strong>
              </dd>
              {n.others.map((o) => (
                <dd key={o.label} className="m-0 flex justify-between gap-4 text-[var(--ink-soft)]">
                  <span>{o.label}</span>
                  <span className="font-mono-data">{o.value}</span>
                </dd>
              ))}
            </div>
          ))}
        </dl>
      )}
      {data.reasons.length > 0 && (
        <>
          <h2 className="text-[15px] font-semibold m-0 mt-4 mb-1">What they conflict with</h2>
          <ul className="m-0 pl-5 space-y-1 max-w-[80ch] text-[var(--ink-soft)]">
            {data.reasons.map((reason) => (
              <li key={reason}>{reason}</li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
