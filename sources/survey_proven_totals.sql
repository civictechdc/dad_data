-- Totals below one of their parts that the office's other answers prove right: what came back less what was counted,
-- or the other parts together, give exactly the total. Then the part is wrong, and a correction may not name the total,
-- unless all parts together fit the office's other years far better: then the total may leave a kind out.
WITH answers AS (
  SELECT eavs_row_id, max(CASE WHEN question = 'mail_ret' THEN number END) AS mail_returned, max(CASE WHEN question = 'mail_count' THEN number END) AS mail_counted,
    max(CASE WHEN question = 'prov_tot' THEN number END) AS provisional, max(CASE WHEN question = 'prov_countfull' THEN number END) AS provisional_counted,
    max(CASE WHEN question = 'prov_countpart' THEN number END) AS provisional_counted_in_part,
    max(CASE WHEN question = 'count_tot' THEN number END) AS overseas_counted, max(CASE WHEN question = 'rej_tot' THEN number END) AS overseas_rejected
  FROM survey_unmarked_numbers
  WHERE question IN ('mail_ret', 'mail_count', 'prov_tot', 'prov_countfull', 'prov_countpart', 'count_tot', 'rej_tot')
  GROUP BY eavs_row_id
),
lists AS (
  SELECT * FROM (VALUES
    ('mail_rej_tot', '^mail_rej_(late|no|un|miss|mult|death|oth|inelig)'),
    ('prov_rej_tot', '^prov_rej_(no|wrong|id|incomplete|miss|already|oth)'),
    ('confnotc_tot', '^confnotc_(nochange|update|invalid|udeliv|unret|oth[123])$'),
    ('remov_tot', '^remov_(moved|death|convic|novote|incomp|voterreq|duplicate|oth[123])$'),
    ('reg_tot', '^reg_(valid|dup|updt|rej)$'),
    ('retrn_tot', '^retrn_(us|oc)$')
  ) AS list (total, parts)
),
parts AS (
  SELECT total.eavs_row_id, total.question, total.number, max(part.number) AS largest_part, sum(part.number) - max(part.number) AS other_parts
  FROM lists JOIN survey_numbers total ON total.question = lists.total
  JOIN survey_numbers part ON part.eavs_row_id = total.eavs_row_id AND regexp_like(part.question, lists.parts)
  GROUP BY total.eavs_row_id, total.question, total.number
),
sums AS (
  SELECT parts.*, CASE parts.question
      WHEN 'mail_rej_tot' THEN CASE WHEN answers.mail_counted > 0 THEN answers.mail_returned - answers.mail_counted END
      WHEN 'prov_rej_tot' THEN CASE WHEN answers.provisional_counted > 0 THEN answers.provisional - answers.provisional_counted - coalesce(answers.provisional_counted_in_part, 0) END
      WHEN 'retrn_tot' THEN CASE WHEN answers.overseas_counted > 0 THEN answers.overseas_counted + answers.overseas_rejected END
    END AS sum_of_answers
  FROM parts LEFT JOIN answers ON answers.eavs_row_id = parts.eavs_row_id
  -- Where the part is the total and the other parts together, the two have traded places.
  WHERE parts.largest_part > parts.number AND parts.largest_part <> parts.number + parts.other_parts
),
usual AS (
  SELECT sums.eavs_row_id, sums.question, median(other.number) AS usual_number
  FROM sums JOIN survey_unmarked_numbers other ON other.question = sums.question AND other."State_Abbr" = split_part(sums.eavs_row_id, '|', 2)
    AND other.office_code = split_part(sums.eavs_row_id, '|', 3) AND CAST(other."Year" AS VARCHAR) <> split_part(sums.eavs_row_id, '|', 1)
  GROUP BY sums.eavs_row_id, sums.question HAVING count(*) >= 3
)
SELECT sums.eavs_row_id, sums.question, CAST(split_part(sums.eavs_row_id, '|', 1) AS BIGINT) AS "Year", split_part(sums.eavs_row_id, '|', 2) AS "State_Abbr",
  split_part(sums.eavs_row_id, '|', 4) AS office_name, sums.number, sums.largest_part, sums.other_parts, sums.sum_of_answers, usual.usual_number,
  coalesce(abs(ln((sums.number + 1) / (usual.usual_number + 1))) >= 1.1
    AND 2 * abs(ln((sums.largest_part + sums.other_parts + 1) / (usual.usual_number + 1))) < abs(ln((sums.number + 1) / (usual.usual_number + 1))), FALSE) AS other_years_disagree,
  unmarked.eavs_row_id IS NULL AS is_marked,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('proven_total_stays.', sums.question) AND answer."State_Abbr" = split_part(sums.eavs_row_id, '|', 2)
      AND answer.years = split_part(sums.eavs_row_id, '|', 1)
  ) AS answered
FROM sums LEFT JOIN survey_unmarked_numbers unmarked ON unmarked.eavs_row_id = sums.eavs_row_id AND unmarked.question = sums.question
LEFT JOIN usual ON usual.eavs_row_id = sums.eavs_row_id AND usual.question = sums.question
WHERE sums.sum_of_answers = sums.number OR (sums.number > 0 AND sums.other_parts = sums.number)
