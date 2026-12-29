-- How many offices of each state gave a number for each question, and what the others gave instead.
WITH offices AS (
  SELECT "Year", "State_Abbr", count(*) AS total_jurisdictions FROM survey_offices GROUP BY "Year", "State_Abbr"
), questions AS (
  SELECT DISTINCT question AS variable FROM survey_final_answers
), given AS (
  SELECT o."Year", o."State_Abbr", a.question AS variable, count(*) AS answers,
         count(*) FILTER (WHERE a.answer >= 0) AS reported,
         count(*) FILTER (WHERE a.answer IN (-99, -99999)) AS not_available,
         count(*) FILTER (WHERE a.answer = -88) AS not_applicable,
         count(*) FILTER (WHERE a.answer = -77) AS valid_skip,
         count(*) FILTER (WHERE a.answer = -66) AS not_asked
  FROM survey_final_answers a
  JOIN survey_offices o ON o.line = a.line
  GROUP BY o."Year", o."State_Abbr", a.question
), counted AS (
  SELECT o."Year", o."State_Abbr", q.variable, o.total_jurisdictions, coalesce(g.answers, 0) AS answers, coalesce(g.reported, 0) AS reported,
         coalesce(g.not_available, 0) AS not_available, coalesce(g.not_applicable, 0) AS not_applicable,
         coalesce(g.valid_skip, 0) AS valid_skip, coalesce(g.not_asked, 0) AS not_asked
  FROM offices o
  CROSS JOIN questions q
  LEFT JOIN given g ON g."Year" = o."Year" AND g."State_Abbr" = o."State_Abbr" AND g.variable = q.variable
)
SELECT *, answers - reported - not_available - not_applicable - valid_skip - not_asked AS negative_anomaly, total_jurisdictions - answers AS blank
FROM counted
