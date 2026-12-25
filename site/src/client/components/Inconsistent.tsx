import { Link } from 'react-router-dom';
import type { ChangedNumbers, ChangeList, InconsistentNumbers, UnusualNumbers } from '../../server/types';
import { INCONSISTENT, splitMark, UNUSUAL } from '../../inconsistent';
import { townPath } from '../../places';

/** Whether the office's page lists this number as unusual. The label is the number's name in that list. */
export const isUnusual = (data: UnusualNumbers | null, label: string) => Boolean(data?.numbers.some((n) => n.label === label));

/** A count, with a mark when it conflicts with another record, or a softer one when it is only unusual. */
export function Count({ children, unusual }: { children: string | undefined; unusual?: boolean }) {
  const { text, marked } = splitMark(children ?? '');
  if (!marked && unusual) {
    return (
      <span className="inline-flex flex-wrap items-baseline gap-x-2">
        {text}
        <span className="font-mono-data text-[12px] font-medium text-[var(--ink-soft)] border border-[var(--line)] px-1.5 py-0.5 rounded">
          {UNUSUAL}
        </span>
      </span>
    );
  }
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
function FiledNumbers({ data, why, line }: { data: Pick<InconsistentNumbers, 'numbers'> & { reasons?: string[] }; why?: string; line: string }) {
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
      {data.reasons && data.reasons.length > 0 && (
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

/** Numbers that are far from the office's other surveys, and still used: what is unusual, and where to read how we tell. */
export function UnusualBox({ data, year }: { data: UnusualNumbers; year: number }) {
  const links = (
    <p className="m-0 mt-4 max-w-[80ch] text-[var(--ink-soft)]">
      <Link className="text-[var(--blue)] underline" to="/how-we-know#mistake-or-unusual">
        How we tell a mistake from an unusual number
      </Link>
      {' · '}
      <Link className="text-[var(--blue)] underline" to="/data/survey-unusual-numbers">
        Every number with this label
      </Link>
    </p>
  );
  const box = 'mt-5 border border-dashed border-[var(--ink-muted)] p-4 rounded-[6px] text-[15px] text-[var(--ink)]';
  if (!data.places.length) {
    return (
      <section aria-label={UNUSUAL} className={box}>
        <p className="m-0 max-w-[80ch]">{data.note}</p>
        <FiledNumbers data={data} why="What we could compare" line="border-[var(--line)]" />
        {links}
      </section>
    );
  }
  return (
    <details className={box}>
      <summary className="cursor-pointer max-w-[80ch]">{data.note}</summary>
      <ul className="m-0 mt-4 pl-5 space-y-1 text-[var(--ink-soft)]">
        {data.places.map((p, i) => (
          <li key={`${p.name}${i}`}>
            {p.path ? (
              <Link className="text-[var(--blue)] underline" to={`${p.path}?year=${year}`}>
                {p.name}
              </Link>
            ) : (
              p.name
            )}
            : {p.numbers}
          </li>
        ))}
      </ul>
      {links}
    </details>
  );
}
