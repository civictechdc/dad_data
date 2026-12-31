-- Known errors and impossible answers that affect a whole state in one year.
WITH known AS (
  SELECT "Year", "State_Abbr",
         bool_or(array_has(marks, 'error')) AS any_error,
         bool_or(array_has(marks, 'turnout')) AS turnout_error,
         bool_or(array_has(marks, 'blanks_in_other')) AS blanks_in_other,
         bool_or(array_has(marks, 'mail')) AS mail_swap,
         bool_or(array_has(marks, 'pollworkers')) AS pollworker_swap,
         bool_or(array_has(marks, 'pollworker_minimum')) AS pollworker_floor
  FROM known_errors
  WHERE is_statewide
  GROUP BY "Year", "State_Abbr"
), state_blanked AS (
  -- Explicit state-total turnout blanks in corrections.csv (e.g., 2024 AZ/MO) also flag the state-year
  -- even when upstream_errata.csv scopes the root cause to jurisdiction or multi_jurisdiction.
  SELECT "Year", "State_Abbr",
         true AS any_error,
         true AS turnout_error
  FROM corrections
  WHERE action = 'blank' AND level = 'state_total' AND columns IS NOT NULL
    AND regexp_like('turnout_tot', '^(' || replace(replace(columns, '*', '.*'), ';', '|') || ')$')
  GROUP BY "Year", "State_Abbr"
), detected AS (
  SELECT "Year", "State_Abbr",
         bool_or(workers_are_minimum) AS pollworker_floor,
         -- The number of polling places was entered as the number of voters.
         count(*) FILTER (WHERE pollplace_ed_tot > 0 AND turnout_ed = pollplace_ed_tot
                            AND turnout_tot > 10 * turnout_ed) >= 10 AS pollplaces_as_turnout,
         -- Nearly every office answered zero, which means the question went unanswered.
         mostly_zero(count(mail_rej_tot), avg(CAST(mail_rej_tot = 0 AS INT)), max(mail_ret)) AS zero_mail_rejections,
         mostly_zero(count(remov_tot), avg(CAST(remov_tot = 0 AS INT)), max(regist_tot)) AS zero_removals,
         mostly_zero(count(confnotc_tot), avg(CAST(confnotc_tot = 0 AS INT)), max(regist_tot)) AS zero_notices,
         mostly_zero(count(pworker_tot), avg(CAST(pworker_tot = 0 AS INT)), max(turnout_tot)) AS zero_pollworkers
  FROM county_rows
  GROUP BY "Year", "State_Abbr"
)
SELECT coalesce(k."Year", b."Year", d."Year") AS "Year",
       coalesce(k."State_Abbr", b."State_Abbr", d."State_Abbr") AS "State_Abbr",
       k.any_error IS TRUE OR b.any_error IS TRUE AS any_error,
       k.turnout_error IS TRUE OR b.turnout_error IS TRUE AS turnout_error,
       k.blanks_in_other IS TRUE AS blanks_in_other,
       k.mail_swap IS TRUE AS mail_swap,
       k.pollworker_floor IS TRUE OR d.pollworker_floor IS TRUE AS pollworker_floor,
       k.pollworker_swap IS TRUE OR d.pollplaces_as_turnout IS TRUE AS pollworker_swap,
       d.zero_mail_rejections IS TRUE AS zero_mail_rejections,
       d.zero_removals IS TRUE AS zero_removals,
       d.zero_notices IS TRUE AS zero_notices,
       d.zero_pollworkers IS TRUE AS zero_pollworkers
FROM known k
FULL JOIN state_blanked b ON b."Year" = k."Year" AND b."State_Abbr" = k."State_Abbr"
FULL JOIN detected d ON d."Year" = coalesce(k."Year", b."Year")
                    AND d."State_Abbr" = coalesce(k."State_Abbr", b."State_Abbr")
