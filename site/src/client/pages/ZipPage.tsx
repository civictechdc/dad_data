import React, { useEffect, useState } from 'react';
import { Link, Navigate, useNavigate, useSearchParams } from 'react-router-dom';
import { api, type ZipLookup } from '../api';
import { ErrorState, LoadingState } from '../components/UiPrimitives';
import { CountyBroadsheet } from '../components/CountyBroadsheet';
import { districtPath, STATE_NAME_BY_ABBR } from '../../places';
import { MATCHED_CONGRESS, SURVEY_ITEM_YEAR } from '../../server/thresholds';
import { usePageTitle } from '../site';
import { useLatest } from '../use-latest';
import { trackSearch } from '../telemetry';
import { roughShare, searchAddress, zipIn } from '../zip';

/** Leads from a ZIP code to its county page. When the ZIP code crosses counties, it asks which one. */
export function ZipPage({
  initialPlace = undefined,
  initialZip = '',
}: {
  initialPlace?: ZipLookup | null;
  initialZip?: string;
} = {}) {
  const [params] = useSearchParams();
  const code = params.get('code') ?? initialZip;
  const zip = zipIn(code);
  const navigate = useNavigate();
  const [input, setInput] = useState(code);
  const [found, setFound] = useState<{ zip: string; place: ZipLookup | null } | null>(
    initialPlace !== undefined && zip ? { zip, place: initialPlace } : null,
  );
  const [error, setError] = useState<string | null>(null);
  const latest = useLatest();

  const load = () => {
    setError(null);
    if (!zip) return;
    const startedAt = typeof performance !== 'undefined' ? performance.now() : 0;
    const zipPrefix = `zip:${zip.slice(0, 3)}xx`;
    latest(
      api.getZip(zip).then((place) => ({ zip, place })),
      (res) => {
        const latencyMs = typeof performance !== 'undefined' ? Math.max(0, Math.round(performance.now() - startedAt)) : 0;
        const matchedCounties = res.place?.counties ?? [];
        const itemId =
          matchedCounties.length === 1
            ? `${matchedCounties[0]!.stateAbbr.toLowerCase()}/${matchedCounties[0]!.fips}`
            : res.place?.stateAbbr
              ? res.place.stateAbbr.toLowerCase()
              : '';
        trackSearch({
          surface: 'places_zip',
          route_template: '/places/zip',
          query_norm: zipPrefix,
          item_id: itemId,
          engine_path: 'zip-lookup',
          result_count: matchedCounties.length,
          latency_ms: latencyMs,
          status: matchedCounties.length === 0 ? 'zero' : 'ok',
        });
        setFound(res);
      },
      (msg) => {
        const latencyMs = typeof performance !== 'undefined' ? Math.max(0, Math.round(performance.now() - startedAt)) : 0;
        trackSearch({
          surface: 'places_zip',
          route_template: '/places/zip',
          query_norm: zipPrefix,
          engine_path: 'zip-lookup',
          latency_ms: latencyMs,
          status: 'error',
        });
        setError(msg);
      },
    );
  };

  useEffect(() => {
    setInput(code);
    if (initialPlace === undefined || (initialPlace !== null && initialPlace.zip !== zip)) {
      load();
    } else if (zip) {
      setFound({ zip, place: initialPlace });
    }
  }, [code, zip, initialPlace]);

  const place = found && found.zip === zip ? found.place : undefined;
  const counties = place?.counties ?? [];
  const asking = counties.length > 1;
  usePageTitle(zip ? (place === undefined ? null : `ZIP code ${zip}`) : 'Find your ZIP code');

  if (zip && error) return <ErrorState message={error} onRetry={load} />;
  if (zip && place === undefined) return <LoadingState message="Looking up your ZIP code..." />;

  const countyPath = (c: { stateAbbr: string; fips: string }) => `/places/${c.stateAbbr.toLowerCase()}/${c.fips}?zip=${zip}`;
  const districts = new Map<string, { stateAbbr: string; code: string; name: string }>();
  for (const county of counties) {
    for (const district of county.districts) {
      districts.set(`${county.stateAbbr}-${district.code}`, { ...district, stateAbbr: county.stateAbbr });
    }
  }
  const allDistricts = [...districts.values()];
  const primaryDistrict = allDistricts[0];
  const splitDistricts = allDistricts.length > 1;
  if (counties.length === 1 && !splitDistricts) return <Navigate to={countyPath(counties[0]!)} replace />;

  const heading = asking
    ? 'Which county do you live in?'
    : splitDistricts
      ? 'Which district covers your address?'
      : place
        ? `We have no election records for ${zip}`
        : zip
          ? `We don't know the ZIP code ${zip}`
          : 'What is your ZIP code?';

  return (
    <div className="py-10 sm:py-12">
      <div className="dd-container space-y-8">
        <div>
          <nav aria-label="Breadcrumb" className="text-[13px] font-mono-data text-[var(--ink-muted)] mb-4 flex flex-wrap gap-2">
            <Link to="/places" className="text-[var(--blue)] underline underline-offset-2">
              Places
            </Link>
            <span aria-hidden="true">/</span>
            <span>{zip ? `ZIP code ${zip}` : 'ZIP code'}</span>
          </nav>
          {place?.city && (
            <p className="eyebrow m-0 mb-2">
              ZIP code {zip} · {place.city}, {place.stateAbbr}
            </p>
          )}
          <h1 className="font-serif text-[clamp(30px,4vw,42px)] font-semibold m-0">{heading}</h1>
          <p className="text-[17px] text-[var(--ink-soft)] mt-3 mb-0 max-w-[66ch]">
            {asking
              ? `${zip} crosses county lines, and our records are kept by county. Pick yours to see everything we have for it.`
              : splitDistricts
                ? `See local election records for ${counties[0]!.name} or choose a district below.`
                : place
                  ? 'This ZIP code is in a place our sources do not cover.'
                  : zip
                    ? 'Check the number, or search for your county by name. Some ZIP codes belong to one building or the military, and those are not on our list.'
                    : 'We use it to find your county, and we show you everything we have for that county.'}
          </p>
        </div>

        {(asking || splitDistricts) && (
          <div className="max-w-2xl">
            <ul className="list-none m-0 p-0 border-b border-[var(--line-strong)]">
              {counties.map((c) => (
                <li key={c.fips}>
                  <Link to={countyPath(c)} className="dd-row-link flex items-center justify-between gap-4 px-1 py-3.5">
                    <span>
                      <span className="block font-serif text-[21px] leading-snug font-semibold">
                        {c.name}, {c.stateAbbr}
                      </span>
                      <span className="block text-[15px] text-[var(--ink-soft)]">
                        {roughShare(c.share)} of the addresses in {zip}
                      </span>
                    </span>
                    <span aria-hidden="true">→</span>
                  </Link>
                </li>
              ))}
            </ul>
            <p className="text-[15px] text-[var(--ink-soft)] mt-4 mb-0">
              Not sure?{' '}
              <a
                href="https://geocoding.geo.census.gov/geocoder/geographies/address?form"
                className="text-[var(--blue)] underline"
              >
                Look up your street address with the Census Bureau
              </a>
              .
            </p>
            <p className="text-[13px] text-[var(--ink-muted)] mt-3 mb-0">
              Source: U.S. Department of Housing and Urban Development. Shares count home addresses, or all
              addresses where a ZIP code has no homes.
            </p>
          </div>
        )}

        {place && primaryDistrict && (
          <div className="space-y-4">
            {splitDistricts && (
              <div
                className="dd-card p-4 text-[14px] text-[var(--ink-soft)] space-y-2"
                data-testid="split-zip-districts-note"
              >
                <p className="m-0 font-semibold text-[var(--ink)]">
                  ZIP {zip} crosses {allDistricts.length} congressional districts
                </p>
                <p className="m-0">
                  Use your street address to find the district you live in.
                </p>
                <div className="flex flex-wrap gap-3">
                  {allDistricts.map((d) => (
                    <Link
                      key={`${d.stateAbbr}-${d.code}`}
                      to={districtPath(d.stateAbbr, d.code)}
                      className="inline-flex items-center min-h-[44px] font-medium text-[var(--blue)] underline"
                    >
                      See {d.name} ({d.stateAbbr}-{d.code})
                    </Link>
                  ))}
                </div>
              </div>
            )}
            <CountyBroadsheet
              stateAbbr={primaryDistrict.stateAbbr}
              stateName={STATE_NAME_BY_ABBR.get(primaryDistrict.stateAbbr) ?? primaryDistrict.stateAbbr}
              districtCode={primaryDistrict.code}
              districtName={primaryDistrict.name}
              congress={MATCHED_CONGRESS}
              year={SURVEY_ITEM_YEAR}
              postal={{ zip: place.zip, districts: allDistricts }}
              hasSplitCounties={false}
              localMetrics={[
                ...(place.mail
                  ? [
                      {
                        key: 'mail_hub',
                        label: 'Regional mail plant',
                        formattedValue: `${place.mail.city}, ${place.mail.stateAbbr}`,
                        formattedRange:
                          place.mail.miles !== null
                            ? `${Math.round(place.mail.miles)} miles${place.mail.miles > 50 ? ' (a long trip: over 50)' : ''}`
                            : null,
                      },
                    ]
                  : []),
                ...(place.electionMail
                  ? [
                      {
                        key: 'election_mail_ontime',
                        label: `Weekly election mail on time for ZIP codes starting with ${place.zip.slice(0, 3)}`,
                        formattedValue: `${place.electionMail.lowPct.toFixed(1)}% to ${place.electionMail.highPct.toFixed(1)}%`,
                        formattedRange: `${place.electionMail.weeks} weeks (${place.electionMail.from} to ${place.electionMail.to})`,
                      },
                    ]
                  : []),
              ]}
              ballotSlot={
                <div className="space-y-1.5 text-[14px]">
                  <p className="font-semibold text-[var(--ink)] m-0">
                    Mail distance and ballot deadlines
                  </p>
                  <p className="text-[var(--ink-soft)] m-0">
                    {place.mail && place.mail.miles !== null && place.mail.miles > 50
                      ? `Mail from ZIP ${zip} travels about ${Math.round(place.mail.miles)} miles to ${place.mail.city}, ${place.mail.stateAbbr}. A trip of more than 50 miles leaves less time before a ballot deadline.`
                      : 'See how the distance to a mail plant and the ballot deadline go together with rejected ballots.'}
                  </p>
                  <Link
                    to="/topics/mail-voting"
                    className="inline-flex items-center min-h-[44px] font-semibold text-[var(--blue)] underline"
                  >
                    Read the mail voting analysis <span aria-hidden="true">→</span>
                  </Link>
                </div>
              }
            />
          </div>
        )}

        {!asking && !splitDistricts && (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              if (input.trim()) navigate(searchAddress(input));
            }}
            role="search"
            className="flex flex-wrap sm:flex-nowrap gap-2.5 max-w-xl"
          >
            <label htmlFor="zip-input" className="sr-only">
              ZIP code or county name
            </label>
            <input
              id="zip-input"
              type="search"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder="ZIP or county"
              className="dd-input flex-1 min-w-[200px]"
            />
            <button type="submit" className="dd-btn dd-btn-primary">
              Find my county
            </button>
          </form>
        )}

        {zip && place === null && (
          <p className="text-[15px] m-0">
            <Link to={`/search?q=${zip}`} className="text-[var(--blue)] underline">
              Search the site for “{zip}” instead
            </Link>
          </p>
        )}
      </div>
    </div>
  );
}
