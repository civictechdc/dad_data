-- Numbers of one office that contradict its other answers, whatever the question. Each reading compares a number with another one
-- of the same office: its usual number, one of its parts, or the voters it has.
WITH numbers AS (
  SELECT * FROM survey_unmarked_numbers
),
usual AS (
  SELECT "State_Abbr", office_code, question, median(number) AS number, count(*) AS years
  FROM numbers GROUP BY "State_Abbr", office_code, question
),
-- Offices whose other years are all at least a fifth of the usual number: only this year is off.
steady AS (
  SELECT usual."State_Abbr", usual.office_code, usual.question, usual.number
  FROM usual JOIN numbers ON numbers."State_Abbr" = usual."State_Abbr" AND numbers.office_code = usual.office_code AND numbers.question = usual.question
  WHERE usual.years >= 6 AND usual.number >= 300
    AND usual.question IN ('confnotc_tot', 'remov_tot', 'mail_trans_tot', 'mail_ret', 'mail_count', 'trans_tot', 'retrn_tot', 'count_tot', 'prov_tot', 'reg_tot', 'pworker_tot')
  GROUP BY usual."State_Abbr", usual.office_code, usual.question, usual.number
  HAVING count(CASE WHEN 5 * numbers.number < usual.number THEN 1 END) = 1
),
-- Where a quarter of the state is near 0, the state didn't ask or didn't count, and that is no office's mistake.
silent AS (
  SELECT numbers."State_Abbr", numbers."Year", numbers.question
  FROM numbers JOIN usual ON usual."State_Abbr" = numbers."State_Abbr" AND usual.office_code = numbers.office_code AND usual.question = numbers.question
  WHERE usual.years >= 6
    AND usual.question IN ('confnotc_tot', 'remov_tot', 'mail_trans_tot', 'mail_ret', 'mail_count', 'trans_tot', 'retrn_tot', 'count_tot', 'prov_tot', 'reg_tot', 'pworker_tot')
  GROUP BY numbers."State_Abbr", numbers."Year", numbers.question
  HAVING 4 * count(CASE WHEN 50 * numbers.number <= usual.number THEN 1 END) >= count(*)
),
voters AS (
  SELECT eavs_row_id, max(CASE WHEN question = 'regist_tot' THEN number END) AS registered, max(CASE WHEN question = 'turnout_tot' THEN number END) AS ballots,
    max(CASE WHEN question = 'mail_count' THEN number END) AS mail_counted, max(CASE WHEN question = 'mail_ret' THEN number END) AS mail_returned,
    max(CASE WHEN question = 'mail_trans_tot' THEN number END) AS mail_sent
  FROM survey_numbers WHERE question IN ('regist_tot', 'turnout_tot', 'mail_count', 'mail_ret', 'mail_trans_tot') GROUP BY eavs_row_id
),
-- Who counts as a registered voter: active voters alone, or inactive ones too.
registered AS (
  SELECT total.eavs_row_id, total."State_Abbr", total."Year", total.number, active.number AS active, active.number + inactive.number AS all_voters
  FROM numbers total JOIN numbers active ON active.eavs_row_id = total.eavs_row_id AND active.question = 'regist_actv'
    JOIN numbers inactive ON inactive.eavs_row_id = total.eavs_row_id AND inactive.question = 'regist_inctv'
  WHERE total.question = 'regist_tot' AND inactive.number >= 20 AND 50 * inactive.number >= total.number
),
who_counts AS (
  SELECT "State_Abbr", "Year", count(*) AS offices, count(CASE WHEN number = active THEN 1 END) AS only_active,
    count(CASE WHEN number = all_voters THEN 1 END) AS with_inactive
  FROM registered GROUP BY "State_Abbr", "Year" HAVING count(*) >= 5
),
-- Voters who aren't under any way of voting, in offices that answered for each way that half of the state's offices give.
ways AS (
  SELECT eavs_row_id, "Year", "State_Abbr", office_code, max(CASE WHEN question = 'turnout_tot' THEN number END) AS ballots,
    max(CASE WHEN question = 'turnout_ed' THEN number END) AS election_day, max(CASE WHEN question = 'turnout_ev' THEN number END) AS early,
    max(CASE WHEN question = 'turnout_mail' THEN number END) AS by_mail, max(CASE WHEN question = 'turnout_allmail' THEN number END) AS all_mail,
    sum(CASE WHEN question <> 'turnout_tot' THEN number ELSE 0 END) AS added
  FROM numbers WHERE question IN ('turnout_tot', 'turnout_ed', 'turnout_ev', 'turnout_mail', 'turnout_allmail', 'turnout_uocava', 'turnout_prov', 'turnout_oth')
  GROUP BY eavs_row_id, "Year", "State_Abbr", office_code
),
-- With a number that is marked already, nobody can tell how many voters are left over. Overseas voters are too few to matter,
-- and where they are marked, they are most often the voters by mail.
marked_ways AS (
  SELECT DISTINCT filed.eavs_row_id
  FROM survey_numbers filed LEFT JOIN numbers ON numbers.eavs_row_id = filed.eavs_row_id AND numbers.question = filed.question
  WHERE filed.question IN ('turnout_ed', 'turnout_ev', 'turnout_mail', 'turnout_allmail', 'turnout_prov') AND numbers.eavs_row_id IS NULL
),
offered AS (
  SELECT "Year", "State_Abbr", 2 * count(CASE WHEN early > 0 THEN 1 END) >= count(*) AS early, 2 * count(CASE WHEN by_mail > 0 THEN 1 END) >= count(*) AS by_mail,
    2 * count(CASE WHEN all_mail > 0 THEN 1 END) >= count(*) AS all_mail, count(CASE WHEN early > 0 THEN 1 END) = 0 AS nobody_early
  FROM ways WHERE ballots > 0 GROUP BY "Year", "State_Abbr"
),
left_over AS (
  SELECT ways.*, ways.ballots - ways.added AS voters, offered.early AS early_offered, offered.by_mail AS mail_offered,
    ways."Year" <> 2020 AND ways.by_mail IS NOT NULL AND (ways.early IS NOT NULL OR offered.nobody_early) AS nothing_blank
  FROM ways JOIN offered ON offered."Year" = ways."Year" AND offered."State_Abbr" = ways."State_Abbr"
  LEFT JOIN marked_ways ON marked_ways.eavs_row_id = ways.eavs_row_id
  WHERE marked_ways.eavs_row_id IS NULL AND ways."Year" >= 2008 AND ways.election_day > 0 AND ways.ballots - ways.added >= 20
    AND (ways.early IS NOT NULL OR NOT offered.early) AND (ways.by_mail IS NOT NULL OR NOT offered.by_mail)
    AND (ways.all_mail IS NOT NULL OR NOT offered.all_mail)
),
short AS (
  SELECT eavs_row_id, "Year", "State_Abbr", office_code, 'turnout_ed' AS question, election_day AS number, ballots, voters FROM left_over WHERE nothing_blank
  UNION ALL
  SELECT eavs_row_id, "Year", "State_Abbr", office_code, 'turnout_mail', by_mail, ballots, voters FROM left_over WHERE mail_offered AND by_mail IS NOT NULL
  UNION ALL
  SELECT eavs_row_id, "Year", "State_Abbr", office_code, 'turnout_ev', early, ballots, voters FROM left_over WHERE early_offered AND early IS NOT NULL
),
-- What to expect: the elections four years before and after, or the middle of all others. 2020 is like no other election.
other_surveys AS (
  SELECT short.*, other.number AS other_number, abs(other."Year" - short."Year") = 4 AS is_next
  FROM short JOIN numbers other ON other."State_Abbr" = short."State_Abbr" AND other.office_code = short.office_code AND other.question = short.question AND other."Year" <> short."Year"
  WHERE other."Year" <> 2020
),
expected AS (
  SELECT eavs_row_id, question, number, ballots, voters, other_number AS usual_number FROM other_surveys WHERE is_next
  UNION ALL
  SELECT eavs_row_id, question, number, ballots, voters, median(other_number)
  FROM other_surveys GROUP BY eavs_row_id, question, number, ballots, voters HAVING count(*) >= 2
),
-- One line of the list can stand for several questions, such as the ballots of military voters and of voters abroad.
limits AS (
  SELECT asked.question, regexp_replace(asked.question, concat('^', list.question, '$'), list.limit_question) AS limit_question,
    regexp_replace(asked.question, concat('^', list.question, '$'), list.with_question) AS with_question
  FROM survey_limits list JOIN (SELECT DISTINCT question FROM survey_unmarked_numbers) AS asked ON regexp_like(asked.question, concat('^', list.question, '$'))
),
-- Numbers near or above all registered voters, and what the same office usually has. There are few, so the usual number is worked out for these alone.
more_than_half AS (
  SELECT numbers.eavs_row_id, numbers."State_Abbr", numbers.office_code, numbers.question, numbers.number, voters.registered,
    voters.registered >= 1000 AND ((numbers.question IN ('confnotc_tot', 'confnotc_unret') AND numbers.number >= 2 * voters.registered)
      OR (numbers.question IN ('reg_tot', 'reg_valid', 'reg_updt') AND 2 * numbers.number >= 5 * voters.registered)) AS far_above_voters,
    -- Mail ballots, ways of voting and notices can really jump, and so can a state's own reasons for removals.
    voters.registered >= coalesce(voters.ballots, 0) AND numbers.section NOT IN ('mail', 'confnotc', 'turnout') AND numbers.question NOT LIKE 'remov_oth%'
      AND (numbers.number >= voters.registered OR numbers.section NOT IN ('reg', 'regtot', 'regnew', 'regdup', 'regrej', 'sdr')) AS near_voters
  FROM numbers JOIN voters ON voters.eavs_row_id = numbers.eavs_row_id
  WHERE numbers.number >= 300 AND voters.registered > 0 AND 2 * numbers.number >= voters.registered
),
usual_of_these AS (
  SELECT large.eavs_row_id AS row_id, large.question AS asked, median(other.number) AS usual_number, count(*) AS years
  FROM more_than_half large JOIN numbers other ON other."State_Abbr" = large."State_Abbr" AND other.office_code = large.office_code AND other.question = large.question
  WHERE large.far_above_voters OR large.near_voters
  GROUP BY large.eavs_row_id, large.question
),
machines AS (
  SELECT eavs_row_id, "State_Abbr", "Year", question, number FROM numbers WHERE regexp_like(question, '(_count[0-9]|^vrs_count)$')
),
-- Four offices of a state with the same code, where the ten numbers below and above it are rare.
codes AS (
  SELECT machines."State_Abbr", machines."Year", code.code, count(DISTINCT CASE WHEN machines.number = code.code THEN machines.eavs_row_id END) AS offices
  FROM machines JOIN (VALUES (77), (88), (99)) AS code (code) ON machines.number BETWEEN code.code - 10 AND code.code + 10
  WHERE machines."Year" >= 2018
  GROUP BY machines."State_Abbr", machines."Year", code.code
  HAVING count(DISTINCT CASE WHEN machines.number = code.code THEN machines.eavs_row_id END) >= 4
    AND 3 * count(CASE WHEN machines.number = code.code THEN 1 END) >= count(CASE WHEN machines.number <> code.code THEN 1 END)
),
readings AS (
  -- A way of voting far below usual, or mail voters far below the mail ballots counted, where about as many voters are left over.
  SELECT eavs_row_id, 'voters_left_over' AS reading, question, number, voters AS other_number
  FROM expected WHERE question <> 'turnout_ed' AND usual_number >= 40 AND 4 * number < usual_number AND 2 * voters >= usual_number AND voters <= 2 * usual_number
  UNION
  -- A fifth of all voters are left over, and one way of voting is below usual by that many.
  SELECT eavs_row_id, 'voters_left_over', question, number, voters
  FROM expected WHERE 5 * voters >= ballots AND 10 * voters >= 8 * (usual_number - number) AND 4 * voters <= 5 * (usual_number - number)
  UNION
  SELECT left_over.eavs_row_id, 'voters_left_over', 'turnout_mail', left_over.by_mail, left_over.voters
  FROM left_over JOIN numbers counted ON counted.eavs_row_id = left_over.eavs_row_id AND counted.question = 'mail_count'
  WHERE counted.number >= 20 AND 4 * left_over.by_mail < counted.number AND 2 * coalesce(left_over.all_mail, 0) < counted.number
    AND 10 * left_over.voters >= 8 * (counted.number - left_over.by_mail) AND 4 * left_over.voters <= 5 * (counted.number - left_over.by_mail)
  UNION ALL
  SELECT numbers.eavs_row_id, 'far_below_usual' AS reading, numbers.question, numbers.number, steady.number AS other_number
  FROM steady JOIN numbers ON numbers."State_Abbr" = steady."State_Abbr" AND numbers.office_code = steady.office_code AND numbers.question = steady.question
  LEFT JOIN silent ON silent."State_Abbr" = numbers."State_Abbr" AND silent."Year" = numbers."Year" AND silent.question = numbers.question
  WHERE 50 * numbers.number <= steady.number AND numbers."Year" >= 2008 AND silent.question IS NULL
  UNION ALL
  SELECT total.eavs_row_id, 'total_below_a_part', total.question, max(total.number), max(part.number)
  FROM survey_lists lists JOIN numbers part ON part.question = lists.question
  JOIN numbers total ON total.eavs_row_id = part.eavs_row_id AND total.question = lists.total
  -- Many states count only active voters in the total, so inactive ones can be more.
  WHERE part.number > 0 AND part.number > total.number AND lists.question <> 'regist_inctv'
  GROUP BY total.eavs_row_id, total.question
  UNION ALL
  -- More than another answer allows, such as more ballots counted than came back.
  SELECT part.eavs_row_id, 'above_its_limit', part.question, part.number, min(allowed.number)
  FROM limits JOIN numbers part ON part.question = limits.question
  JOIN numbers allowed ON allowed.eavs_row_id = part.eavs_row_id AND allowed.question = limits.limit_question
  LEFT JOIN numbers write_in ON write_in.eavs_row_id = part.eavs_row_id AND write_in.question = 'fwab_count_tot' AND part.question IN ('turnout_uocava', 'count_tot', 'count_us', 'count_oc', 'rej_tot', 'rej_us', 'rej_oc')
  -- Someone whose write-in ballot arrived has voted, whether or not the ballot was counted.
  LEFT JOIN numbers arrived ON arrived.eavs_row_id = part.eavs_row_id AND arrived.question = 'fwab_rec_tot' AND part.question = 'turnout_uocava'
  LEFT JOIN numbers added ON added.eavs_row_id = part.eavs_row_id AND added.question = limits.with_question
  JOIN voters ON voters.eavs_row_id = part.eavs_row_id
  -- The tables already read 0 mail ballots sent or returned as no answer where the office counted some.
  WHERE part.number > 0 AND 10 * (part.number + coalesce(added.number, 0)) >= 11 * (allowed.number + greatest(coalesce(write_in.number, 0), coalesce(arrived.number, 0))) + 200
    AND (allowed.number > 0 OR (part."Year" >= 2008 AND (allowed.section <> 'mail' OR coalesce(greatest(voters.mail_counted, voters.mail_returned), 0) = 0)))
  GROUP BY part.eavs_row_id, part.question, part.number
  UNION ALL
  SELECT numbers.eavs_row_id, 'voters_as_places', numbers.question, numbers.number, voters.ballots
  FROM numbers JOIN voters ON voters.eavs_row_id = numbers.eavs_row_id
  JOIN usual ON usual."State_Abbr" = numbers."State_Abbr" AND usual.office_code = numbers.office_code AND usual.question = numbers.question
  WHERE split_part(usual.question, '_', 1) IN ('pollplace', 'precinct') AND numbers.number >= 300 AND numbers."Year" >= 2008
    AND ((numbers.number >= 8 * (usual.number + 3) AND 20 * numbers.number >= voters.ballots) OR 5 * numbers.number >= voters.ballots)
  UNION ALL
  -- Domestic mail ballots in the questions about military and overseas voters.
  SELECT numbers.eavs_row_id, 'not_overseas_voters', numbers.question, numbers.number, usual.number
  FROM numbers JOIN usual ON usual."State_Abbr" = numbers."State_Abbr" AND usual.office_code = numbers.office_code AND usual.question = numbers.question
  JOIN voters ON voters.eavs_row_id = numbers.eavs_row_id
  LEFT JOIN usual sent ON sent."State_Abbr" = numbers."State_Abbr" AND sent.office_code = numbers.office_code AND sent.question = 'trans_tot'
  WHERE numbers.question IN ('trans_tot', 'retrn_tot', 'count_tot', 'turnout_uocava')
    AND usual.years >= 4 AND numbers.number >= 50 AND numbers.number >= 20 * (usual.number + 1) AND numbers.number >= 3 * coalesce(sent.number, 0)
    AND ((numbers.number >= 100 AND 100 * numbers.number >= voters.ballots) OR numbers.number IN (voters.mail_counted, voters.mail_returned))
  UNION ALL
  -- The same number under everyone's mail ballots and under military and overseas ballots, where the office usually has far fewer of these.
  SELECT numbers.eavs_row_id, 'mail_ballots_as_overseas', numbers.question, numbers.number, overseas.number
  FROM numbers JOIN voters ON voters.eavs_row_id = numbers.eavs_row_id
  JOIN (
    SELECT "State_Abbr", office_code, max(number) AS number FROM usual
    WHERE question IN ('trans_tot', 'retrn_tot', 'count_tot') GROUP BY "State_Abbr", office_code
  ) AS overseas ON overseas."State_Abbr" = numbers."State_Abbr" AND overseas.office_code = numbers.office_code
  WHERE (numbers.section IN ('trans', 'retrn', 'count') OR numbers.question = 'turnout_uocava')
    AND numbers.number >= 20 AND 2 * numbers.number >= 5 * (overseas.number + 1)
    AND (numbers.number = voters.mail_counted OR numbers.number = voters.mail_returned OR numbers.number = voters.mail_sent)
  UNION ALL
  -- In two years someone dies or moves.
  SELECT numbers.eavs_row_id, 'nobody_removed', numbers.question, numbers.number, voters.registered
  FROM numbers JOIN voters ON voters.eavs_row_id = numbers.eavs_row_id
  WHERE numbers.question = 'remov_tot' AND numbers.number = 0 AND voters.registered >= 5000
  UNION ALL
  SELECT eavs_row_id, 'more_than_the_voters', question, number, registered
  FROM more_than_half JOIN usual_of_these ON usual_of_these.row_id = more_than_half.eavs_row_id AND usual_of_these.asked = more_than_half.question
  WHERE years >= 2 AND ((far_above_voters AND number >= 3 * usual_number) OR (near_voters AND number >= 10 * (usual_number + 1)))
  UNION ALL
  -- Inactive voters in the total where two in three offices of the state leave them out, or the other way around.
  SELECT registered.eavs_row_id, 'counts_other_voters', 'regist_tot', registered.number,
    CASE WHEN registered.number = registered.active THEN registered.all_voters ELSE registered.active END
  FROM who_counts JOIN registered ON registered."State_Abbr" = who_counts."State_Abbr" AND registered."Year" = who_counts."Year"
  WHERE (3 * who_counts.only_active >= 2 * who_counts.offices AND registered.number = registered.all_voters)
    OR (3 * who_counts.with_inactive >= 2 * who_counts.offices AND registered.number = registered.active)
  UNION ALL
  -- Voters by mail filed a second time under elections by mail alone: with both, the ways of voting are more than all voters, and with one they fit.
  SELECT eavs_row_id, 'voters_twice', 'turnout_allmail', all_mail, by_mail
  FROM ways WHERE all_mail >= 20 AND by_mail >= 20 AND added - ballots >= 20 AND 20 * added >= 21 * ballots
    AND 20 * abs(ballots - (added - least(all_mail, by_mail))) <= ballots + 400
  UNION ALL
  -- All ballots filed a second time as Election Day voters, next to ballots of another kind. Every office of 1,000 ballots has absentee voters.
  SELECT ways.eavs_row_id, 'everyone_on_election_day', 'turnout_ed', ways.election_day, coalesce(others.number, 0)
  FROM ways LEFT JOIN (
    SELECT eavs_row_id, max(number) AS number FROM numbers WHERE question IN ('mail_count', 'count_tot', 'prov_countfull') GROUP BY eavs_row_id
  ) AS others ON others.eavs_row_id = ways.eavs_row_id
  WHERE ways.election_day = ways.ballots AND (ways.ballots >= 1000 OR (ways.ballots > 0 AND others.number >= 20))
  UNION ALL
  -- At least 200 machines of one kind for fewer than 25 voters each. Small offices with fewer machines really have so few voters.
  SELECT machines.eavs_row_id, 'too_many_machines', machines.question, machines.number, voters.ballots
  FROM machines JOIN voters ON voters.eavs_row_id = machines.eavs_row_id
  WHERE machines.number >= 200 AND voters.ballots > 0 AND 25 * machines.number > voters.ballots
  UNION ALL
  -- The federal files write no answer as -77, -88 or -99. Without the minus it looks like a number of machines.
  SELECT machines.eavs_row_id, 'code_as_number', machines.question, machines.number, codes.offices
  FROM codes JOIN machines ON machines."State_Abbr" = codes."State_Abbr" AND machines."Year" = codes."Year" AND machines.number = codes.code
  UNION ALL
  SELECT eavs_row_id, 'a_fraction', question, number, floor(number) FROM numbers WHERE number <> floor(number)
  UNION ALL
  -- The total filed as one of its parts, next to other parts.
  SELECT whole.eavs_row_id, 'part_is_the_total', part.question, part.number, whole.parts
  FROM (
    SELECT total.eavs_row_id, lists.total, lists.list, total.number, sum(part.number) AS parts, max(part.number) AS largest
    FROM survey_lists lists JOIN numbers part ON part.question = lists.question
    JOIN numbers total ON total.eavs_row_id = part.eavs_row_id AND total.question = lists.total
    -- All-mail states file one voter under two ways of voting.
    WHERE lists.adds_up AND lists.question NOT IN ('turnout_allmail', 'count_oth') AND total.number >= 20 AND part.number > 0
      AND lists.total NOT IN ('prov_rej', 'prov_tot', 'regist_tot') AND NOT (lists.total = 'reg_tot' AND lists.list = 'kind')
    GROUP BY total.eavs_row_id, lists.total, lists.list, total.number
  ) AS whole JOIN survey_lists lists ON lists.total = whole.total AND lists.list = whole.list
  JOIN numbers part ON part.eavs_row_id = whole.eavs_row_id AND part.question = lists.question AND part.number = whole.number AND part.number >= 20
  WHERE whole.largest = whole.number AND whole.parts - whole.number >= 20
)
SELECT readings.eavs_row_id, readings.reading, readings.question, CAST(split_part(readings.eavs_row_id, '|', 1) AS BIGINT) AS "Year",
  split_part(readings.eavs_row_id, '|', 2) AS "State_Abbr", split_part(readings.eavs_row_id, '|', 4) AS office_name,
  readings.number, readings.other_number,
  -- A part a little above its total is listed, not judged. Before 2008 a 0 can also mean no answer.
  readings.reading <> 'total_below_a_part' OR 10 * readings.other_number >= 11 * readings.number + 200
    OR (readings.number = 0 AND CAST(split_part(readings.eavs_row_id, '|', 1) AS BIGINT) >= 2008) AS clearly_wrong,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('number_can_be_right.', readings.question) AND answer."State_Abbr" = split_part(readings.eavs_row_id, '|', 2)
      AND answer.years = split_part(readings.eavs_row_id, '|', 1) AND answer.place_id IN ('all', code.place_id)
  ) AS answered
FROM readings LEFT JOIN survey_place_codes code ON code.eavs_row_id = readings.eavs_row_id
