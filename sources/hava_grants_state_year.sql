SELECT
  "Year",
  "State_Abbr",
  count(*) AS award_count,
  sum(award_amount) AS total_award_amount,
  count(*) FILTER (WHERE program_number = '90.401') AS hava_90_401_award_count,
  coalesce(sum(award_amount) FILTER (WHERE program_number = '90.401'), 0) AS hava_90_401_amount,
  count(*) FILTER (WHERE program_number = '90.404') AS hava_90_404_award_count,
  coalesce(sum(award_amount) FILTER (WHERE program_number = '90.404'), 0) AS hava_90_404_amount,
  count(*) FILTER (WHERE for_pandemic) AS covid_cares_award_count,
  coalesce(sum(award_amount) FILTER (WHERE for_pandemic), 0) AS covid_cares_amount
FROM hava_awards
WHERE "Year" IS NOT NULL
GROUP BY "Year", "State_Abbr"
