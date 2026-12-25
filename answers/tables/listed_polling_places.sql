-- Polling places and precincts of each office that runs elections, 2012 to 2020, in the Center for
-- Public Integrity's list. Some states give one building several ZIP codes, so ZIP codes don't count. The places
-- have no count where over a fifth of the rows don't name one, as in "any vote center".
-- Lists without precincts have no number of them.
SELECT "Year", "State_Abbr", upper(jurisdiction_name) AS jurisdiction_name,
       CASE WHEN count(*) FILTER (WHERE place_status = 'not named') <= 0.2 * count(*)
            THEN count(DISTINCT upper(concat_ws('|', coalesce(facility_name, ''), coalesce(facility_street_address, '')))) FILTER (WHERE place_status = 'named') END AS distinct_site_count,
       nullif(count(DISTINCT upper(coalesce(precinct_id, precinct_name))), 0) AS distinct_precinct_count
FROM publici_sites
GROUP BY "Year", "State_Abbr", upper(jurisdiction_name)
