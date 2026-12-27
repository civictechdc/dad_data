-- Totals below one of their parts that the office's other answers prove right: what came back less what was counted,
-- or the other parts together, give exactly the total. Then the part is wrong, and a correction may not name the total,
-- unless all parts together fit the office's other years far better: then the total may leave a kind out.
-- Three more proofs: all parts but one give exactly the total, so that part is too many; the total is exactly twice its parts,
-- so the total is wrong and the parts are right; and where registered and active voters are the same number although there are
-- inactive ones, the surveys before and after show which of the two that number is. The first needs a second sign, since a total can also leave a real part out: the part
-- repeats another part or the total, another list of parts gives the total too, or the office's other years fit it.
-- Two proofs for totals that have two lists: one full list gives exactly the total and the other doesn't, so the other list is wrong;
-- and a number above 0 next to a total of 0 is right where its own list by kind of voter gives exactly that number.
WITH answers AS (
  SELECT eavs_row_id, max(CASE WHEN question = 'mail_ret' THEN number END) AS mail_returned, max(CASE WHEN question = 'mail_count' THEN number END) AS mail_counted,
    max(CASE WHEN question = 'prov_tot' THEN number END) AS provisional, max(CASE WHEN question = 'prov_countfull' THEN number END) AS provisional_counted,
    max(CASE WHEN question = 'prov_countpart' THEN number END) AS provisional_counted_in_part,
    max(CASE WHEN question = 'count_tot' THEN number END) AS overseas_counted, max(CASE WHEN question = 'rej_tot' THEN number END) AS overseas_rejected
  FROM survey_unmarked_numbers
  WHERE question IN ('mail_ret', 'mail_count', 'prov_tot', 'prov_countfull', 'prov_countpart', 'count_tot', 'rej_tot')
  GROUP BY eavs_row_id
),
questions AS (
  SELECT total, list AS parts, question, first_year, last_year FROM survey_lists
  WHERE adds_up AND total IN ('mail_rej_tot', 'prov_rej_tot', 'confnotc_tot', 'remov_tot', 'reg_tot', 'reg_valid', 'reg_dup', 'reg_rej', 'turnout_tot', 'trans_tot', 'retrn_tot', 'count_tot')
    AND list <> 'way of sending' AND question <> 'retrn_oth'
),
parts AS (
  SELECT total.eavs_row_id, total.question, total.number, max(part.number) AS largest_part, sum(part.number) - max(part.number) AS other_parts
  FROM questions JOIN survey_numbers part ON part.question = questions.question
  JOIN survey_numbers total ON total.eavs_row_id = part.eavs_row_id AND total.question = questions.total
  -- The sources of the forms are a second list for one total. They only confirm it further down.
  WHERE NOT (questions.total = 'reg_tot' AND questions.parts = 'source')
    AND (TRY_CAST(questions.first_year AS BIGINT) IS NULL OR CAST(split_part(total.eavs_row_id, '|', 1) AS BIGINT) >= TRY_CAST(questions.first_year AS BIGINT))
    AND (TRY_CAST(questions.last_year AS BIGINT) IS NULL OR CAST(split_part(total.eavs_row_id, '|', 1) AS BIGINT) <= TRY_CAST(questions.last_year AS BIGINT))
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
  SELECT numbers.eavs_row_id, numbers.question,
    max(CASE WHEN regexp_like(correction.erratum_id, '(ITS_PARTS?|COUNTS_OTHER_VOTERS)$') THEN 1 ELSE 0 END) = 1 AS by_parts,
    max(CASE WHEN regexp_like(correction.erratum_id, '(ITS_PARTS?|ITS_SOURCE|REPEATS_THE_TOTAL|DO_NOT_FIT_ALL_FORMS|ADD_UP_TO_MORE)$') THEN 1 ELSE 0 END) = 1 AS by_lists,
    max(CASE WHEN regexp_like(correction.erratum_id, 'ZEROS_IN_A_LIST$') THEN 1 ELSE 0 END) = 1 AS by_zeros
  FROM survey_corrections correction JOIN survey_numbers numbers ON regexp_replace(numbers.eavs_row_id, '[|][0-9]+$', '') = correction.survey_row
  WHERE correction.level = 'row' AND regexp_like(correction.erratum_id, '(ITS_PARTS?|COUNTS_OTHER_VOTERS|ITS_SOURCE|REPEATS_THE_TOTAL|DO_NOT_FIT_ALL_FORMS|ADD_UP_TO_MORE|ZEROS_IN_A_LIST)$')
    AND regexp_like(numbers.question, correction.wrong_columns)
  GROUP BY numbers.eavs_row_id, numbers.question
),
-- Every total that one of these corrections names, next to each of its lists. A list whose parts are all marked proves nothing, and neither do kinds of forms without changes of address: the total can leave those out.
full_lists AS (
  SELECT total.eavs_row_id, total.question, list.list, total.number, sum(part.number) AS parts_added, max(part.number) AS largest_part,
    sum(part.number) = total.number AND count(CASE WHEN part.number > 0 THEN 1 END) >= 2 AND count(CASE WHEN part.number > 0 THEN unmarked.eavs_row_id END) > 0
      AND (total.question <> 'reg_tot' OR list.list <> 'kind' OR max(CASE WHEN part.question IN ('reg_updt', 'reg_injurischng', 'reg_outjurischng') THEN part.number ELSE 0 END) > 0) AS proves
  FROM marked JOIN survey_numbers total ON total.eavs_row_id = marked.eavs_row_id AND total.question = marked.question
  JOIN survey_lists list ON list.total = total.question
  JOIN survey_numbers part ON part.eavs_row_id = total.eavs_row_id AND part.question = list.question
  LEFT JOIN survey_unmarked_numbers unmarked ON unmarked.eavs_row_id = part.eavs_row_id AND unmarked.question = part.question
  WHERE marked.by_lists AND list.adds_up AND total.number >= 20
    AND (TRY_CAST(list.first_year AS BIGINT) IS NULL OR CAST(split_part(total.eavs_row_id, '|', 1) AS BIGINT) >= TRY_CAST(list.first_year AS BIGINT))
    AND (TRY_CAST(list.last_year AS BIGINT) IS NULL OR CAST(split_part(total.eavs_row_id, '|', 1) AS BIGINT) <= TRY_CAST(list.last_year AS BIGINT))
  GROUP BY total.eavs_row_id, total.question, list.list, total.number
),
split_numbers AS (
  SELECT number.eavs_row_id, number.question, number.number, max(part.number) AS largest_part
  FROM marked JOIN survey_numbers zero ON zero.eavs_row_id = marked.eavs_row_id AND zero.question = marked.question AND zero.number = 0
  JOIN survey_lists parent ON parent.total = zero.question
  JOIN survey_numbers number ON number.eavs_row_id = zero.eavs_row_id AND number.question = parent.question AND number.number > 0
  JOIN survey_lists list ON list.total = number.question AND list.list = 'voter'
  JOIN survey_numbers part ON part.eavs_row_id = number.eavs_row_id AND part.question = list.question
  WHERE marked.by_zeros AND parent.list <> 'voter'
    AND (TRY_CAST(parent.first_year AS BIGINT) IS NULL OR CAST(split_part(zero.eavs_row_id, '|', 1) AS BIGINT) >= TRY_CAST(parent.first_year AS BIGINT))
    AND (TRY_CAST(parent.last_year AS BIGINT) IS NULL OR CAST(split_part(zero.eavs_row_id, '|', 1) AS BIGINT) <= TRY_CAST(parent.last_year AS BIGINT))
    AND (TRY_CAST(list.first_year AS BIGINT) IS NULL OR CAST(split_part(number.eavs_row_id, '|', 1) AS BIGINT) >= TRY_CAST(list.first_year AS BIGINT))
    AND (TRY_CAST(list.last_year AS BIGINT) IS NULL OR CAST(split_part(number.eavs_row_id, '|', 1) AS BIGINT) <= TRY_CAST(list.last_year AS BIGINT))
  GROUP BY number.eavs_row_id, number.question, parent.total, number.number HAVING sum(part.number) = number.number
),
-- Numbers below 20 can fit by chance.
listed AS (
  SELECT total.eavs_row_id, total.question, questions.parts, total.number, part.question AS part, part.number AS part_number,
    sum(part.number) OVER (PARTITION BY total.eavs_row_id, total.question, questions.parts) AS parts_added,
    marked.eavs_row_id IS NOT NULL AS part_is_marked
  FROM questions JOIN survey_numbers part ON part.question = questions.question
  JOIN survey_numbers total ON total.eavs_row_id = part.eavs_row_id AND total.question = questions.total
  LEFT JOIN marked ON marked.eavs_row_id = part.eavs_row_id AND marked.question = part.question AND marked.by_parts
  WHERE total.number >= 20
    AND (TRY_CAST(questions.first_year AS BIGINT) IS NULL OR CAST(split_part(total.eavs_row_id, '|', 1) AS BIGINT) >= TRY_CAST(questions.first_year AS BIGINT))
    AND (TRY_CAST(questions.last_year AS BIGINT) IS NULL OR CAST(split_part(total.eavs_row_id, '|', 1) AS BIGINT) <= TRY_CAST(questions.last_year AS BIGINT))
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
  SELECT eavs_row_id, question, 'one_full_list', number, max(largest_part), number - max(largest_part), CAST(NULL AS DOUBLE), CAST(NULL AS DOUBLE), FALSE
  FROM full_lists GROUP BY eavs_row_id, question, number
  HAVING max(CASE WHEN proves THEN 1 ELSE 0 END) = 1 AND max(CASE WHEN parts_added > 0 AND parts_added <> number THEN 1 ELSE 0 END) = 1
  UNION ALL
  SELECT DISTINCT eavs_row_id, question, 'own_list_next_to_zero', number, largest_part, number - largest_part, CAST(NULL AS DOUBLE), CAST(NULL AS DOUBLE), FALSE
  FROM split_numbers
  UNION ALL
  SELECT eavs_row_id, CASE WHEN off_as_all < off_as_active THEN 'regist_tot' ELSE 'regist_actv' END, 'surveys_before_and_after', number,
    CAST(NULL AS DOUBLE), CAST(NULL AS DOUBLE), CAST(NULL AS DOUBLE), CASE WHEN off_as_all < off_as_active THEN registered ELSE active END, FALSE
  FROM voters WHERE 2 * least(off_as_all, off_as_active) <= greatest(off_as_all, off_as_active)
)
SELECT proven.eavs_row_id, proven.question, proven.proof, CAST(split_part(proven.eavs_row_id, '|', 1) AS BIGINT) AS "Year",
  split_part(proven.eavs_row_id, '|', 2) AS "State_Abbr", split_part(proven.eavs_row_id, '|', 4) AS office_name,
  proven.number, proven.largest_part, proven.other_parts, proven.sum_of_answers, proven.usual_number, proven.other_years_disagree,
  coalesce(CASE proven.proof WHEN 'twice_its_parts' THEN by_parts.part_is_marked WHEN 'one_full_list' THEN marked.by_lists
    WHEN 'own_list_next_to_zero' THEN marked.by_zeros ELSE marked.by_parts END, FALSE) AS is_marked,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('proven_total_stays.', proven.question) AND answer."State_Abbr" = split_part(proven.eavs_row_id, '|', 2)
      AND answer.years = split_part(proven.eavs_row_id, '|', 1) AND answer.place_id IN ('all', code.place_id)
  ) AS answered
FROM proven LEFT JOIN by_parts ON by_parts.eavs_row_id = proven.eavs_row_id AND by_parts.question = proven.question
LEFT JOIN marked ON marked.eavs_row_id = proven.eavs_row_id AND marked.question = proven.question
LEFT JOIN survey_place_codes code ON code.eavs_row_id = proven.eavs_row_id
