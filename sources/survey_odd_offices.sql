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
  FROM survey_ways_of_voting WHERE ballots > 0 GROUP BY "Year", "State_Abbr"
),
-- Voters who aren't under any way of voting, in offices that answered for each way that half of the state's offices give.
left_over AS (
  SELECT ways.*, ways.ballots - ways.added AS voters, offered.early AS early_offered, offered.by_mail AS mail_offered,
    ways."Year" <> 2020 AND ways.by_mail IS NOT NULL AND (ways.early IS NOT NULL OR offered.nobody_early) AS nothing_blank
  FROM survey_ways_of_voting ways JOIN offered ON offered."Year" = ways."Year" AND offered."State_Abbr" = ways."State_Abbr"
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
-- Provisional compliance: states where at least four in five offices with > 20 provisional ballots/voters align Section E and Section F.
prov_pairs AS (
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
),
prov_compliant AS (
  SELECT "State_Abbr", "Year"
  FROM prov_pairs
  WHERE greatest(prov_countfull + prov_countpart, turnout_prov) > 20
  GROUP BY "State_Abbr", "Year"
  HAVING count(*) >= 5
    AND 5 * count(CASE WHEN abs((prov_countfull + prov_countpart) - turnout_prov) <= greatest(20, 0.1 * greatest(prov_countfull + prov_countpart, turnout_prov)) THEN 1 END) >= 4 * count(*)
),
mail_agree_pairs AS (
  SELECT eavs_row_id, "State_Abbr", "Year",
    split_part(eavs_row_id, '|', 3) AS office_code,
    upper(split_part(eavs_row_id, '|', 4)) AS office_name,
    max(CASE WHEN question = 'turnout_mail' THEN number END) AS turnout_mail,
    max(CASE WHEN question = 'mail_count' THEN number END) AS mail_count
  FROM numbers WHERE question IN ('turnout_mail', 'mail_count')
  GROUP BY eavs_row_id, "State_Abbr", "Year"
  HAVING max(CASE WHEN question = 'turnout_mail' THEN number END) IS NOT NULL
    AND max(CASE WHEN question = 'mail_count' THEN number END) IS NOT NULL
),
mail_compliant AS (
  SELECT "State_Abbr", "Year"
  FROM mail_agree_pairs
  WHERE greatest(turnout_mail, mail_count) > 20
  GROUP BY "State_Abbr", "Year"
  HAVING count(*) >= 5
    AND 5 * count(CASE WHEN abs(turnout_mail - mail_count) <= greatest(20, 0.1 * greatest(turnout_mail, mail_count)) THEN 1 END) >= 4 * count(*)
),
mail_swap_pairs AS (
  SELECT mp.eavs_row_id, mp."State_Abbr", mp."Year", mp.turnout_mail, mp.mail_count,
    mp.turnout_mail - mp.mail_count AS diff,
    CAST(row_number() OVER (PARTITION BY mp."Year", mp."State_Abbr" ORDER BY regexp_replace(mp.office_name, '[^A-Z0-9]', '', 'g'), mp.office_code) AS BIGINT) AS name_line,
    CAST(row_number() OVER (PARTITION BY mp."Year", mp."State_Abbr" ORDER BY mp.office_code, mp.office_name) AS BIGINT) AS code_line
  FROM mail_agree_pairs mp JOIN mail_compliant mc ON mc."State_Abbr" = mp."State_Abbr" AND mc."Year" = mp."Year"
),
-- Two-year county deaths (2010 interpolated from 2008 and 2012 because Census omitted 2010 by county).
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
    rd.number AS remov_death, died.deaths_2yr, rt.number AS remov_tot,
    lag(rd.number) OVER (PARTITION BY sc.county_fips_2022 ORDER BY sc."Year") AS prior_remov_death,
    lag(died.deaths_2yr) OVER (PARTITION BY sc.county_fips_2022 ORDER BY sc."Year") AS prior_deaths_2yr,
    lag(sc."Year") OVER (PARTITION BY sc.county_fips_2022 ORDER BY sc."Year") AS prior_year,
    CAST(row_number() OVER (PARTITION BY sc."Year", sc."State_Abbr" ORDER BY regexp_replace(sc.office_name, '[^A-Z0-9]', '', 'g'), sc.office_code) AS BIGINT) AS name_line,
    CAST(row_number() OVER (PARTITION BY sc."Year", sc."State_Abbr" ORDER BY sc.office_code, sc.office_name) AS BIGINT) AS code_line
  FROM single_counties sc
  JOIN died ON died.county_fips = sc.county_fips_2022 AND died."Year" = sc."Year"
  JOIN numbers rd ON rd.eavs_row_id = sc.eavs_row_id AND rd.question = 'remov_death'
  LEFT JOIN numbers rt ON rt.eavs_row_id = sc.eavs_row_id AND rt.question = 'remov_tot'
  WHERE died.deaths_2yr > 0
),
namesake_fips AS (
  -- Bedford City (51515) merged into Bedford County (51019) in 2013 and maps to 51019 in eavs_geo_bridge.
  SELECT * FROM (VALUES
    ('29189', '29510'), ('24005', '24510'),
    ('51059', '51600'), ('51067', '51620'), ('51159', '51760'), ('51161', '51770')
  ) AS pairs (fips_a, fips_b)
),
death_low_baseline AS (
  -- Skip state-years where at least 20% of counties (deaths_2yr >= 100, >= 5 counties) report
  -- remov_death below 0.45x two-year deaths (e.g., partial-window 2006 MO/NM submissions),
  -- using a window-free scan so DataFusion stays comfortably inside the 4 GB spill pool.
  SELECT sc."State_Abbr", sc."Year"
  FROM single_counties sc
  JOIN died ON died.county_fips = sc.county_fips_2022 AND died."Year" = sc."Year"
  JOIN numbers rd ON rd.eavs_row_id = sc.eavs_row_id AND rd.question = 'remov_death'
  WHERE died.deaths_2yr >= 100
  GROUP BY sc."State_Abbr", sc."Year"
  HAVING count(*) >= 5 AND 5 * count(CASE WHEN rd.number < 0.45 * died.deaths_2yr THEN 1 END) >= count(*)
),
death_swaps AS (
  SELECT a.eavs_row_id AS a_id, a.remov_death AS a_num, a.deaths_2yr AS a_deaths,
    b.eavs_row_id AS b_id, b.remov_death AS b_num, b.deaths_2yr AS b_deaths
  FROM death_ratios a JOIN death_ratios b
    ON b."Year" = a."Year" AND b."State_Abbr" = a."State_Abbr" AND b.eavs_row_id <> a.eavs_row_id
  LEFT JOIN death_low_baseline dlb ON dlb."State_Abbr" = a."State_Abbr" AND dlb."Year" = a."Year"
  WHERE dlb."State_Abbr" IS NULL
    AND a.deaths_2yr >= 100 AND b.deaths_2yr >= 100
    AND a.remov_death > 1.8 * a.deaths_2yr AND b.remov_death < 0.45 * b.deaths_2yr
    AND b.remov_death BETWEEN 0.5 * a.deaths_2yr AND 1.2 * a.deaths_2yr
    AND a.remov_death BETWEEN 0.5 * b.deaths_2yr AND 1.2 * b.deaths_2yr
    AND a.remov_tot IS NOT NULL AND b.remov_tot IS NOT NULL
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
mail_swaps AS (
  SELECT a.eavs_row_id, a.mail_count, b.mail_count AS other_mail_count
  FROM mail_swap_pairs a JOIN mail_swap_pairs b
    ON b."Year" = a."Year" AND b."State_Abbr" = a."State_Abbr" AND b.eavs_row_id <> a.eavs_row_id
  WHERE (abs(a.name_line - b.name_line) <= 6 OR abs(a.code_line - b.code_line) <= 6)
    AND a.turnout_mail > 0 AND a.mail_count > 0 AND b.turnout_mail > 0 AND b.mail_count > 0
    AND abs(a.diff) >= 200 AND abs(b.diff) >= 200
    AND 4 * abs(a.diff) >= least(a.turnout_mail, a.mail_count)
    AND 4 * abs(b.diff) >= least(b.turnout_mail, b.mail_count)
    AND 20 * abs(a.diff + b.diff) <= greatest(abs(a.diff), abs(b.diff))
    AND a.diff * b.diff < 0
    AND abs(a.mail_count - b.turnout_mail) <= greatest(20, 0.1 * greatest(a.mail_count, b.turnout_mail))
    AND abs(b.mail_count - a.turnout_mail) <= greatest(20, 0.1 * greatest(b.mail_count, a.turnout_mail))
  QUALIFY row_number() OVER (PARTITION BY a.eavs_row_id ORDER BY abs(a.diff + b.diff), b.eavs_row_id) = 1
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
    AND (TRY_CAST(lists.first_year AS BIGINT) IS NULL OR part."Year" >= TRY_CAST(lists.first_year AS BIGINT))
    AND (TRY_CAST(lists.last_year AS BIGINT) IS NULL OR part."Year" <= TRY_CAST(lists.last_year AS BIGINT))
  GROUP BY total.eavs_row_id, total.question
  UNION ALL
  -- More than another answer allows, such as more ballots counted than came back.
  SELECT part.eavs_row_id, 'above_its_limit', part.question, part.number, min(allowed.number)
  FROM limits JOIN numbers part ON part.question = limits.question
  JOIN numbers allowed ON allowed.eavs_row_id = part.eavs_row_id AND allowed.question = limits.limit_question
  LEFT JOIN numbers write_in ON write_in.eavs_row_id = part.eavs_row_id AND write_in.question = 'fwab_count_tot' AND part.question IN ('turnout_uocava', 'count_tot', 'count_us', 'count_oc', 'rej_tot', 'rej_us', 'rej_oc')
  -- Someone whose write-in ballot arrived has voted, whether or not the ballot was counted.
  LEFT JOIN numbers arrived ON arrived.eavs_row_id = part.eavs_row_id AND arrived.question = 'fwab_rec_tot' AND part.question = 'turnout_uocava'
  LEFT JOIN numbers sdr ON sdr.eavs_row_id = part.eavs_row_id AND sdr.question = 'sdr_tot' AND part.question = 'turnout_tot' AND allowed.question = 'regist_tot'
  LEFT JOIN numbers added ON added.eavs_row_id = part.eavs_row_id AND added.question = limits.with_question
  JOIN voters ON voters.eavs_row_id = part.eavs_row_id
  -- The tables already read 0 mail ballots sent or returned as no answer where the office counted some.
  -- North Dakota has no voter registration, and same-day registrants can raise turnout above pre-election regist_tot.
  WHERE part.number > 0 AND NOT (part.question = 'turnout_tot' AND allowed.question = 'regist_tot' AND part."State_Abbr" = 'ND')
    AND 10 * (part.number + coalesce(added.number, 0)) >= 11 * (allowed.number + greatest(coalesce(write_in.number, 0), coalesce(arrived.number, 0)) + coalesce(sdr.number, 0)) + 200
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
  FROM survey_ways_of_voting WHERE all_mail >= 20 AND by_mail >= 20 AND added - ballots >= 20 AND 20 * added >= 21 * ballots
    AND 20 * abs(ballots - (added - least(all_mail, by_mail))) <= ballots + 400
  UNION ALL
  -- All ballots filed a second time as Election Day voters, next to ballots of another kind. Every office of 1,000 ballots has absentee voters.
  SELECT ways.eavs_row_id, 'everyone_on_election_day', 'turnout_ed', ways.election_day, coalesce(others.number, 0)
  FROM survey_ways_of_voting ways LEFT JOIN (
    SELECT eavs_row_id, sum(number) AS number FROM numbers WHERE question IN ('mail_count', 'count_tot', 'prov_countfull') GROUP BY eavs_row_id
  ) AS others ON others.eavs_row_id = ways.eavs_row_id
  WHERE ways.election_day = ways.ballots
    AND (ways.ballots >= 1000 OR (ways.ballots >= 100 AND others.number >= 20))
  UNION ALL
  -- Cross-section reciprocal-cancellation swap proof: turnout_mail vs mail_count across near pairs (step <= 6)
  -- in states where >= 80% of counties with > 20 mail ballots/voters agree within +/-10%.
  SELECT eavs_row_id, 'mail_swap_reciprocal', 'mail_count', mail_count, other_mail_count
  FROM mail_swaps
  UNION ALL
  -- Counted provisional ballots exceeding provisional voters in states where at least four in five offices align both.
  SELECT p.eavs_row_id, 'above_its_limit', 'prov_countfull', p.prov_countfull, p.turnout_prov
  FROM prov_pairs p JOIN prov_compliant c ON c."State_Abbr" = p."State_Abbr" AND c."Year" = p."Year"
  WHERE p.prov_countfull > 0 AND 10 * p.prov_countfull >= 11 * p.turnout_prov + 200
  UNION ALL
  -- Backlog-adjusted county death bound: removals for death over 2.2x two-year deaths + 50 after a normal prior cycle.
  SELECT d.eavs_row_id, 'remov_death_above_deaths', 'remov_death', d.remov_death, d.deaths_2yr
  FROM death_ratios d
  WHERE d.remov_death > 2.2 * d.deaths_2yr + 50
    AND d.prior_year = d."Year" - 2 AND d.prior_deaths_2yr > 0 AND d.prior_remov_death >= 0.4 * d.prior_deaths_2yr
    AND coalesce(d.remov_tot, d.remov_death) >= d.remov_death
  UNION ALL
  -- Reciprocal county-death swap proof: one jurisdiction exceeds 1.8x deaths while its pair drops below 0.45x, and swapping fits both.
  SELECT a_id, 'remov_death_swapped', 'remov_death', a_num, a_deaths FROM death_swaps
  UNION
  SELECT b_id, 'remov_death_swapped', 'remov_death', b_num, b_deaths FROM death_swaps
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
  -- The total filed as one of its parts, next to other parts (>= 100 total, >= 1% and >= 20 in other parts).
  SELECT whole.eavs_row_id, 'part_is_the_total', part.question, part.number, whole.parts
  FROM (
    SELECT total.eavs_row_id, lists.total, lists.list, total.number, sum(part.number) AS parts, max(part.number) AS largest
    FROM survey_lists lists JOIN numbers part ON part.question = lists.question
    JOIN numbers total ON total.eavs_row_id = part.eavs_row_id AND total.question = lists.total
    -- All-mail states file one voter under two ways of voting.
    WHERE lists.adds_up AND lists.question NOT IN ('turnout_allmail', 'count_oth') AND total.number >= 100 AND part.number > 0
      AND lists.total NOT IN ('prov_rej', 'prov_tot', 'regist_tot') AND NOT (lists.total = 'reg_tot' AND lists.list = 'kind')
      AND (TRY_CAST(lists.first_year AS BIGINT) IS NULL OR total."Year" >= TRY_CAST(lists.first_year AS BIGINT))
      AND (TRY_CAST(lists.last_year AS BIGINT) IS NULL OR total."Year" <= TRY_CAST(lists.last_year AS BIGINT))
    GROUP BY total.eavs_row_id, lists.total, lists.list, total.number
  ) AS whole JOIN survey_lists lists ON lists.total = whole.total AND lists.list = whole.list
  JOIN numbers part ON part.eavs_row_id = whole.eavs_row_id AND part.question = lists.question AND part.number = whole.number AND part.number >= 100
  LEFT JOIN survey_ways_of_voting ways ON ways.eavs_row_id = whole.eavs_row_id
  LEFT JOIN offered ON offered."Year" = part."Year" AND offered."State_Abbr" = part."State_Abbr"
  WHERE whole.largest = whole.number
    AND whole.parts - whole.number >= greatest(20, 0.01 * whole.number)
    AND lists.question NOT IN ('turnout_allmail', 'count_oth')
    AND (TRY_CAST(lists.first_year AS BIGINT) IS NULL OR part."Year" >= TRY_CAST(lists.first_year AS BIGINT))
    AND (TRY_CAST(lists.last_year AS BIGINT) IS NULL OR part."Year" <= TRY_CAST(lists.last_year AS BIGINT))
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
