/** Shown at the address of a county finding that is no longer made. Asks the site's search which county it was. */
import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { api } from '../api';
import type { SearchResponse } from '../../server/types';
import { ErrorState, LoadingState } from './UiPrimitives';

/** The county in a finding's address, such as "provisional-37051-2024". Findings about patterns have none. */
export const countyOfFinding = (id: string): string | null => /^[a-z]+-(\d{5})-\d{4}$/.exec(id)?.[1] ?? null;

type County = { title: string; to: string };

/** Only an exact match on the county's own code will do. */
export function countyIn(answer: Pick<SearchResponse, 'bestMatch'>, fips: string): County | null {
  const match = answer.bestMatch;
  return match?.to.endsWith(`/${fips}`) ? { title: match.title, to: match.to } : null;
}

export function OffTheList({ fips, initialCounty }: { fips: string; initialCounty?: County | null }) {
  const [county, setCounty] = useState<County | null | undefined>(initialCounty);

  useEffect(() => {
    let current = true;
    const show = (found: County | null) => {
      if (current) setCounty(found);
    };
    api.search(fips).then((answer) => show(countyIn(answer, fips)), () => show(null));
    return () => {
      current = false;
    };
  }, [fips]);

  if (county === undefined) return <LoadingState message="Loading this finding..." />;
  if (!county) return <ErrorState message="Finding not found" />;
  return (
    <div className="dd-container py-16">
      <h1 className="font-serif text-[clamp(30px,4vw,42px)] font-semibold m-0 mb-3">That finding isn't on our list now</h1>
      <p className="text-[17px] text-[var(--ink-soft)] m-0 mb-6 max-w-[60ch]">
        We list only a few counties for each question. The list changes when we get new data or improve how we compare.{' '}
        {county.title} still has its own page, with all its numbers.
      </p>
      <div className="flex flex-wrap gap-3">
        <Link to={county.to} className="dd-btn dd-btn-primary">
          See {county.title}
        </Link>
        <Link to="/findings" className="dd-btn dd-btn-secondary">
          See all findings
        </Link>
      </div>
    </div>
  );
}
