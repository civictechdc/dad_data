-- Survey rows for adding up a county, without the numbers that would make its total wrong.
SELECT j.eavs_row_id, j."Year", j."State_Abbr", j.county_fips_2022, nullif(trim(j.county_fips_2020), '') AS county_fips_2020,
       code(j.geo_resolution) AS geo_resolution,
       length(j."FIPSCode") = 10 AND right(j."FIPSCode", 5) <> '00000' AS has_town_code,
       t.any_error IS TRUE AS any_error,
       t.registration_error IS TRUE AS registration_error, j.regist_tot_jump_flag, j.regist_tot_filed,
       j.voters, j.workers_are_minimum, j.wrong_answer, j.local_swap_id,
       {each number in timeseries: unless(j.$c < 0 OR regexp_like('$c', j.wrong_county), j.$c) AS $c}
FROM (
  -- Measure the excluded share against filed registration. Ballots remain valid.
  SELECT * REPLACE (unless(registration_conflict, regist_tot) AS regist_tot,
                    unless(registration_conflict, regist_actv) AS regist_actv),
         unless(regist_tot < 0, regist_tot) AS regist_tot_filed
  FROM jurisdictions
) j
LEFT JOIN office_errors t ON t."Year" = j."Year" AND t."State_Abbr" = j."State_Abbr"
  AND t.canonical_geo_id = coalesce(j.canonical_geo_id, j."FIPSCode")
WHERE j.county_fips_2022 IS NOT NULL
