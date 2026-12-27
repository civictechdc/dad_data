-- Lists of parts that contradict their total, in one office and one year:
-- the parts of a total that is marked as wrong, but they have no mark and add up to exactly that total. A single
-- part can be right where the total left out the others, so it counts only where both are far above or far below the office's usual numbers;
-- parts that add up to more than their total;
-- and zeros for every part, or for the ballots counted, where another answer shows that there were some.
WITH asked AS (
  SELECT split_part(eavs_row_id, '|', 1) AS survey_year, question, count(*) AS offices FROM survey_numbers GROUP BY split_part(eavs_row_id, '|', 1), question
),
offices AS (
  SELECT split_part(eavs_row_id, '|', 1) AS survey_year, count(DISTINCT eavs_row_id) AS offices FROM survey_place_codes GROUP BY split_part(eavs_row_id, '|', 1)
),
-- What the survey asked in each year. A fifth of the offices is enough, since many states leave whole lists blank.
questions AS (
  SELECT asked.survey_year, lists.total, lists.list AS parts, asked.question, FALSE AS is_total, 5 * asked.offices >= offices.offices AS is_common
  FROM survey_lists lists JOIN asked ON asked.question = lists.question JOIN offices ON offices.survey_year = asked.survey_year
  -- Voters in all-mail elections can also stand under the voters by mail, and in 2016 most offices gave the
  -- third kind of voter on top of the ballots counted. Active and inactive voters have their own check.
  WHERE lists.adds_up AND lists.total <> 'regist_tot' AND lists.question NOT IN ('turnout_allmail', 'count_oth')
  UNION ALL
  SELECT DISTINCT asked.survey_year, lists.total, lists.list, asked.question, TRUE, FALSE
  FROM survey_lists lists JOIN asked ON asked.question = lists.total WHERE lists.adds_up AND lists.total <> 'regist_tot'
),
wanted AS (
  SELECT survey_year, total, parts, question, is_total, is_common, count(CASE WHEN is_common THEN 1 END) OVER (PARTITION BY survey_year, total, parts) AS common FROM questions
),
filed AS (
  SELECT numbers.eavs_row_id, wanted.total, wanted.parts, wanted.is_total, wanted.is_common, wanted.common, numbers.number, unmarked.eavs_row_id IS NULL AS is_marked,
    usual.size - usual.usual_size AS distance
  FROM survey_numbers numbers JOIN wanted ON wanted.question = numbers.question AND wanted.survey_year = split_part(numbers.eavs_row_id, '|', 1)
  LEFT JOIN survey_unmarked_numbers unmarked ON unmarked.eavs_row_id = numbers.eavs_row_id AND unmarked.question = numbers.question
  LEFT JOIN survey_usual_numbers usual ON usual.eavs_row_id = numbers.eavs_row_id AND usual.question = numbers.question
),
added AS (
  SELECT eavs_row_id, total, parts, max(common) AS common, max(CASE WHEN is_total THEN number END) AS number, bool_or(is_total AND is_marked) AS is_marked,
    sum(CASE WHEN NOT is_total THEN number END) AS parts_added, sum(CASE WHEN is_total OR is_marked THEN 0 ELSE number END) AS unmarked_added,
    count(CASE WHEN NOT is_total THEN 1 END) AS given, count(CASE WHEN is_common THEN 1 END) AS common_given,
    count(CASE WHEN NOT is_total AND number > 0 THEN 1 END) AS above_zero, count(CASE WHEN NOT is_total AND number > 0 AND is_marked THEN 1 END) AS marked_above_zero,
    count(CASE WHEN NOT is_total AND NOT is_marked THEN 1 END) AS unmarked, max(CASE WHEN is_total THEN distance END) AS total_distance,
    max(CASE WHEN NOT is_total AND number > 0 THEN distance END) AS part_distance
  FROM filed GROUP BY eavs_row_id, total, parts
),
ballots AS (
  SELECT eavs_row_id, max(CASE WHEN question = 'count_tot' THEN number END) AS counted, coalesce(max(CASE WHEN question = 'retrn_tot' THEN number END), 0) AS returned,
    coalesce(max(CASE WHEN question = 'rej_tot' THEN number END), 0) AS rejected, coalesce(max(CASE WHEN question = 'turnout_uocava' THEN number END), 0) AS voters,
    max(CASE WHEN question = 'mail_count' THEN number END) AS mail_counted,
    max(CASE WHEN question IN ('mail_trans_tot', 'mail_ret', 'turnout_mail', 'turnout_allmail') THEN number END) AS mail_shown
  FROM survey_unmarked_numbers
  WHERE question IN ('count_tot', 'retrn_tot', 'rej_tot', 'turnout_uocava', 'mail_count', 'mail_trans_tot', 'mail_ret', 'turnout_mail', 'turnout_allmail') GROUP BY eavs_row_id
),
young AS (
  SELECT eavs_row_id, number AS pre_registrations FROM survey_numbers WHERE question = 'reg_prereg'
),
readings AS (
  SELECT added.eavs_row_id, total AS question, parts, number, CASE WHEN is_marked OR parts_added = 0 THEN parts_added ELSE unmarked_added END AS parts_added,
    CASE WHEN is_marked THEN CASE WHEN number >= 20 AND parts_added = number AND (above_zero >= 2 OR least(part_distance, total_distance + ln(1.5)) > ln(3) OR greatest(part_distance, total_distance - ln(1.5)) < -ln(3)) AND marked_above_zero = 0 THEN 'parts_of_a_wrong_total' END
      -- Some states count pre-registrations among the sources of new registrations.
      WHEN 10 * unmarked_added >= 11 * (number + coalesce(pre_registrations, 0)) + 200 THEN 'parts_above_total'
      -- Where a part is blank, it can hold them all.
      WHEN number >= 20 AND parts_added = 0 AND given >= 2 AND unmarked > 0 AND common_given = common THEN 'zeros_for_parts' END AS reading
  FROM added LEFT JOIN young ON young.eavs_row_id = added.eavs_row_id AND added.total = 'reg_valid'
  UNION ALL
  SELECT eavs_row_id, 'count_tot', 'ballots that came back or voters', counted, greatest(returned - rejected, voters),
    CASE WHEN greatest(returned - rejected, voters) >= 20 THEN 'zero_counted' END
  FROM ballots WHERE counted = 0
  UNION ALL
  SELECT eavs_row_id, 'mail_count', 'ballots sent or returned, or voters', mail_counted, mail_shown,
    CASE WHEN mail_shown >= 20 THEN 'zero_counted' END
  FROM ballots WHERE mail_counted = 0
)
SELECT readings.eavs_row_id, readings.reading, readings.question, readings.parts, CAST(split_part(readings.eavs_row_id, '|', 1) AS BIGINT) AS "Year",
  split_part(readings.eavs_row_id, '|', 2) AS "State_Abbr", split_part(readings.eavs_row_id, '|', 4) AS office_name, readings.number, readings.parts_added,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('parts_can_be_right.', readings.question) AND answer."State_Abbr" = split_part(readings.eavs_row_id, '|', 2)
      AND answer.years = split_part(readings.eavs_row_id, '|', 1) AND answer.place_id IN ('all', code.place_id)
  ) AS answered
FROM readings LEFT JOIN survey_place_codes code ON code.eavs_row_id = readings.eavs_row_id
WHERE readings.reading IS NOT NULL
