import { Link } from 'react-router-dom';
import type { ChangedNumbers, ChangeList, ComparedFile, InconsistentNumbers, OfficeComment, UnusualNumbers } from '../../server/types';
import { INCONSISTENT, NAMES_SHOWN, questionsOf, splitMark, UNUSUAL } from '../../inconsistent';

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

const LINK = 'text-[var(--blue)] underline';

/** The files that a box's numbers come from, each with a link to the data and the office's row in it. */
function Files({ files, list }: { files: ComparedFile[]; list?: { name: string; path: string } }) {
  if (!files.length) return null;
  return (
    <>
      <h2 className="text-[15px] font-semibold m-0 mt-4 mb-1">Where to look it up</h2>
      <ul className="m-0 pl-5 space-y-1 max-w-[80ch] text-[var(--ink-soft)] break-words">
        {files.map((f) => (
          <li key={f.url ?? f.name}>
            {f.url ? (
              <a className={LINK} href={f.url}>
                {f.name}
              </a>
            ) : (
              f.name
            )}
            {f.copy && (
              <>
                {'. Our copy, to download: '}
                <Link className={LINK} to={f.copy.path}>
                  {f.copy.name}
                </Link>
              </>
            )}
            {f.rows.length > 0 && `. ${f.rows.length === 1 ? 'Row' : 'Rows'}: ${f.rows.join('; ')}`}
          </li>
        ))}
        {list && (
          <li>
            <Link className={LINK} to={list.path}>
              {list.name}
            </Link>
          </li>
        )}
      </ul>
    </>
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
              {n.comparison && <dd className="m-0 text-[var(--ink-soft)]">{n.comparison}</dd>}
              <dd className="m-0 flex justify-between gap-4">
                <span>In the federal file</span>
                <strong className="font-mono-data">{n.filed}</strong>
              </dd>
              {n.others.map((o) => (
                <dd key={o.label} className="m-0 flex justify-between gap-4 text-[var(--ink-soft)]">
                  <span>{o.label}</span>
                  <span className="font-mono-data">
                    {o.path ? (
                      <Link className={LINK} to={o.path}>
                        {o.value}
                      </Link>
                    ) : (
                      o.value
                    )}
                  </span>
                </dd>
              ))}
              {n.years && n.years.length > 0 && (
                <dd className="m-0 mt-1 text-[13px] text-[var(--ink-soft)]">
                  One by one:{' '}
                  {n.years.map((y, i) => (
                    <span key={y.year}>
                      {i > 0 && ', '}
                      <Link className={LINK} to={y.path}>
                        {y.value}
                      </Link>{' '}
                      in {y.year}
                    </span>
                  ))}
                </dd>
              )}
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

const COMMENTS_SHOWN = 3;

const formatSupplementDate = (day: string) =>
  /^\d{4}-\d{2}-\d{2}$/.test(day)
    ? new Date(`${day}T00:00:00Z`).toLocaleDateString('en-US', { dateStyle: 'long', timeZone: 'UTC' })
    : day;

/** One comment in the office's own words, with the question and the survey it stands in. */
export function Quote({ comment: c, year, stateName }: { comment: OfficeComment; year: number; stateName?: string }) {
  const from = c.offices.length > NAMES_SHOWN ? `${c.offices.length} offices here` : c.offices.join(', ');
  return (
    <figure className="m-0 mt-3 max-w-[75ch]">
      <blockquote className="m-0 pl-3 border-l-2 border-[var(--ink-muted)] whitespace-pre-line break-words">“{c.words}”</blockquote>
      <figcaption className="mt-1 text-[13px] text-[var(--ink-soft)]">
        {from ? `${from}, on ` : 'On '}
        {questionsOf(c)}, {year} survey.
        {c.alike > 1 && ` This response appears in ${c.alike.toLocaleString('en-US')}${stateName ? ` ${stateName}` : ''} records.`}
      </figcaption>
    </figure>
  );
}

/** What the offices wrote about a box's numbers. It's their account, so it stands as a quotation. */
function OfficeWords({ comments = [], year, stateName }: { comments?: OfficeComment[]; year: number; stateName?: string }) {
  if (!comments.length) return null;
  const more = comments.slice(COMMENTS_SHOWN);
  return (
    <>
      <h2 className="text-[15px] font-semibold m-0 mt-4 mb-1">What the {comments.some((c) => c.offices.length) ? 'offices' : 'office'} wrote</h2>
      <p className="m-0 max-w-[75ch] text-[var(--ink-soft)]">
        This note was filed by the office for the whole group of questions in the federal survey.{' '}
        <Link className={LINK} to="/data/survey-office-comments">
          Every comment, next to its numbers
        </Link>
      </p>
      {comments.slice(0, COMMENTS_SHOWN).map((c) => (
        <Quote key={`${c.questions}|${c.words}`} comment={c} year={year} stateName={stateName} />
      ))}
      {more.length > 0 && (
        <details className="mt-3">
          <summary className="cursor-pointer min-h-[44px] inline-flex items-center">
            Show {more.length} more {more.length === 1 ? 'comment' : 'comments'}
          </summary>
          {more.map((c) => (
            <Quote key={`${c.questions}|${c.words}`} comment={c} year={year} stateName={stateName} />
          ))}
        </details>
      )}
    </>
  );
}

/** The numbers that conflict with other records: what the file has, what it conflicts with, and why. */
export function InconsistentBox({ data, year, stateName }: { data: InconsistentNumbers; year: number; stateName?: string }) {
  return (
    <section
      aria-label="Inconsistent numbers"
      className="mt-5 bg-[var(--orange-soft)] border-l-4 border-[var(--orange)] p-4 rounded-r-[6px] text-[15px] text-[var(--ink)]"
    >
      <p className="m-0 max-w-[80ch]">{data.note}</p>
      <FiledNumbers data={data} why="What they conflict with" line="border-[var(--orange)]" />
      {data.answers && <p className="m-0 mt-3 max-w-[80ch] text-[var(--ink-soft)]">{data.answers}</p>}
      <OfficeWords comments={data.comments} year={year} stateName={stateName} />
      {data.towns && (
        <details className="mt-3 text-[var(--ink-soft)]">
          <summary className="cursor-pointer">
            {data.towns.length === 1 ? 'The place whose numbers are' : `The ${data.towns.length} places whose numbers are`} inconsistent, with the reason on each page
          </summary>
          <p className="m-0 mt-2 max-w-[80ch]">
            {data.towns.map((t, i) => (
              <span key={t.path}>
                {i > 0 && ', '}
                <Link className={LINK} to={`${t.path}?year=${year}`}>
                  {t.name}
                </Link>
              </span>
            ))}
          </p>
        </details>
      )}
      <Files files={data.files} list={{ name: 'Every inconsistent number, with the reason', path: '/data/survey-inconsistent-numbers' }} />
    </section>
  );
}

const LIST_LINKS: Record<ChangeList, string> = {
  'survey-changed-values': 'Every number we changed, with the reason',
  'survey-unanswered-numbers': 'Every number we read as no answer, with the reason',
  'survey-inconsistent-numbers': 'Every inconsistent number, with the reason',
};

/** The numbers that our tables changed: what the file has, what we use, and why. */
export function ChangedBox({ data, year }: { data: ChangedNumbers; year: number }) {
  return (
    <details className="mt-5 border border-[var(--line)] p-4 rounded-[6px] text-[15px] text-[var(--ink)]">
      <summary className="cursor-pointer max-w-[80ch]">{data.note}</summary>
      <FiledNumbers data={data} why="Why we changed them" line="border-[var(--line)]" />
      <Files files={data.files} />
      {data.places.length > 0 && (
        <p className="m-0 mt-4 max-w-[80ch] text-[var(--ink-soft)]">
          Each place's page has its own numbers and the reason:{' '}
          {data.places.map((p, i) => (
            <span key={p.path}>
              {i > 0 && ', '}
              <Link className={LINK} to={`${p.path}?year=${year}`}>
                {p.name}
              </Link>
            </span>
          ))}
          .
        </p>
      )}
      {data.tables.map((table) => (
        <p key={table} className="m-0 mt-4 max-w-[80ch] text-[var(--ink-soft)]">
          <Link className={LINK} to={`/data/${table}`}>
            {LIST_LINKS[table]}
          </Link>
        </p>
      ))}
    </details>
  );
}

/** "Mail ballots rejected, 239 in 2024, against 0 to 61 in its 6 other surveys". */
const unusualLine = (n: UnusualNumbers['numbers'][number], year: number) =>
  `${n.label}, ${n.filed} in ${year}${n.range ? `, against ${n.range.value} in its ${n.range.surveys} other surveys` : ''}`;

/** Numbers that are far from the office's other surveys, and still used: what is unusual, and where to read how we tell. */
export function UnusualBox({ data, year, stateName, id = 'unusual-numbers' }: { data: UnusualNumbers; year: number; stateName?: string; id?: string }) {
  const supplement = data.postReleaseReviews;
  const links = (
    <div className="mt-4 space-y-2 max-w-[80ch] text-[var(--ink-soft)]">
      <p className="m-0">
        <Link className={LINK} to="/how-we-know#mistake-or-unusual">
          How we tell a mistake from an unusual number
        </Link>
        {' · '}
        <Link className={LINK} to="/data/survey-unusual-numbers">
          Published list of unusual numbers
        </Link>
      </p>
      {supplement && (
        <p className="m-0 text-[13px] flex flex-wrap items-center gap-x-1.5 gap-y-1">
          <span className="inline-block font-mono-data text-[12px] bg-[var(--paper-sunk)] border border-[var(--line)] rounded px-1.5 py-0.5 text-[var(--ink)]">
            Post-release review supplement · {formatSupplementDate(supplement.updatedDate)}
          </span>
          <span>
            Added after the live release table ({supplement.count} {supplement.count === 1 ? 'review' : 'reviews'} here):
          </span>
          <a className={`${LINK} inline-flex items-center py-1 px-1`} href={supplement.jsonPath}>
            JSON
          </a>
          <span aria-hidden="true">·</span>
          <a className={`${LINK} inline-flex items-center py-1 px-1`} href={supplement.csvPath}>
            CSV
          </a>
        </p>
      )}
    </div>
  );
  const box = 'mt-5 [overflow-wrap:anywhere] border border-dashed border-[var(--ink-muted)] p-4 rounded-[6px] text-[15px] text-[var(--ink)]';
  if (!data.places.length) {
    return (
      <details id={id} className={box}>
        <summary className="cursor-pointer min-h-11 max-w-[75ch]">
          <strong>{UNUSUAL}:</strong> {data.numbers.map((n) => unusualLine(n, year)).join('; ')}.{' '}
          <span className={LINK}>See why.</span>
        </summary>
        <p className="m-0 mt-4 max-w-[80ch]">{data.note}</p>
        <FiledNumbers data={data} why="What we could compare" line="border-[var(--line)]" />
        <OfficeWords comments={data.comments} year={year} stateName={stateName} />
        <Files files={data.files} />
        {links}
      </details>
    );
  }
  return (
    <details id={id} className={box}>
      <summary className="cursor-pointer min-h-11 max-w-[75ch]">
        <strong>{UNUSUAL}</strong> · {data.places.length} {data.places.length === 1 ? 'office' : 'offices'} in {year}.{' '}
        <span className={LINK}>See why.</span>
      </summary>
      <p className="m-0 mt-4 max-w-[75ch]">{data.note}</p>
      <ul className="m-0 mt-4 pl-5 space-y-1 max-w-[75ch] text-[var(--ink-soft)]">
        {data.places.map((p, i) => (
          <li key={`${p.name}${i}`}>
            {p.path ? (
              <Link className={LINK} to={`${p.path}?year=${year}`}>
                {p.name}
              </Link>
            ) : (
              p.name
            )}
            : {p.numbers}
          </li>
        ))}
      </ul>
      <OfficeWords comments={data.comments} year={year} stateName={stateName} />
      <Files files={data.files} />
      {links}
    </details>
  );
}
