-- Money by the year it was added, not by the year its grant started: one grant gets money for years.
-- Money sent back isn't taken off, since it can come back years after it was given.
WITH added AS (SELECT * FROM hava_payments WHERE amount > 0)
SELECT
  "Year",
  "State_Abbr",
  count(DISTINCT award_id) AS award_count,
  sum(amount) AS total_award_amount,
  count(DISTINCT award_id) FILTER (WHERE program_number = '90.401') AS hava_90_401_award_count,
  coalesce(sum(amount) FILTER (WHERE program_number = '90.401'), 0) AS hava_90_401_amount,
  count(DISTINCT award_id) FILTER (WHERE program_number = '90.404') AS hava_90_404_award_count,
  coalesce(sum(amount) FILTER (WHERE program_number = '90.404'), 0) AS hava_90_404_amount,
  count(DISTINCT award_id) FILTER (WHERE for_pandemic) AS covid_cares_award_count,
  coalesce(sum(amount) FILTER (WHERE for_pandemic), 0) AS covid_cares_amount
FROM added
GROUP BY "Year", "State_Abbr"
