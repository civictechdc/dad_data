-- Each office in the survey with its place and county. `regist_tot_jump_flag` compares the place's registered voters with the
-- survey two years before.
WITH voters AS (
  SELECT p.place_id, o."Year", sum(a.answer) AS voters
  FROM survey_final_answers a
  JOIN survey_offices o ON o.line = a.line
  JOIN survey_place_codes p ON p.eavs_row_id = o.eavs_row_id
  WHERE a.question = 'regist_tot' AND a.answer >= 0
  GROUP BY p.place_id, o."Year"
), jumps AS (
  SELECT now.place_id, now."Year"
  FROM voters now
  JOIN voters before ON before.place_id = now.place_id AND before."Year" = now."Year" - 2
  WHERE before.voters >= 100 AND abs(now.voters - before.voters) * 100 > before.voters * 15
)
SELECT o.eavs_row_id, p.place_id AS canonical_geo_id, o."Year", o."State_Abbr", o."FIPSCode", o."Jurisdiction_Name", p.county_fips_2020, p.county_fips_2022,
       p.geo_resolution, j.place_id IS NOT NULL AS regist_tot_jump_flag
FROM survey_offices o
JOIN survey_place_codes p ON p.eavs_row_id = o.eavs_row_id
LEFT JOIN jumps j ON j.place_id = p.place_id AND j."Year" = o."Year"
