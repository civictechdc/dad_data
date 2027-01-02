-- Answers that the survey's own form filled in with "not available" (-99/-99999), because another office gives the
-- numbers, such as Maui County for Kalawao County or Maine's UOCAVA-ME row for Maine's towns. Nobody left these out,
-- so the scorecards count them as questions that don't apply.
-- When a state has both a statewide `filled_in` rule (empty `places`) and a separate office rule naming a specific
-- `FIPSCode` (e.g. Maine's `UOCAVA-ME` row, FIPSCode `'23'`), the statewide rule excludes those named offices so their
-- own genuine "not available" answers are never excused (EAC 2024 Report Ch. 5 p. 270 Table 6: "except UOCAVA-ME").
WITH filled_in AS (
  SELECT state_abbr, nullif(trim(places), '') AS listed_places,
         '^(' || replace(replace(affected_columns, '*', '.*'), ';', '|') || ')$' AS questions,
         CAST(unnest(string_to_array(years, ';')) AS BIGINT) AS "Year"
  FROM upstream_errata
  WHERE array_has(string_to_array(marks, ';'), 'filled_in')
), own_offices AS (
  SELECT DISTINCT "Year", state_abbr, place
  FROM (
    SELECT "Year", state_abbr, trim(unnest(string_to_array(listed_places, ';'))) AS place
    FROM filled_in
    WHERE listed_places IS NOT NULL
  ) u
  WHERE place <> ''
), offices AS (
  SELECT c.*, f.questions
  FROM filled_in f
  JOIN timeseries_codes c ON c."Year" = f."Year" AND c."State_Abbr" = f.state_abbr
  LEFT JOIN own_offices x ON x."Year" = c."Year" AND x.state_abbr = c."State_Abbr" AND x.place = c."FIPSCode"
  WHERE (f.listed_places IS NOT NULL AND array_has(string_to_array(f.listed_places, ';'), c."FIPSCode"))
     OR (f.listed_places IS NULL AND x.place IS NULL)
), names AS (
  SELECT make_array({each number in timeseries: '$c'}, {each number in timeseries_details: '$c'}, {each number in timeseries_other_answers: '$c'}) AS variables
), answers AS (
  SELECT o.eavs_row_id, o."Year", o."State_Abbr", o.questions, unnest(n.variables) AS variable,
         unnest(make_array({each number in timeseries: o.$c}, {each number in timeseries_details: o.$c}, {each number in timeseries_other_answers: o.$c})) AS code
  FROM offices o
  CROSS JOIN names n
)
SELECT DISTINCT eavs_row_id, "Year", "State_Abbr", variable
FROM answers
WHERE code IN (-99, -99999) AND regexp_like(variable, questions)
