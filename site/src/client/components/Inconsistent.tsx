import { Link } from 'react-router-dom';
import type { ChangedNumbers, ChangeList, InconsistentNumbers } from '../../server/types';
import { INCONSISTENT, splitMark } from '../../inconsistent';
import { townPath } from '../../places';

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

/** Each number as the file has it, next to others, and the reasons under them. */
function FiledNumbers({ data, why, line }: { data: InconsistentNumbers; why: string; line: string }) {
  return (
    <>
      {data.numbers.length > 0 && (
        <dl className="m-0 mt-4 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-x-8 gap-y-4">
          {data.numbers.map((n) => (
            <div key={n.label} className={`border-t pt-2 ${line}`}>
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
          <h2 className="text-[15px] font-semibold m-0 mt-4 mb-1">{why}</h2>
          <ul className="m-0 pl-5 space-y-1 max-w-[80ch] text-[var(--ink-soft)]">
            {data.reasons.map((reason) => (
              <li key={reason}>{reason}</li>
            ))}
          </ul>
        </>
      )}
    </>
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
      <FiledNumbers data={data} why="What they conflict with" line="border-[var(--orange)]" />
    </section>
  );
}

const LIST_LINKS: Record<ChangeList, string> = {
  'survey-changed-values': 'Every number we changed, with the reason',
  'survey-unanswered-numbers': 'Every number we read as no answer, with the reason',
};

/** The numbers that our tables changed: what the file has, what we use, and why. */
export function ChangedBox({ data, stateAbbr, year }: { data: ChangedNumbers; stateAbbr: string; year: number }) {
  return (
    <details className="mt-5 border border-[var(--line)] p-4 rounded-[6px] text-[15px] text-[var(--ink)]">
      <summary className="cursor-pointer max-w-[80ch]">{data.note}</summary>
      <FiledNumbers data={data} why="Why we changed them" line="border-[var(--line)]" />
      {data.places.length > 0 && (
        <p className="m-0 mt-4 max-w-[80ch] text-[var(--ink-soft)]">
          Each place's page has its own numbers and the reason:{' '}
          {data.places.map((p, i) => (
            <span key={p.id}>
              {i > 0 && ', '}
              <Link className="text-[var(--blue)] underline" to={`${townPath(stateAbbr, p.id)}?year=${year}`}>
                {p.name}
              </Link>
            </span>
          ))}
          .
        </p>
      )}
      {data.tables.map((table) => (
        <p key={table} className="m-0 mt-4 max-w-[80ch] text-[var(--ink-soft)]">
          <Link className="text-[var(--blue)] underline" to={`/data/${table}`}>
            {LIST_LINKS[table]}
          </Link>
        </p>
      ))}
    </details>
  );
}
