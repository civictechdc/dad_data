-- The answers that the government's file has on the wrong office's row, or as a 0 in 2006 where the office gave none, and
-- what each of them should be. Later steps start from what the earlier ones made.
WITH moved AS (
  SELECT m.line, m.question, m.source_line, f.number
  FROM survey_moved_answers m
  LEFT JOIN survey_filed f ON f.line = m.source_line AND f.question = m.question
), sums AS (
  SELECT "Year", "State_Abbr", total, unnest(string_to_array(parts, ';')) AS pattern FROM survey_added_up_again
), parts AS (
  -- `mail_rej_*` names every question that starts with it. One with a `-` in front is taken away.
  SELECT s."Year", s."State_Abbr", s.total, q.question, CASE WHEN starts_with(s.pattern, '-') THEN -1 ELSE 1 END AS sign
  FROM sums s
  JOIN (SELECT DISTINCT question FROM survey_filed) q
    ON q.question <> s.total AND regexp_like(q.question, concat('^', replace(ltrim(s.pattern, '-'), '*', '.*'), '$'))
), summed AS (
  -- What the parts add up to on each row, in the file and after the moves. A sum with a lost part has no number.
  SELECT o.line, p.total, sum(p.sign * greatest(f.number, 0)) AS filed_sum,
         CASE WHEN count(*) FILTER (WHERE m.line IS NOT NULL AND m.source_line IS NULL) = 0
              THEN sum(p.sign * greatest(CASE WHEN m.line IS NULL THEN f.number ELSE m.number END, 0)) END AS right_sum
  FROM parts p
  JOIN survey_offices o ON o."Year" = p."Year" AND o."State_Abbr" = p."State_Abbr"
  LEFT JOIN survey_filed f ON f.line = o.line AND f.question = p.question
  LEFT JOIN moved m ON m.line = o.line AND m.question = p.question
  GROUP BY o.line, p.total
), mixed AS (
  -- A total that was the sum of its parts on the row it came from, and isn't on its own.
  SELECT h.line, h.total AS question, h.right_sum
  FROM summed h
  LEFT JOIN survey_filed f ON f.line = h.line AND f.question = h.total
  LEFT JOIN moved m ON m.line = h.line AND m.question = h.total
  JOIN summed s ON s.line = coalesce(m.source_line, h.line) AND s.total = h.total
  WHERE CASE WHEN m.line IS NULL THEN f.number ELSE m.number END >= 0
    AND CASE WHEN m.line IS NULL THEN f.number ELSE m.number END = s.filed_sum
    AND s.filed_sum IS DISTINCT FROM h.right_sum
), zeros AS (
  -- Whether each office gave a 0 in 2006. `*` is every office of the state without a number.
  SELECT o.line, z.question,
         coalesce(bool_or(z."State_Abbr" = o."State_Abbr" AND (z.counties = '*' OR (right(o."FIPSCode", 5) = '00000' AND array_has(string_to_array(z.counties, ' '), substr(o."FIPSCode", 3, 3))))), false) AS filed_zero
  FROM survey_zeros_2006 z
  JOIN survey_offices o ON o."Year" = 2006
  GROUP BY o.line, z.question
), swapped AS (
  SELECT z.line, z.question, z.filed_zero, CASE WHEN m.line IS NULL THEN f.number ELSE m.number END AS now
  FROM zeros z
  LEFT JOIN survey_filed f ON f.line = z.line AND f.question = z.question
  LEFT JOIN moved m ON m.line = z.line AND m.question = z.question
), steps AS (
  SELECT line, question, number, source_line, 'other_row' AS reason, 1 AS step FROM moved
  UNION ALL
  SELECT line, question, right_sum, NULL, 'added_up_again', 2 FROM mixed
  UNION ALL
  SELECT line, question, CASE WHEN now = 0 THEN NULL ELSE 0 END, NULL, 'zero_2006', 3 FROM swapped WHERE now = 0 OR (filed_zero AND coalesce(now, -1) < 0)
), last AS (
  SELECT *, row_number() OVER (PARTITION BY line, question ORDER BY step DESC) AS nth FROM steps
)
SELECT l.question, l.line, f.number AS filed_number, l.number, l.reason, l.source_line
FROM last l
LEFT JOIN survey_filed f ON f.line = l.line AND f.question = l.question
WHERE l.nth = 1
  AND (l.number IS DISTINCT FROM f.number OR (l.reason = 'added_up_again' AND l.number IS NULL))
