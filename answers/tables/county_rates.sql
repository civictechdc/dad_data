-- County rates, added up from offices that reported both counts. A share is dropped when offices
-- with impossible counts hold 20% of the county's voters, or when those without both counts hold more
-- than a tenth. `is_partial` marks a county where the rate had to leave an office out, and `has_unsure_office`
-- one where an office's mail counts contradict each other, so that the county's totals hold them.
WITH checked AS (
  SELECT *, (whole > 0 AND part >= 0 AND (is_ratio OR part <= whole)) IS TRUE AND NOT is_unsure AS usable,
         (whole >= 0 AND part > whole AND (whole = 0 OR NOT is_ratio)) IS TRUE OR is_unsure AS impossible,
         -- An office without either count left them empty, which the county's totals say, or its answers are marked as wrong.
         (part IS NULL) <> (whole IS NULL) OR part IS NULL AND has_wrong_answer AS left_out
  FROM county_rate_rows
), added AS (
  SELECT "Year", "State_Abbr", county_fips_2022, topic, rate, is_ratio, sum(unit_offices) AS offices,
         sum(part) FILTER (WHERE usable) AS part, sum(whole) FILTER (WHERE usable) AS whole,
         bool_or(usable) AS any_usable, bool_or(impossible) AS any_impossible, bool_or(left_out) AS any_left_out,
         bool_or(is_unsure) AS has_unsure_office,
         bool_or(has_mail_overage AND usable) AS has_any_mail_overage,
         CASE WHEN sum(weight(voters)) > 0 THEN sum(weight(voters)) FILTER (WHERE impossible) / sum(weight(voters))
              ELSE CAST(sum(unit_offices) FILTER (WHERE impossible) AS DOUBLE) / sum(unit_offices) END AS impossible_share,
         few_answered(sum(weight(voters)) FILTER (WHERE part IS NOT NULL AND whole IS NOT NULL), sum(weight(voters))) AS too_few
  FROM checked
  GROUP BY "Year", "State_Abbr", county_fips_2022, topic, rate, is_ratio
), kept AS (
  SELECT *, offices > 1 AND (too_few OR NOT is_ratio AND (impossible_share >= 0.20) IS TRUE) AS hidden FROM added
)
SELECT "Year", "State_Abbr", county_fips_2022, topic, rate,
       unless(hidden, part) AS part, unless(hidden, whole) AS whole, unless(hidden, part / whole) AS value,
       offices > 1 AND (any_impossible AND (any_usable OR NOT is_ratio) OR any_left_out AND any_usable) AS is_partial,
       has_unsure_office, has_any_mail_overage
FROM kept
