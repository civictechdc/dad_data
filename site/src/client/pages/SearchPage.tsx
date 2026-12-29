import React, { useEffect, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { api } from '../api';
import type { SearchResponse } from '../../server/types';
import { SITE_NAME, usePageTitle } from '../site';
import { useLatest } from '../use-latest';
import { searchAddress, zipIn } from '../zip';
import { SearchResultsView } from '../components/SearchResultsView';
import { ErrorState, LoadingState } from '../components/UiPrimitives';

export function SearchPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const initialQ = searchParams.get('q') || '';
  usePageTitle(initialQ ? `Search: ${initialQ}` : 'Search');
  const navigate = useNavigate();
  const [input, setInput] = useState(initialQ);
  const [data, setData] = useState<SearchResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const latest = useLatest();

  const load = () => {
    setData(null);
    setError(null);
    latest(api.search(initialQ), setData, setError);
  };

  useEffect(() => {
    setInput(initialQ);
    load();
  }, [initialQ]);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (zipIn(input)) navigate(searchAddress(input));
    else setSearchParams(input.trim() ? { q: input.trim() } : {});
  };

  return (
    <div className="py-10">
      <div className="dd-container space-y-8">
        <h1 className="sr-only">Search results</h1>

        <div>
          <p className="eyebrow m-0 mb-2">Search ZIP codes, places, findings and measures</p>
          <form onSubmit={handleSubmit} role="search" className="flex flex-wrap sm:flex-nowrap gap-2.5 max-w-2xl">
            <label htmlFor="search-page-input" className="sr-only">
              Search {SITE_NAME}
            </label>
            <input
              id="search-page-input"
              type="search"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder="ZIP code, county, state or topic"
              className="dd-input flex-1 min-w-[min(220px,100%)] min-h-[44px]"
            />
            <button type="submit" className="dd-btn dd-btn-primary min-h-[44px] px-6">
              Search
            </button>
          </form>
        </div>

        {zipIn(initialQ) && (
          <p className="m-0 text-[16px]">
            Is {zipIn(initialQ)} your ZIP code?{' '}
            <Link to={searchAddress(initialQ)} className="text-[var(--blue)] underline font-semibold">
              See the records for where you live
            </Link>
          </p>
        )}

        {error && <ErrorState message={error} onRetry={load} />}
        {!data && !error && <LoadingState message="Searching..." />}

        {data && <SearchResultsView data={data} />}
      </div>
    </div>
  );
}
