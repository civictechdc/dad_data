-- One row per county and year: survey totals, and how the county was put together. `partly` names
-- the questions that only some of the county's offices answered, or every question where a city that
-- crosses the county line puts the total out. A total is empty when offices with more than a tenth of
-- the county's voters gave no answer, such as Cook County's removals from Chicago alone.
WITH dropped AS (
  SELECT "Year", "State_Abbr",
         CASE WHEN sum(weight(regist_tot)) > 0
              THEN coalesce(sum(weight(regist_tot)) FILTER (WHERE county_fips_2022 IS NULL), 0.0) / sum(weight(regist_tot))
              ELSE CAST(count(*) FILTER (WHERE county_fips_2022 IS NULL) AS DOUBLE) / count(*) END AS share
  FROM jurisdictions
  GROUP BY "Year", "State_Abbr"
), counties AS (
  SELECT "Year", "State_Abbr", r.county_fips_2022,
         CASE WHEN count(DISTINCT county_fips_2020) = 1 THEN min(county_fips_2020) END AS only_2020,
         count(*) AS offices,
         CASE WHEN bool_or(geo_resolution = 'municipal_board') THEN 'county_and_board'
              WHEN bool_and(geo_resolution IN ('municipality_single_county', 'multi_county', 'municipality')) THEN 'municipality'
              WHEN bool_or(geo_resolution = 'municipality_single_county') AND bool_or(geo_resolution = 'county') THEN 'county_and_board'
              WHEN count(geo_resolution) = 0 AND bool_and(has_town_code)
                   AND "State_Abbr" IN ('CT', 'MA', 'ME', 'NH', 'RI', 'VT', 'WI') THEN 'municipality'
              ELSE 'county' END AS grain,
         bool_or(any_error) AS any_error,
         -- Rows with a known registration error are left out of registration rates. Their share of the
         -- county uses the numbers as filed, even when those are left out of the total.
         CASE WHEN sum(weight(regist_tot_filed)) > 0
              THEN coalesce(sum(weight(regist_tot_filed)) FILTER (WHERE registration_error), 0.0) / sum(weight(regist_tot_filed))
              ELSE CAST(count(*) FILTER (WHERE registration_error) AS DOUBLE) / count(*) END AS excluded_share,
         make_array({each number in timeseries: CASE WHEN partly_reported(count($c) FILTER (WHERE regexp_like('$c', wrong_answer) IS NOT TRUE), count(*)) OR bool_or(o.county_fips_2022 IS NOT NULL) THEN '$c' END}) AS partly,
         -- Rejected provisional ballots and the ones they are a share of, from the same clean offices.
         -- Exempts verified intra-county row swaps (`local_swaps`); withholds if missing/blanked offices are material.
         unless(
           few_answered(sum(voters) FILTER (WHERE prov_outcomes IS NOT NULL), sum(voters))
           OR material_blank(
                sum(raw_prov_outcomes) FILTER (WHERE prov_blanked AND raw_prov_outcomes IS NOT NULL),
                sum(raw_prov_outcomes),
                sum(voters) FILTER (WHERE prov_blanked AND raw_prov_outcomes IS NOT NULL),
                sum(voters)),
           sum(prov_outcomes)
         ) AS prov_outcomes,
         unless(
           few_answered(sum(voters) FILTER (WHERE prov_outcomes IS NOT NULL), sum(voters))
           OR material_blank(
                sum(raw_prov_outcomes) FILTER (WHERE prov_blanked AND raw_prov_outcomes IS NOT NULL),
                sum(raw_prov_outcomes),
                sum(voters) FILTER (WHERE prov_blanked AND raw_prov_outcomes IS NOT NULL),
                sum(voters)),
           sum(clean_prov_rej) FILTER (WHERE prov_outcomes IS NOT NULL)
         ) AS prov_outcomes_rejected,
         {each number in timeseries: unless(
           few_answered(sum(voters) FILTER (WHERE regexp_like('$c', wrong_answer) IS NOT TRUE AND $c IS NOT NULL), sum(voters))
           OR material_blank(
                sum($c) FILTER (WHERE regexp_like('$c', wrong_answer) AND $c IS NOT NULL),
                sum($c),
                sum(voters) FILTER (WHERE regexp_like('$c', wrong_answer) AND $c IS NOT NULL),
                sum(voters)),
           sum($c) FILTER (WHERE regexp_like('$c', wrong_answer) IS NOT TRUE)
         ) AS eavs_$c}
  FROM (
    SELECT *,
           provisional_outcomes(
             unless(regexp_like('prov_tot', wrong_answer), prov_tot),
             unless(regexp_like('prov_countfull', wrong_answer), prov_countfull),
             unless(regexp_like('prov_countpart', wrong_answer), prov_countpart),
             unless(regexp_like('prov_rej', wrong_answer), prov_rej),
             unless(regexp_like('prov_oth', wrong_answer), prov_oth)
           ) AS prov_outcomes,
           provisional_outcomes(prov_tot, prov_countfull, prov_countpart, prov_rej, prov_oth) AS raw_prov_outcomes,
           unless(regexp_like('prov_rej', wrong_answer), prov_rej) AS clean_prov_rej,
           (regexp_like('prov_tot', wrong_answer) OR regexp_like('prov_countfull', wrong_answer)
            OR regexp_like('prov_countpart', wrong_answer) OR regexp_like('prov_rej', wrong_answer)
            OR regexp_like('prov_oth', wrong_answer)) IS TRUE AS prov_blanked
    FROM county_rows
  ) r
  LEFT JOIN (SELECT DISTINCT county_fips_2022 FROM split_cities WHERE total_is_off) o ON o.county_fips_2022 = r.county_fips_2022
  GROUP BY "Year", "State_Abbr", r.county_fips_2022
)
SELECT c.* EXCEPT (only_2020, offices, grain, any_error),
       -- A partial year's reporting towns cannot establish a region's sole legacy county.
       CASE WHEN c."State_Abbr" = 'CT' THEN ct.county_fips_2020
            WHEN c.only_2020 = '46113' THEN '46102'
            ELSE coalesce(c.only_2020, c.county_fips_2022) END AS county_fips_2020,
       c.offices AS eavs_jurisdiction_count,
       d.share AS dropped_muni_voter_share,
       c.any_error OR e.any_error IS TRUE OR s.any_error IS TRUE AS has_upstream_errata_flag,
       c.grain AS geo_reporting_grain,
       c.grain = 'municipality' AS is_statistical_county_rollup
FROM counties c
LEFT JOIN ct_county_shares ct ON ct.county_fips_2022 = c.county_fips_2022 AND ct.counties = 1
JOIN dropped d ON d."Year" = c."Year" AND d."State_Abbr" = c."State_Abbr"
LEFT JOIN county_errors e
  ON e."Year" = c."Year" AND e."State_Abbr" = c."State_Abbr" AND e.county_fips_2022 = c.county_fips_2022
LEFT JOIN state_errors s ON s."Year" = c."Year" AND s."State_Abbr" = c."State_Abbr"
