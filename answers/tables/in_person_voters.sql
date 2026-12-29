-- Voters who voted in person and poll workers, by county. A missing early or Election Day count is taken
-- as none only when the office said the question doesn't apply to it. `matched_voters` and `workers` come
-- from the same offices, the ones that gave both numbers. `has_wrong_answer` says that one of them is marked as wrong.
WITH offices AS (
  SELECT r."Year", r."State_Abbr", r.county_fips_2022, r.pworker_tot AS workers,
         coalesce(r.turnout_ed, CASE WHEN s.turnout_ed IN (-88, -77) THEN 0.0 END) +
         coalesce(r.turnout_ev, CASE WHEN s.turnout_ev IN (-88, -77) THEN 0.0 END) AS voters,
         regexp_like('pworker_tot', wrong_answer) OR regexp_like('turnout_ed', wrong_answer) OR regexp_like('turnout_ev', wrong_answer) AS has_wrong_answer
  FROM county_unmarked_rows r
  LEFT JOIN timeseries_codes s ON s.eavs_row_id = r.eavs_row_id
)
SELECT "Year", "State_Abbr", county_fips_2022, sum(voters) AS voters,
       sum(voters) FILTER (WHERE workers IS NOT NULL) AS matched_voters,
       sum(workers) FILTER (WHERE voters IS NOT NULL) AS workers, bool_or(has_wrong_answer) AS has_wrong_answer
FROM offices
GROUP BY "Year", "State_Abbr", county_fips_2022
HAVING sum(voters) > 0
