import React from 'react';
import { Link } from 'react-router-dom';
import type { AuditabilityDetails } from '../../server/types';

export function AuditabilityBackdrop({ data, year, multiplePlaces }: {
  data?: AuditabilityDetails;
  year: number;
  multiplePlaces?: number;
}) {
  const multi = multiplePlaces !== undefined && multiplePlaces > 1;
  const rows = [
    ['How ballots are marked', data?.marking.length ? data.marking : [multi
      ? 'See how ballots were marked on each state’s page.'
      : 'Equipment information is unavailable for this place and election.']],
    ['Post-election hand checks required by law', [data?.law ?? (multi
      ? 'See each state’s law for this election.' : 'State law information is unavailable for this election.')]],
    ['Published check results', data?.results.length ? data.results : [multi
      ? 'See the published check counts for each state.' : 'Published check counts are unavailable for this election.']],
    ['Official ballot-by-ballot records', [data?.records ?? (multi
      ? 'See what the archive holds for each state.' : 'Official ballot-by-ballot records are unconfirmed for this place and election.')]],
  ] as const;
  const link = 'inline-flex min-h-[44px] items-center font-semibold text-[var(--blue)] underline underline-offset-2';
  return (
    <section aria-labelledby="auditability-heading" className="rounded-[6px] border border-[var(--line)] p-4 sm:p-6">
      <h2 id="auditability-heading" className="m-0 font-serif text-[24px] font-semibold">Can this count be checked?</h2>
      <p className="my-2 text-[15px] text-[var(--ink-soft)]">
        {multi
          ? `This finding covers ${multiplePlaces} states. The evidence varies by place.`
          : `Evidence for the ${year} election.`}
      </p>
      <dl className="m-0 divide-y divide-[var(--line)] text-[15px]">
        {rows.map(([label, values], index) => (
          <div key={label} className="grid gap-1 py-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,2fr)] sm:gap-4">
            <dt className="font-semibold">{label}</dt>
            <dd className="m-0 min-w-0 break-words text-[var(--ink-soft)]">
              {data?.county && (index === 1 || index === 2) && <p className="m-0 font-semibold">Statewide evidence</p>}
              <EvidenceLines values={values} />
              {index === 2 && data?.countyResults?.length ? (
                <>
                  <p className="mb-0 mt-2 font-semibold">County records</p>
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

function EvidenceLines({ values }: { values: readonly string[] }) {
  return values.length === 1 ? values[0] : (
    <ul className="m-0 space-y-1 pl-5">
      {values.map((value) => <li key={value}>{value}</li>)}
    </ul>
  );
}
