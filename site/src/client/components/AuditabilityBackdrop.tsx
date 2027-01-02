import React from 'react';
import { Link } from 'react-router-dom';
import type { AuditabilityDetails } from '../../server/types';

export function AuditabilityBackdrop({ data, year, multiplePlaces }: {
  data?: AuditabilityDetails;
  year: number;
  multiplePlaces?: number;
}) {
  const multi = multiplePlaces !== undefined && multiplePlaces > 1;
  const missing = multi ? 'See each state’s page.' : 'Not in our tables.';
  const rows = [
    ['Is there paper to check?', [data?.paper || missing]],
    ['Do state rules require a check after the election?', [data?.law ?? missing]],
    ['What did the checks find?', data?.results.length ? data.results : [multi
      ? missing : `${missing} That doesn’t mean that nobody checked.`]],
    ['Are there records of each ballot?', [data?.records ?? missing]],
  ] as const;
  const link = 'inline-flex min-h-[44px] items-center font-semibold text-[var(--blue)] underline underline-offset-2';
  return (
    <section aria-labelledby="auditability-heading" className="rounded-[6px] border border-[var(--line)] p-4 sm:p-6">
      <h2 id="auditability-heading" className="m-0 font-serif text-[24px] font-semibold">Can this count be checked?</h2>
      <p className="my-2 text-[15px] text-[var(--ink-soft)]">
        {multi
          ? `This finding covers ${multiplePlaces} states. The answer differs from place to place.`
          : `What our tables say about the ${year} election.`}
      </p>
      <dl className="m-0 divide-y divide-[var(--line)] text-[15px]">
        {rows.map(([label, values], index) => (
          <div key={label} className="grid gap-1 py-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,2fr)] sm:gap-4">
            <dt className="font-semibold">{label}</dt>
            <dd className="m-0 min-w-0 break-words text-[var(--ink-soft)]">
              {data?.county && (index === 1 || index === 2) && <p className="m-0 font-semibold">In the whole state</p>}
              <EvidenceLines values={values} />
              {index === 0 && data?.marking.length ? <EvidenceLines values={data.marking} list /> : null}
              {index === 2 && data?.countyResults?.length ? (
                <>
                  <p className="mb-0 mt-2 font-semibold">In this county</p>
                  <EvidenceLines values={data.countyResults} />
                </>
              ) : null}
            </dd>
          </div>
        ))}
      </dl>
      <div className="flex flex-wrap gap-x-4 text-[15px]">
        <Link className={link} to="/how-we-know">How we know</Link>
        {multi && <Link className={link} to={`/places?year=${year}`}>Find a state’s page</Link>}
        <Link className={link} to="/data/mart-5-tech-audits-certification">See the state audit and equipment data</Link>
      </div>
    </section>
  );
}

function EvidenceLines({ values, list = false }: { values: readonly string[]; list?: boolean }) {
  return values.length === 1 && !list ? values[0] : (
    <ul className="m-0 list-disc space-y-1 pl-5">
      {values.map((value) => <li key={value}>{value}</li>)}
    </ul>
  );
}
