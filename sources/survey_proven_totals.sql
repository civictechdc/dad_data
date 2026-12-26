-- Totals below one of their parts that the office's other answers prove right: what came back less what was counted,
-- or the other parts together, give exactly the total. Then the part is wrong, and a correction may not name the total,
-- unless all parts together fit the office's other years far better: then the total may leave a kind out.
-- Three more proofs: all parts but one give exactly the total, so that part is too many; the total is exactly twice its parts,
-- so the total is wrong and the parts are right; and where registered and active voters are the same number although there are
-- inactive ones, the surveys before and after show which of the two that number is. The first needs a second sign, since a total can also leave a real part out: the part
-- repeats another part or the total, another list of parts gives the total too, or the office's other years fit it.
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
    ('reg_tot', '^reg_(valid|prereg|dup|updt|rej|injurischng|outjurischng|oth[123])$'),
    ('retrn_tot', '^retrn_(us|oc)$'),
    ('trans_tot', '^trans_(us|oc|oth)$'),
    ('count_tot', '^count_(us|oc|oth)$'),
    ('reg_tot', '^regtot_'),
    ('reg_valid', '^regnew_'),
    ('reg_dup', '^regdup_'),
    ('reg_rej', '^regrej_'),
    ('turnout_tot', '^turnout_(ed|uocava|mail|prov|ev|allmail|oth)$')
  ) AS list (total, parts)
),
questions AS (
  SELECT lists.total, lists.parts, asked.question
  FROM (SELECT DISTINCT question FROM survey_numbers) AS asked JOIN lists ON regexp_like(asked.question, lists.parts)
),
parts AS (
  SELECT total.eavs_row_id, total.question, total.number, max(part.number) AS largest_part, sum(part.number) - max(part.number) AS other_parts
  FROM questions JOIN survey_numbers part ON part.question = questions.question
  JOIN survey_numbers total ON total.eavs_row_id = part.eavs_row_id AND total.question = questions.total
  -- The sources of the forms are a second list for one total. They only confirm it further down.
  WHERE questions.parts <> '^regtot_'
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
    AND other.office_code = coalesce(nullif(split_part(sums.eavs_row_id, '|', 3), 'NA'), split_part(sums.eavs_row_id, '|', 4)) AND CAST(other."Year" AS VARCHAR) <> split_part(sums.eavs_row_id, '|', 1)
  GROUP BY sums.eavs_row_id, sums.question HAVING count(*) >= 3
),
-- Numbers marked because a total and its parts don't fit, or because registered voters leave out or include the inactive ones. A total that is right in this sum can be marked for another reason.
marked AS (
  SELECT DISTINCT numbers.eavs_row_id, numbers.question
  FROM survey_corrections correction JOIN survey_numbers numbers ON regexp_replace(numbers.eavs_row_id, '[|][0-9]+$', '') = correction.survey_row
  WHERE correction.level = 'row' AND regexp_like(correction.erratum_id, '(ITS_PARTS?|COUNTS_OTHER_VOTERS)$') AND regexp_like(numbers.question, correction.wrong_columns)
),
-- Numbers below 20 can fit by chance.
listed AS (
  SELECT total.eavs_row_id, total.question, questions.parts, total.number, part.question AS part, part.number AS part_number,
    sum(part.number) OVER (PARTITION BY total.eavs_row_id, total.question, questions.parts) AS parts_added,
    marked.eavs_row_id IS NOT NULL AS part_is_marked
  FROM questions JOIN survey_numbers part ON part.question = questions.question
  JOIN survey_numbers total ON total.eavs_row_id = part.eavs_row_id AND total.question = questions.total
  LEFT JOIN marked ON marked.eavs_row_id = part.eavs_row_id AND marked.question = part.question
  WHERE total.number >= 20
),
left_over AS (
  SELECT extra.eavs_row_id, extra.question, max(CASE WHEN extra.part_number = extra.number OR twin.part IS NOT NULL THEN 1 ELSE 0 END) AS is_repeated
  FROM listed extra LEFT JOIN listed twin ON twin.eavs_row_id = extra.eavs_row_id AND twin.question = extra.question AND twin.parts = extra.parts
    AND twin.part <> extra.part AND twin.part_number = extra.part_number
  WHERE extra.parts_added - extra.part_number = extra.number AND extra.part_number >= 10
  GROUP BY extra.eavs_row_id, extra.question
),
by_parts AS (
  SELECT eavs_row_id, question, number, max(part_number) AS largest_part, max(parts_added) AS parts_added,
    max(CASE WHEN parts_added = number THEN 1 ELSE 0 END) = 1 AS adds_up,
    max(CASE WHEN number = 2 * parts_added THEN 1 ELSE 0 END) = 1 AS is_double,
    max(CASE WHEN number = 2 * parts_added AND part_is_marked THEN 1 ELSE 0 END) = 1 AS part_is_marked
  FROM listed GROUP BY eavs_row_id, question, number
),
other_years AS (
  SELECT left_over.eavs_row_id, left_over.question, median(other.number) AS usual_number
  FROM left_over JOIN survey_unmarked_numbers other ON other.question = left_over.question AND other."State_Abbr" = split_part(left_over.eavs_row_id, '|', 2)
    AND other.office_code = coalesce(nullif(split_part(left_over.eavs_row_id, '|', 3), 'NA'), split_part(left_over.eavs_row_id, '|', 4)) AND CAST(other."Year" AS VARCHAR) <> split_part(left_over.eavs_row_id, '|', 1)
  WHERE other.number > 0
  GROUP BY left_over.eavs_row_id, left_over.question HAVING count(*) >= 3
),
registered AS (
  SELECT numbers.eavs_row_id, CAST(split_part(numbers.eavs_row_id, '|', 1) AS BIGINT) AS "Year", split_part(numbers.eavs_row_id, '|', 2) AS "State_Abbr",
    coalesce(nullif(split_part(numbers.eavs_row_id, '|', 3), 'NA'), split_part(numbers.eavs_row_id, '|', 4)) AS office_code,
    max(CASE WHEN numbers.question = 'regist_tot' THEN numbers.number END) AS registered,
    max(CASE WHEN numbers.question = 'regist_actv' THEN numbers.number END) AS active,
    max(CASE WHEN numbers.question = 'regist_inctv' THEN numbers.number END) AS inactive,
    count(CASE WHEN unmarked.eavs_row_id IS NULL THEN 1 END) AS marked_answers
  FROM survey_numbers numbers
  LEFT JOIN survey_unmarked_numbers unmarked ON unmarked.eavs_row_id = numbers.eavs_row_id AND unmarked.question = numbers.question
  WHERE numbers.question IN ('regist_tot', 'regist_actv', 'regist_inctv')
  GROUP BY numbers.eavs_row_id
),
-- What the surveys before and after lead us to expect. Both must tell the two apart, or one of them may have the same mistake.
expected AS (
  SELECT office.eavs_row_id, office.registered AS number, office.inactive, exp(avg(ln(other.registered))) AS registered,
    exp(avg(ln(other.active))) AS active
  FROM registered office
  JOIN registered other ON other."State_Abbr" = office."State_Abbr" AND other.office_code = office.office_code AND abs(other."Year" - office."Year") = 2
  WHERE office.registered = office.active AND office.inactive >= 10 AND office.inactive < office.registered
    AND other.marked_answers = 0 AND other.active > 0 AND other.registered > 1.01 * other.active
  GROUP BY office.eavs_row_id, office.registered, office.inactive HAVING count(*) = 2
),
-- How far both counts are off if the number holds all voters, and if it holds only the active ones.
voters AS (
  SELECT eavs_row_id, number, registered, active,
    abs(ln(number / registered)) + abs(ln((number - inactive) / active)) AS off_as_all,
    abs(ln((number + inactive) / registered)) + abs(ln(number / active)) AS off_as_active
  FROM expected
),
proven AS (
  SELECT sums.eavs_row_id, sums.question, 'other_answers' AS proof, sums.number, sums.largest_part, sums.other_parts, sums.sum_of_answers, usual.usual_number,
    coalesce(abs(ln((sums.number + 1) / (usual.usual_number + 1))) >= 1.1
      AND 2 * abs(ln((sums.largest_part + sums.other_parts + 1) / (usual.usual_number + 1))) < abs(ln((sums.number + 1) / (usual.usual_number + 1))), FALSE) AS other_years_disagree
  FROM sums LEFT JOIN usual ON usual.eavs_row_id = sums.eavs_row_id AND usual.question = sums.question
  WHERE sums.sum_of_answers = sums.number OR (sums.number > 0 AND sums.other_parts = sums.number)
  UNION ALL
  SELECT by_parts.eavs_row_id, by_parts.question, 'parts_without_one', by_parts.number, by_parts.largest_part, by_parts.parts_added - by_parts.largest_part,
    CAST(NULL AS DOUBLE), other_years.usual_number, FALSE
  FROM left_over JOIN by_parts ON by_parts.eavs_row_id = left_over.eavs_row_id AND by_parts.question = left_over.question
  LEFT JOIN other_years ON other_years.eavs_row_id = left_over.eavs_row_id AND other_years.question = left_over.question
  WHERE left_over.is_repeated = 1 OR by_parts.adds_up
    OR (abs(ln(by_parts.number / other_years.usual_number)) <= 0.2 AND abs(ln(by_parts.parts_added / other_years.usual_number)) >= 0.2 + abs(ln(by_parts.number / other_years.usual_number)))
  UNION ALL
  SELECT eavs_row_id, question, 'twice_its_parts', number, largest_part, parts_added - largest_part, CAST(NULL AS DOUBLE), CAST(NULL AS DOUBLE), FALSE
  FROM by_parts WHERE is_double
  UNION ALL
  SELECT eavs_row_id, CASE WHEN off_as_all < off_as_active THEN 'regist_tot' ELSE 'regist_actv' END, 'surveys_before_and_after', number,
    CAST(NULL AS DOUBLE), CAST(NULL AS DOUBLE), CAST(NULL AS DOUBLE), CASE WHEN off_as_all < off_as_active THEN registered ELSE active END, FALSE
  FROM voters WHERE 2 * least(off_as_all, off_as_active) <= greatest(off_as_all, off_as_active)
)
SELECT proven.eavs_row_id, proven.question, proven.proof, CAST(split_part(proven.eavs_row_id, '|', 1) AS BIGINT) AS "Year",
  split_part(proven.eavs_row_id, '|', 2) AS "State_Abbr", split_part(proven.eavs_row_id, '|', 4) AS office_name,
  proven.number, proven.largest_part, proven.other_parts, proven.sum_of_answers, proven.usual_number, proven.other_years_disagree,
  CASE WHEN proven.proof = 'twice_its_parts' THEN by_parts.part_is_marked ELSE marked.eavs_row_id IS NOT NULL END AS is_marked,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('proven_total_stays.', proven.question) AND answer."State_Abbr" = split_part(proven.eavs_row_id, '|', 2)
      AND answer.years = split_part(proven.eavs_row_id, '|', 1) AND answer.place_id IN ('all', code.place_id)
  ) AS answered
FROM proven LEFT JOIN by_parts ON by_parts.eavs_row_id = proven.eavs_row_id AND by_parts.question = proven.question
LEFT JOIN marked ON marked.eavs_row_id = proven.eavs_row_id AND marked.question = proven.question
LEFT JOIN survey_place_codes code ON code.eavs_row_id = proven.eavs_row_id
