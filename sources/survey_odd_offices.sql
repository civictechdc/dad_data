-- Numbers of one office that contradict its other answers, whatever the question. Each reading compares a number with another one
-- of the same office: its usual number, one of its parts, or the voters it has.
-- Structured for DataFusion's 4 GB FairSpillPool: every heavy CTE is single-reference (zero exponential CTE inlining),
-- usual medians are scoped strictly to the checked question subsets, full-table LEFT JOINs are replaced with narrow
-- single-pass UNION ALL / window checks, and zero-GROUP-BY direct joins replace 7x voters expansion.
WITH numbers AS (
  SELECT eavs_row_id, question, section, "Year", "State_Abbr", office_code, number
  FROM survey_unmarked_numbers
),
-- 1. far_below_usual (steady + silent in ONE single-reference window pass over the 11 checked totals):
core_nums AS (
  SELECT eavs_row_id, "State_Abbr", "Year", office_code, question, number
  FROM numbers
  WHERE question IN (
    'confnotc_tot', 'remov_tot', 'mail_trans_tot', 'mail_ret', 'mail_count',
    'trans_tot', 'retrn_tot', 'count_tot', 'prov_tot', 'reg_tot', 'pworker_tot'
  )
),
core_usual AS (
  SELECT "State_Abbr", office_code, question, median(number) AS usual_number, count(*) AS years
  FROM core_nums
  GROUP BY "State_Abbr", office_code, question
  HAVING count(*) >= 6
),
far_below_readings AS (
  SELECT eavs_row_id, 'far_below_usual' AS reading, question, number, usual_number AS other_number
  FROM (
    SELECT n.eavs_row_id, n."Year", n.question, n.number, u.usual_number,
      count(CASE WHEN 5 * n.number < u.usual_number THEN 1 END)
        OVER (PARTITION BY n."State_Abbr", n.office_code, n.question) AS low_years,
      count(*) OVER (PARTITION BY n."State_Abbr", n."Year", n.question) AS state_offices,
      count(CASE WHEN 50 * n.number <= u.usual_number THEN 1 END)
        OVER (PARTITION BY n."State_Abbr", n."Year", n.question) AS state_near_zero
    FROM core_nums n
    JOIN core_usual u
      ON u."State_Abbr" = n."State_Abbr" AND u.office_code = n.office_code AND u.question = n.question
  ) w
  WHERE usual_number >= 300 AND low_years = 1 AND 50 * number <= usual_number
    AND "Year" >= 2008 AND 4 * state_near_zero < state_offices
),
-- 2. voters_as_places (single-reference scoped median over pollplace_*/precinct_* only, zero voters GROUP BY):
place_nums AS (
  SELECT eavs_row_id, "State_Abbr", "Year", office_code, question, number
  FROM numbers
  WHERE split_part(question, '_', 1) IN ('pollplace', 'precinct')
),
place_usual AS (
  SELECT "State_Abbr", office_code, question, median(number) AS usual_number
  FROM place_nums
  GROUP BY "State_Abbr", office_code, question
),
voters_as_places_readings AS (
  SELECT n.eavs_row_id, 'voters_as_places' AS reading, n.question, n.number, b.number AS other_number
  FROM place_nums n
  JOIN place_usual u
    ON u."State_Abbr" = n."State_Abbr" AND u.office_code = n.office_code AND u.question = n.question
  JOIN survey_numbers b ON b.eavs_row_id = n.eavs_row_id AND b.question = 'turnout_tot'
  WHERE n.number >= 300 AND n."Year" >= 2008
    AND ((n.number >= 8 * (u.usual_number + 3) AND 20 * n.number >= b.number) OR 5 * n.number >= b.number)
),
-- 3. not_overseas_voters + mail_ballots_as_overseas (ONE scoped median over 4 overseas questions + ONE pass):
overseas_usual_base AS (
  SELECT "State_Abbr", office_code, question, median(number) AS usual_number, count(*) AS years
  FROM numbers
  WHERE question IN ('trans_tot', 'retrn_tot', 'count_tot', 'turnout_uocava')
  GROUP BY "State_Abbr", office_code, question
),
overseas_usual_summary AS (
  SELECT "State_Abbr", office_code,
    max(CASE WHEN question = 'trans_tot' THEN usual_number END) AS sent_usual,
    max(CASE WHEN question IN ('trans_tot', 'retrn_tot', 'count_tot') THEN usual_number END) AS max_overseas
  FROM overseas_usual_base
  GROUP BY "State_Abbr", office_code
),
overseas_voters AS (
  SELECT eavs_row_id,
    max(CASE WHEN question = 'turnout_tot' THEN number END) AS ballots,
    max(CASE WHEN question = 'mail_count' THEN number END) AS mail_counted,
    max(CASE WHEN question = 'mail_ret' THEN number END) AS mail_returned,
    max(CASE WHEN question = 'mail_trans_tot' THEN number END) AS mail_sent
  FROM survey_numbers
  WHERE question IN ('turnout_tot', 'mail_count', 'mail_ret', 'mail_trans_tot')
  GROUP BY eavs_row_id
),
overseas_readings AS (
  SELECT o.eavs_row_id,
    CASE WHEN s.kind = 1 THEN 'not_overseas_voters' ELSE 'mail_ballots_as_overseas' END AS reading,
    o.question, o.number,
    CASE WHEN s.kind = 1 THEN o.own_usual ELSE o.max_overseas END AS other_number
  FROM (
    SELECT n.eavs_row_id, n.question, n.number,
      u.usual_number AS own_usual, u.years AS own_years,
      ou.sent_usual, ou.max_overseas,
      v.ballots, v.mail_counted, v.mail_returned, v.mail_sent
    FROM numbers n
    JOIN overseas_voters v ON v.eavs_row_id = n.eavs_row_id
    LEFT JOIN overseas_usual_base u
      ON u."State_Abbr" = n."State_Abbr" AND u.office_code = n.office_code AND u.question = n.question
    LEFT JOIN overseas_usual_summary ou
      ON ou."State_Abbr" = n."State_Abbr" AND ou.office_code = n.office_code
    WHERE (n.section IN ('trans', 'retrn', 'count') OR n.question = 'turnout_uocava') AND n.number >= 20
  ) o
  CROSS JOIN (VALUES (1), (2)) AS s (kind)
  WHERE (
      s.kind = 1 AND o.question IN ('trans_tot', 'retrn_tot', 'count_tot', 'turnout_uocava')
      AND o.own_years >= 4 AND o.number >= 50 AND o.number >= 20 * (o.own_usual + 1)
      AND o.number >= 3 * coalesce(o.sent_usual, 0)
      AND ((o.number >= 100 AND 100 * o.number >= o.ballots) OR o.number IN (o.mail_counted, o.mail_returned))
    )
    OR (
      s.kind = 2 AND o.max_overseas IS NOT NULL AND 2 * o.number >= 5 * (o.max_overseas + 1)
      AND (o.number = o.mail_counted OR o.number = o.mail_returned OR o.number = o.mail_sent)
    )
),
-- 4. voters_left_over (narrow marked_ways over 5 turnout_* questions, CROSS JOIN short, single other_surveys pass):
marked_ways AS (
  SELECT eavs_row_id
  FROM (
    SELECT eavs_row_id, 0 AS src FROM survey_numbers
    WHERE question IN ('turnout_ed', 'turnout_ev', 'turnout_mail', 'turnout_allmail', 'turnout_prov')
    UNION ALL
    SELECT eavs_row_id, 1 AS src FROM numbers
    WHERE question IN ('turnout_ed', 'turnout_ev', 'turnout_mail', 'turnout_allmail', 'turnout_prov')
  ) mw
  GROUP BY eavs_row_id
  HAVING count(CASE WHEN src = 0 THEN 1 END) > count(CASE WHEN src = 1 THEN 1 END)
),
offered AS (
  SELECT "Year", "State_Abbr",
    2 * count(CASE WHEN early > 0 THEN 1 END) >= count(*) AS early,
    2 * count(CASE WHEN by_mail > 0 THEN 1 END) >= count(*) AS by_mail,
    2 * count(CASE WHEN all_mail > 0 THEN 1 END) >= count(*) AS all_mail,
    count(CASE WHEN early > 0 THEN 1 END) = 0 AS nobody_early
  FROM survey_ways_of_voting WHERE ballots > 0 GROUP BY "Year", "State_Abbr"
),
left_over AS (
  SELECT ways.*, ways.ballots - ways.added AS voters, offered.early AS early_offered, offered.by_mail AS mail_offered,
    ways."Year" <> 2020 AND ways.by_mail IS NOT NULL AND (ways.early IS NOT NULL OR offered.nobody_early) AS nothing_blank
  FROM survey_ways_of_voting ways
  JOIN offered ON offered."Year" = ways."Year" AND offered."State_Abbr" = ways."State_Abbr"
  LEFT JOIN marked_ways ON marked_ways.eavs_row_id = ways.eavs_row_id
  WHERE marked_ways.eavs_row_id IS NULL AND ways."Year" >= 2008 AND ways.election_day > 0 AND ways.ballots - ways.added >= 20
    AND (ways.early IS NOT NULL OR NOT offered.early) AND (ways.by_mail IS NOT NULL OR NOT offered.by_mail)
    AND (ways.all_mail IS NOT NULL OR NOT offered.all_mail)
),
short AS (
  SELECT lo.eavs_row_id, lo."Year", lo."State_Abbr", lo.office_code,
    CASE s.k WHEN 1 THEN 'turnout_ed' WHEN 2 THEN 'turnout_mail' ELSE 'turnout_ev' END AS question,
    CASE s.k WHEN 1 THEN lo.election_day WHEN 2 THEN lo.by_mail ELSE lo.early END AS number,
    lo.ballots, lo.voters
  FROM left_over lo
  CROSS JOIN (VALUES (1), (2), (3)) AS s (k)
  WHERE (s.k = 1 AND lo.nothing_blank)
    OR (s.k = 2 AND lo.mail_offered AND lo.by_mail IS NOT NULL)
    OR (s.k = 3 AND lo.early_offered AND lo.early IS NOT NULL)
),
other_surveys AS (
  SELECT short.*, other.number AS other_number, abs(other."Year" - short."Year") = 4 AS is_next
  FROM short
  JOIN (
    SELECT "State_Abbr", office_code, question, "Year", number
    FROM numbers
    WHERE question IN ('turnout_ed', 'turnout_mail', 'turnout_ev') AND "Year" <> 2020
  ) other ON other."State_Abbr" = short."State_Abbr" AND other.office_code = short.office_code
    AND other.question = short.question AND other."Year" <> short."Year"
),
-- Compute both `is_next` matches and `median(other_number)` matches in ONE aggregation over other_surveys!
expected_hits AS (
  SELECT eavs_row_id, question, number, voters
  FROM (
    SELECT eavs_row_id, question, number, ballots, voters,
      bool_or(is_next AND (
        (question <> 'turnout_ed' AND other_number >= 40 AND 4 * number < other_number AND 2 * voters >= other_number AND voters <= 2 * other_number)
        OR (5 * voters >= ballots AND 10 * voters >= 8 * (other_number - number) AND 4 * voters <= 5 * (other_number - number))
      )) AS hit_next,
      count(*) AS n_other,
      median(other_number) AS med_other
    FROM other_surveys
    GROUP BY eavs_row_id, question, number, ballots, voters
  ) g
  WHERE hit_next
    OR (n_other >= 2 AND (
      (question <> 'turnout_ed' AND med_other >= 40 AND 4 * number < med_other AND 2 * voters >= med_other AND voters <= 2 * med_other)
      OR (5 * voters >= ballots AND 10 * voters >= 8 * (med_other - number) AND 4 * voters <= 5 * (med_other - number))
    ))
),
voters_left_over_readings AS (
  SELECT DISTINCT eavs_row_id, 'voters_left_over' AS reading, question, number, voters AS other_number
  FROM (
    SELECT eavs_row_id, question, number, voters FROM expected_hits
    UNION ALL
    SELECT lo.eavs_row_id, 'turnout_mail', lo.by_mail, lo.voters
    FROM left_over lo
    JOIN (SELECT eavs_row_id, number FROM numbers WHERE question = 'mail_count' AND number >= 20) counted
      ON counted.eavs_row_id = lo.eavs_row_id
    WHERE 4 * lo.by_mail < counted.number AND 2 * coalesce(lo.all_mail, 0) < counted.number
      AND 10 * lo.voters >= 8 * (counted.number - lo.by_mail) AND 4 * lo.voters <= 5 * (counted.number - lo.by_mail)
  ) vlo
),
-- 5. above_its_limit (narrow limit_parts/allowed/with + tiny 3-question extras + voters):
limits AS (
  SELECT asked.question, regexp_replace(asked.question, concat('^', list.question, '$'), list.limit_question) AS limit_question,
    regexp_replace(asked.question, concat('^', list.question, '$'), list.with_question) AS with_question
  FROM survey_limits list JOIN (SELECT DISTINCT question FROM survey_unmarked_numbers) AS asked ON regexp_like(asked.question, concat('^', list.question, '$'))
),
limit_extras AS (
  SELECT eavs_row_id,
    max(CASE WHEN question = 'fwab_count_tot' THEN number END) AS fwab_count_tot,
    max(CASE WHEN question = 'fwab_rec_tot' THEN number END) AS fwab_rec_tot,
    max(CASE WHEN question = 'sdr_tot' THEN number END) AS sdr_tot
  FROM numbers
  WHERE question IN ('fwab_count_tot', 'fwab_rec_tot', 'sdr_tot')
  GROUP BY eavs_row_id
),
limit_voters AS (
  SELECT eavs_row_id,
    max(CASE WHEN question = 'mail_count' THEN number END) AS mail_counted,
    max(CASE WHEN question = 'mail_ret' THEN number END) AS mail_returned
  FROM survey_numbers
  WHERE question IN ('regist_tot', 'turnout_tot', 'mail_count', 'mail_ret', 'mail_trans_tot')
  GROUP BY eavs_row_id
),
above_limit_readings AS (
  SELECT part.eavs_row_id, 'above_its_limit' AS reading, part.question, part.number, min(allowed.number) AS other_number
  FROM (
    SELECT p.eavs_row_id, p."State_Abbr", p."Year", p.question, p.number, l.limit_question, l.with_question
    FROM limits l JOIN numbers p ON p.question = l.question WHERE p.number > 0
  ) part
  JOIN (
    SELECT a.eavs_row_id, a.question, a.section, a.number
    FROM (SELECT DISTINCT limit_question FROM limits) lq JOIN numbers a ON a.question = lq.limit_question
  ) allowed ON allowed.eavs_row_id = part.eavs_row_id AND allowed.question = part.limit_question
  LEFT JOIN limit_extras ex ON ex.eavs_row_id = part.eavs_row_id
  LEFT JOIN (
    SELECT a.eavs_row_id, a.question, a.number
    FROM (SELECT DISTINCT with_question FROM limits WHERE with_question IS NOT NULL) lw JOIN numbers a ON a.question = lw.with_question
  ) added ON added.eavs_row_id = part.eavs_row_id AND added.question = part.with_question
  JOIN limit_voters lv ON lv.eavs_row_id = part.eavs_row_id
  WHERE NOT (part.question = 'turnout_tot' AND allowed.question = 'regist_tot' AND part."State_Abbr" = 'ND')
    AND 10 * (part.number + coalesce(added.number, 0)) >= 11 * (
      allowed.number
      + greatest(
          CASE WHEN part.question IN ('turnout_uocava', 'count_tot', 'count_us', 'count_oc', 'rej_tot', 'rej_us', 'rej_oc') THEN coalesce(ex.fwab_count_tot, 0) ELSE 0 END,
          CASE WHEN part.question = 'turnout_uocava' THEN coalesce(ex.fwab_rec_tot, 0) ELSE 0 END
        )
      + CASE WHEN part.question = 'turnout_tot' AND allowed.question = 'regist_tot' THEN coalesce(ex.sdr_tot, 0) ELSE 0 END
    ) + 200
    AND (allowed.number > 0 OR (part."Year" >= 2008 AND (allowed.section <> 'mail' OR coalesce(greatest(lv.mail_counted, lv.mail_returned), 0) = 0)))
  GROUP BY part.eavs_row_id, part.question, part.number
),
-- 6. more_than_the_voters (SINGLE-reference more_than_half carrying all fields through usual_of_these!):
more_than_voters_readings AS (
  SELECT large.eavs_row_id, 'more_than_the_voters' AS reading, large.question, large.number, large.registered AS other_number
  FROM (
    SELECT n.eavs_row_id, n."State_Abbr", n.office_code, n.question, n.number, v.registered,
      v.registered >= 1000 AND ((n.question IN ('confnotc_tot', 'confnotc_unret') AND n.number >= 2 * v.registered)
        OR (n.question IN ('reg_tot', 'reg_valid', 'reg_updt') AND 2 * n.number >= 5 * v.registered)) AS far_above_voters,
      v.registered >= coalesce(v.ballots, 0) AND n.section NOT IN ('mail', 'confnotc', 'turnout') AND n.question NOT LIKE 'remov_oth%'
        AND (n.number >= v.registered OR n.section NOT IN ('reg', 'regtot', 'regnew', 'regdup', 'regrej', 'sdr')) AS near_voters
    FROM numbers n
    JOIN (
      SELECT eavs_row_id,
        max(CASE WHEN question = 'regist_tot' THEN number END) AS registered,
        max(CASE WHEN question = 'turnout_tot' THEN number END) AS ballots
      FROM survey_numbers WHERE question IN ('regist_tot', 'turnout_tot') GROUP BY eavs_row_id
      HAVING max(CASE WHEN question = 'regist_tot' THEN number END) > 0
    ) v ON v.eavs_row_id = n.eavs_row_id
    WHERE n.number >= 300 AND 2 * n.number >= v.registered
  ) large
  JOIN numbers other
    ON other."State_Abbr" = large."State_Abbr" AND other.office_code = large.office_code AND other.question = large.question
  WHERE large.far_above_voters OR large.near_voters
  GROUP BY large.eavs_row_id, large.question, large.number, large.registered, large.far_above_voters, large.near_voters
  HAVING count(*) >= 2
    AND ((large.far_above_voters AND large.number >= 3 * median(other.number))
      OR (large.near_voters AND large.number >= 10 * (median(other.number) + 1)))
),
-- 7. counts_other_voters (single-pass window over 3 regist_* questions, 1x scan):
counts_other_voters_readings AS (
  SELECT eavs_row_id, 'counts_other_voters' AS reading, 'regist_tot' AS question, number,
    CASE WHEN number = active THEN all_voters ELSE active END AS other_number
  FROM (
    SELECT eavs_row_id, number, active, all_voters,
      count(*) OVER (PARTITION BY "State_Abbr", "Year") AS offices,
      count(CASE WHEN number = active THEN 1 END) OVER (PARTITION BY "State_Abbr", "Year") AS only_active,
      count(CASE WHEN number = all_voters THEN 1 END) OVER (PARTITION BY "State_Abbr", "Year") AS with_inactive
    FROM (
      SELECT eavs_row_id, "State_Abbr", "Year",
        max(CASE WHEN question = 'regist_tot' THEN number END) AS number,
        max(CASE WHEN question = 'regist_actv' THEN number END) AS active,
        max(CASE WHEN question = 'regist_actv' THEN number END) + max(CASE WHEN question = 'regist_inctv' THEN number END) AS all_voters,
        max(CASE WHEN question = 'regist_inctv' THEN number END) AS inactive
      FROM numbers WHERE question IN ('regist_tot', 'regist_actv', 'regist_inctv')
      GROUP BY eavs_row_id, "State_Abbr", "Year"
    ) reg
    WHERE number IS NOT NULL AND active IS NOT NULL AND inactive IS NOT NULL
      AND inactive >= 20 AND 50 * inactive >= number
  ) w
  WHERE offices >= 5
    AND ((3 * only_active >= 2 * offices AND number = all_voters)
      OR (3 * with_inactive >= 2 * offices AND number = active))
),
-- 8. prov_countfull above_its_limit (single-pass window over 3 prov_* questions, 1x scan):
prov_limit_readings AS (
  SELECT eavs_row_id, 'above_its_limit' AS reading, 'prov_countfull' AS question, prov_countfull AS number, turnout_prov AS other_number
  FROM (
    SELECT eavs_row_id, prov_countfull, turnout_prov,
      count(CASE WHEN greatest(prov_countfull + prov_countpart, turnout_prov) > 20 THEN 1 END)
        OVER (PARTITION BY "State_Abbr", "Year") AS elig,
      count(CASE WHEN greatest(prov_countfull + prov_countpart, turnout_prov) > 20
        AND abs((prov_countfull + prov_countpart) - turnout_prov) <= greatest(20, 0.1 * greatest(prov_countfull + prov_countpart, turnout_prov)) THEN 1 END)
        OVER (PARTITION BY "State_Abbr", "Year") AS ok
    FROM (
      SELECT eavs_row_id, "State_Abbr", "Year",
        max(CASE WHEN question = 'turnout_prov' THEN number END) AS turnout_prov,
        max(CASE WHEN question = 'prov_countfull' THEN number END) AS prov_countfull,
        coalesce(max(CASE WHEN question = 'prov_countpart' THEN number END), 0) AS prov_countpart
      FROM numbers WHERE question IN ('turnout_prov', 'prov_countfull', 'prov_countpart')
      GROUP BY eavs_row_id, "State_Abbr", "Year"
      HAVING max(CASE WHEN question = 'turnout_prov' THEN number END) IS NOT NULL
        AND max(CASE WHEN question = 'prov_countfull' THEN number END) IS NOT NULL
        AND greatest(max(CASE WHEN question = 'prov_countfull' THEN number END) + coalesce(max(CASE WHEN question = 'prov_countpart' THEN number END), 0),
          max(CASE WHEN question = 'turnout_prov' THEN number END)) >= 1
    ) pp
  ) w
  WHERE elig >= 5 AND 5 * ok >= 4 * elig AND prov_countfull > 0 AND 10 * prov_countfull >= 11 * turnout_prov + 200
),
-- 9. mail_swap_reciprocal (single-pass window compliance; self-join strictly on ~200 outlier offices):
mail_swap_candidates AS (
  SELECT eavs_row_id, "State_Abbr", "Year", turnout_mail, mail_count, diff, name_line, code_line
  FROM (
    SELECT eavs_row_id, "State_Abbr", "Year", turnout_mail, mail_count, turnout_mail - mail_count AS diff,
      CAST(row_number() OVER (PARTITION BY "Year", "State_Abbr" ORDER BY regexp_replace(office_name, '[^A-Z0-9]', '', 'g'), office_code) AS BIGINT) AS name_line,
      CAST(row_number() OVER (PARTITION BY "Year", "State_Abbr" ORDER BY office_code, office_name) AS BIGINT) AS code_line,
      count(CASE WHEN greatest(turnout_mail, mail_count) > 20 THEN 1 END) OVER (PARTITION BY "State_Abbr", "Year") AS elig,
      count(CASE WHEN greatest(turnout_mail, mail_count) > 20 AND abs(turnout_mail - mail_count) <= greatest(20, 0.1 * greatest(turnout_mail, mail_count)) THEN 1 END) OVER (PARTITION BY "State_Abbr", "Year") AS ok
    FROM (
      SELECT eavs_row_id, "State_Abbr", "Year",
        split_part(eavs_row_id, '|', 3) AS office_code,
        upper(split_part(eavs_row_id, '|', 4)) AS office_name,
        max(CASE WHEN question = 'turnout_mail' THEN number END) AS turnout_mail,
        max(CASE WHEN question = 'mail_count' THEN number END) AS mail_count
      FROM numbers WHERE question IN ('turnout_mail', 'mail_count')
      GROUP BY eavs_row_id, "State_Abbr", "Year"
      HAVING max(CASE WHEN question = 'turnout_mail' THEN number END) IS NOT NULL
        AND max(CASE WHEN question = 'mail_count' THEN number END) IS NOT NULL
    ) mp
  ) ranked
  WHERE elig >= 5 AND 5 * ok >= 4 * elig
    AND turnout_mail > 0 AND mail_count > 0
    AND abs(diff) >= 200 AND 4 * abs(diff) >= least(turnout_mail, mail_count)
),
mail_swaps AS (
  SELECT a.eavs_row_id, a.mail_count, b.mail_count AS other_mail_count
  FROM mail_swap_candidates a
  JOIN mail_swap_candidates b
    ON b."Year" = a."Year" AND b."State_Abbr" = a."State_Abbr" AND b.eavs_row_id <> a.eavs_row_id
  WHERE (abs(a.name_line - b.name_line) <= 6 OR abs(a.code_line - b.code_line) <= 6)
    AND 20 * abs(a.diff + b.diff) <= greatest(abs(a.diff), abs(b.diff))
    AND a.diff * b.diff < 0
    AND abs(a.mail_count - b.turnout_mail) <= greatest(20, 0.1 * greatest(a.mail_count, b.turnout_mail))
    AND abs(b.mail_count - a.turnout_mail) <= greatest(20, 0.1 * greatest(b.mail_count, a.turnout_mail))
  QUALIFY row_number() OVER (PARTITION BY a.eavs_row_id ORDER BY abs(a.diff + b.diff), b.eavs_row_id) = 1
),
-- 10. Death checks (single-pass death_ratios with inline window death_low_baseline, CROSS JOIN for swap sides):
died AS (
  SELECT county_fips, "Year", 2 * deaths AS deaths_2yr FROM county_deaths
  UNION ALL
  SELECT county_fips, 2010, sum(deaths) AS deaths_2yr FROM county_deaths WHERE "Year" IN (2008, 2012) GROUP BY county_fips HAVING count(*) = 2
),
single_counties AS (
  SELECT code.eavs_row_id, CAST(split_part(code.eavs_row_id, '|', 1) AS BIGINT) AS "Year",
    split_part(code.eavs_row_id, '|', 2) AS "State_Abbr",
    split_part(code.eavs_row_id, '|', 3) AS office_code,
    upper(split_part(code.eavs_row_id, '|', 4)) AS office_name,
    code.county_fips_2022
  FROM survey_place_codes code
  WHERE code.county_fips_2022 IS NOT NULL
    AND split_part(code.eavs_row_id, '|', 5) = '1'
    AND NOT (split_part(code.eavs_row_id, '|', 2) = 'CT' AND CAST(split_part(code.eavs_row_id, '|', 1) AS BIGINT) < 2022)
  QUALIFY count(*) OVER (PARTITION BY split_part(code.eavs_row_id, '|', 1), code.county_fips_2022) = 1
),
death_ratios AS (
  SELECT sc.eavs_row_id, sc."Year", sc."State_Abbr", sc.office_code, sc.office_name, sc.county_fips_2022,
    dn.remov_death, died.deaths_2yr, dn.remov_tot,
    lag(dn.remov_death) OVER (PARTITION BY sc.county_fips_2022 ORDER BY sc."Year") AS prior_remov_death,
    lag(died.deaths_2yr) OVER (PARTITION BY sc.county_fips_2022 ORDER BY sc."Year") AS prior_deaths_2yr,
    lag(sc."Year") OVER (PARTITION BY sc.county_fips_2022 ORDER BY sc."Year") AS prior_year,
    CAST(row_number() OVER (PARTITION BY sc."Year", sc."State_Abbr" ORDER BY regexp_replace(sc.office_name, '[^A-Z0-9]', '', 'g'), sc.office_code) AS BIGINT) AS name_line,
    CAST(row_number() OVER (PARTITION BY sc."Year", sc."State_Abbr" ORDER BY sc.office_code, sc.office_name) AS BIGINT) AS code_line,
    count(CASE WHEN died.deaths_2yr >= 100 THEN 1 END) OVER (PARTITION BY sc."State_Abbr", sc."Year") AS dlb_cnt,
    count(CASE WHEN died.deaths_2yr >= 100 AND dn.remov_death < 0.45 * died.deaths_2yr THEN 1 END) OVER (PARTITION BY sc."State_Abbr", sc."Year") AS dlb_low
  FROM single_counties sc
  JOIN died ON died.county_fips = sc.county_fips_2022 AND died."Year" = sc."Year"
  JOIN (
    SELECT eavs_row_id,
      max(CASE WHEN question = 'remov_death' THEN number END) AS remov_death,
      max(CASE WHEN question = 'remov_tot' THEN number END) AS remov_tot
    FROM numbers WHERE question IN ('remov_death', 'remov_tot')
    GROUP BY eavs_row_id
    HAVING max(CASE WHEN question = 'remov_death' THEN number END) IS NOT NULL
  ) dn ON dn.eavs_row_id = sc.eavs_row_id
  WHERE died.deaths_2yr > 0
),
namesake_fips AS (
  SELECT * FROM (VALUES
    ('29189', '29510'), ('24005', '24510'),
    ('51059', '51600'), ('51067', '51620'), ('51159', '51760'), ('51161', '51770')
  ) AS pairs (fips_a, fips_b)
),
death_swaps AS (
  SELECT a.eavs_row_id AS a_id, a.remov_death AS a_num, a.deaths_2yr AS a_deaths,
    b.eavs_row_id AS b_id, b.remov_death AS b_num, b.deaths_2yr AS b_deaths
  FROM (SELECT * FROM death_ratios WHERE NOT (dlb_cnt >= 5 AND 5 * dlb_low >= dlb_cnt) AND deaths_2yr >= 100 AND remov_death > 1.8 * deaths_2yr AND remov_tot IS NOT NULL) a
  JOIN (SELECT * FROM death_ratios WHERE deaths_2yr >= 100 AND remov_death < 0.45 * deaths_2yr AND remov_tot IS NOT NULL) b
    ON b."Year" = a."Year" AND b."State_Abbr" = a."State_Abbr" AND b.eavs_row_id <> a.eavs_row_id
  WHERE b.remov_death BETWEEN 0.5 * a.deaths_2yr AND 1.2 * a.deaths_2yr
    AND a.remov_death BETWEEN 0.5 * b.deaths_2yr AND 1.2 * b.deaths_2yr
    AND ((a.remov_tot > b.remov_tot AND a.deaths_2yr < b.deaths_2yr) OR (a.remov_tot < b.remov_tot AND a.deaths_2yr > b.deaths_2yr))
    AND (
      abs(a.name_line - b.name_line) <= 6 OR abs(a.code_line - b.code_line) <= 6
      OR EXISTS (SELECT 1 FROM namesake_fips nf WHERE (a.county_fips_2022 = nf.fips_a AND b.county_fips_2022 = nf.fips_b) OR (a.county_fips_2022 = nf.fips_b AND b.county_fips_2022 = nf.fips_a))
      OR (
        regexp_replace(a.office_name, '\s+(CITY|COUNTY|PARISH)$', '') = regexp_replace(b.office_name, '\s+(CITY|COUNTY|PARISH)$', '')
        AND CASE WHEN regexp_like(a.office_name, ' (CITY|COUNTY|PARISH)$') THEN regexp_replace(a.office_name, '^.* ', '') ELSE '' END IN ('CITY', 'COUNTY', 'PARISH')
        AND CASE WHEN regexp_like(b.office_name, ' (CITY|COUNTY|PARISH)$') THEN regexp_replace(b.office_name, '^.* ', '') ELSE '' END IN ('CITY', 'COUNTY', 'PARISH')
        AND CASE WHEN regexp_like(a.office_name, ' (CITY|COUNTY|PARISH)$') THEN regexp_replace(a.office_name, '^.* ', '') ELSE '' END
          <> CASE WHEN regexp_like(b.office_name, ' (CITY|COUNTY|PARISH)$') THEN regexp_replace(b.office_name, '^.* ', '') ELSE '' END
      )
    )
),
-- 11. Machine checks (single-pass machines for code_as_number + direct join for too_many_machines):
machines AS (
  SELECT eavs_row_id, "State_Abbr", "Year", question, number
  FROM numbers WHERE regexp_like(question, '(_count[0-9]|^vrs_count)$')
),
codes AS (
  SELECT machines."State_Abbr", machines."Year", code.code, count(DISTINCT CASE WHEN machines.number = code.code THEN machines.eavs_row_id END) AS offices
  FROM machines JOIN (VALUES (77), (88), (99)) AS code (code) ON machines.number BETWEEN code.code - 10 AND code.code + 10
  WHERE machines."Year" >= 2018
  GROUP BY machines."State_Abbr", machines."Year", code.code
  HAVING count(DISTINCT CASE WHEN machines.number = code.code THEN machines.eavs_row_id END) >= 4
    AND 3 * count(CASE WHEN machines.number = code.code THEN 1 END) >= count(CASE WHEN machines.number <> code.code THEN 1 END)
),
-- 12. total_below_a_part & part_is_the_total (single-pass UNION ALL, zero numbers x numbers self-join):
tbp_lists AS (
  SELECT total, question, TRY_CAST(first_year AS BIGINT) AS first_year, TRY_CAST(last_year AS BIGINT) AS last_year
  FROM survey_lists WHERE question <> 'regist_inctv'
),
total_below_part_readings AS (
  SELECT eavs_row_id, 'total_below_a_part' AS reading, total AS question,
    max(CASE WHEN is_total THEN number END) AS number,
    max(CASE WHEN NOT is_total THEN number END) AS other_number
  FROM (
    SELECT n.eavs_row_id, dt.total, n.number, TRUE AS is_total
    FROM (SELECT DISTINCT total FROM tbp_lists) dt JOIN numbers n ON n.question = dt.total
    UNION ALL
    SELECT n.eavs_row_id, l.total, n.number, FALSE AS is_total
    FROM tbp_lists l JOIN numbers n ON n.question = l.question
    WHERE n.number > 0
      AND (l.first_year IS NULL OR n."Year" >= l.first_year)
      AND (l.last_year IS NULL OR n."Year" <= l.last_year)
  ) combined
  GROUP BY eavs_row_id, total
  HAVING max(CASE WHEN is_total THEN number END) IS NOT NULL
    AND max(CASE WHEN NOT is_total THEN number END) IS NOT NULL
    AND max(CASE WHEN NOT is_total THEN number END) > max(CASE WHEN is_total THEN number END)
),
pit_lists AS (
  SELECT total, list, question, TRY_CAST(first_year AS BIGINT) AS first_year, TRY_CAST(last_year AS BIGINT) AS last_year
  FROM survey_lists
  WHERE adds_up AND question NOT IN ('turnout_allmail', 'count_oth')
    AND total NOT IN ('prov_rej', 'prov_tot', 'regist_tot')
    AND NOT (total = 'reg_tot' AND list = 'kind')
),
pit_whole AS (
  SELECT eavs_row_id, total, list,
    max(CASE WHEN is_total THEN number END) AS number,
    sum(CASE WHEN NOT is_total THEN number END) AS parts,
    max(CASE WHEN NOT is_total THEN number END) AS largest
  FROM (
    SELECT n.eavs_row_id, tl.total, tl.list, n.number, TRUE AS is_total
    FROM (SELECT DISTINCT total, list FROM pit_lists) tl JOIN numbers n ON n.question = tl.total
    WHERE n.number >= 100
    UNION ALL
    SELECT n.eavs_row_id, l.total, l.list, n.number, FALSE AS is_total
    FROM pit_lists l JOIN numbers n ON n.question = l.question
    WHERE n.number > 0
      AND (l.first_year IS NULL OR n."Year" >= l.first_year)
      AND (l.last_year IS NULL OR n."Year" <= l.last_year)
  ) combined
  GROUP BY eavs_row_id, total, list
  HAVING max(CASE WHEN is_total THEN number END) IS NOT NULL
    AND max(CASE WHEN NOT is_total THEN number END) = max(CASE WHEN is_total THEN number END)
    AND sum(CASE WHEN NOT is_total THEN number END) - max(CASE WHEN is_total THEN number END)
      >= greatest(20, 0.01 * max(CASE WHEN is_total THEN number END))
),
readings AS (
  SELECT eavs_row_id, reading, question, number, other_number FROM voters_left_over_readings
  UNION ALL
  SELECT eavs_row_id, reading, question, number, other_number FROM far_below_readings
  UNION ALL
  SELECT eavs_row_id, reading, question, number, other_number FROM total_below_part_readings
  UNION ALL
  SELECT eavs_row_id, reading, question, number, other_number FROM above_limit_readings
  UNION ALL
  SELECT eavs_row_id, reading, question, number, other_number FROM voters_as_places_readings
  UNION ALL
  SELECT eavs_row_id, reading, question, number, other_number FROM overseas_readings
  UNION ALL
  -- Direct zero-GROUP-BY join for nobody_removed:
  SELECT n.eavs_row_id, 'nobody_removed', n.question, n.number, r.number
  FROM (SELECT eavs_row_id, question, number FROM numbers WHERE question = 'remov_tot' AND number = 0) n
  JOIN (SELECT eavs_row_id, number FROM survey_numbers WHERE question = 'regist_tot' AND number >= 5000) r
    ON r.eavs_row_id = n.eavs_row_id
  UNION ALL
  SELECT eavs_row_id, reading, question, number, other_number FROM more_than_voters_readings
  UNION ALL
  SELECT eavs_row_id, reading, question, number, other_number FROM counts_other_voters_readings
  UNION ALL
  SELECT eavs_row_id, 'voters_twice', 'turnout_allmail', all_mail, by_mail
  FROM survey_ways_of_voting
  WHERE all_mail >= 20 AND by_mail >= 20 AND added - ballots >= 20 AND 20 * added >= 21 * ballots
    AND 20 * abs(ballots - (added - least(all_mail, by_mail))) <= ballots + 400
  UNION ALL
  SELECT ways.eavs_row_id, 'everyone_on_election_day', 'turnout_ed', ways.election_day, coalesce(others.number, 0)
  FROM survey_ways_of_voting ways
  LEFT JOIN (
    SELECT eavs_row_id, sum(number) AS number FROM numbers WHERE question IN ('mail_count', 'count_tot', 'prov_countfull') GROUP BY eavs_row_id
  ) AS others ON others.eavs_row_id = ways.eavs_row_id
  WHERE ways.election_day = ways.ballots
    AND (ways.ballots >= 1000 OR (ways.ballots >= 100 AND others.number >= 20))
  UNION ALL
  SELECT eavs_row_id, 'mail_swap_reciprocal', 'mail_count', mail_count, other_mail_count FROM mail_swaps
  UNION ALL
  SELECT eavs_row_id, reading, question, number, other_number FROM prov_limit_readings
  UNION ALL
  SELECT d.eavs_row_id, 'remov_death_above_deaths', 'remov_death', d.remov_death, d.deaths_2yr
  FROM death_ratios d
  WHERE d.remov_death > 2.2 * d.deaths_2yr + 50
    AND d.prior_year = d."Year" - 2 AND d.prior_deaths_2yr > 0 AND d.prior_remov_death >= 0.4 * d.prior_deaths_2yr
    AND coalesce(d.remov_tot, d.remov_death) >= d.remov_death
  UNION ALL
  SELECT DISTINCT
    CASE WHEN side.s = 1 THEN ds.a_id ELSE ds.b_id END,
    'remov_death_swapped', 'remov_death',
    CASE WHEN side.s = 1 THEN ds.a_num ELSE ds.b_num END,
    CASE WHEN side.s = 1 THEN ds.a_deaths ELSE ds.b_deaths END
  FROM death_swaps ds CROSS JOIN (VALUES (1), (2)) AS side (s)
  UNION ALL
  -- Direct zero-GROUP-BY join for too_many_machines:
  SELECT m.eavs_row_id, 'too_many_machines', m.question, m.number, b.number
  FROM (SELECT eavs_row_id, question, number FROM machines WHERE number >= 200) m
  JOIN (SELECT eavs_row_id, number FROM survey_numbers WHERE question = 'turnout_tot' AND number > 0) b
    ON b.eavs_row_id = m.eavs_row_id
  WHERE 25 * m.number > b.number
  UNION ALL
  SELECT machines.eavs_row_id, 'code_as_number', machines.question, machines.number, codes.offices
  FROM codes JOIN machines ON machines."State_Abbr" = codes."State_Abbr" AND machines."Year" = codes."Year" AND machines.number = codes.code
  UNION ALL
  SELECT eavs_row_id, 'a_fraction', question, number, floor(number) FROM numbers WHERE number <> floor(number)
  UNION ALL
  SELECT whole.eavs_row_id, 'part_is_the_total', part.question, part.number, whole.parts
  FROM pit_whole whole
  JOIN pit_lists lists ON lists.total = whole.total AND lists.list = whole.list
  JOIN numbers part ON part.eavs_row_id = whole.eavs_row_id AND part.question = lists.question AND part.number = whole.number AND part.number >= 100
  LEFT JOIN survey_ways_of_voting ways ON ways.eavs_row_id = whole.eavs_row_id
  LEFT JOIN offered ON offered."Year" = part."Year" AND offered."State_Abbr" = part."State_Abbr"
  WHERE (lists.first_year IS NULL OR part."Year" >= lists.first_year)
    AND (lists.last_year IS NULL OR part."Year" <= lists.last_year)
    AND NOT (part.question = 'turnout_mail' AND (coalesce(ways.all_mail, 0) > 0 OR coalesce(offered.all_mail, false)))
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
