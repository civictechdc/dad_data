-- Every survey row with its county in the 2020 and 2022 county versions. A city that crosses a county
-- line has the county where most of its people live. Its numbers are as filed,
-- except where the state's own count takes the place of the survey's, and that zero ballots from 30 or
-- more registered voters is an unanswered question, not a count. Neither is zero registered voters,
-- except in New Hampshire, which lists townships where nobody lives. A total of 0 with
-- parts above 0 is unanswered too, and so is a 0 in a state where no place, or only one, has more. A reason for taking voters off the list
-- can be a real 0 everywhere, as in a state that a court told to stop, so a 0 there is unanswered only
-- when the state gave no reasons at all, and the same goes for mail ballots turned away. Nobody dying
-- is never real, and neither is nobody taken off a list of more than 20,000 voters, no mail ballot counted
-- where 100 came back and weren't all turned away, none turned away out of more than 10,000, or no poll
-- worker or polling place for 300 voters in person. When ballots were cast in no way at all, or 100 mail
-- ballots were counted and nobody voted by mail, the 0 is unanswered too, and so are no poll workers next
-- to unanswered ballots. Notices are sent everywhere or nowhere, so a 0 is unanswered where at most one
-- place in twenty has more.
-- Nor are poll workers when 94% of a state's places file the same multiple of their precincts or
-- polling places, such as 4 each: that was worked out, not counted. Reasons for removals that add up
-- to more than the removals can't be right either.
-- No voters on Election Day or by mail is real where every voter gets a mail ballot, and those are
-- counted apart. No early voters is real in many states, but not in Indiana or South Dakota.
-- `wrong_*` matches the names of the columns that can't be right: on the row itself, or when added
-- up for its county or state. Numbers on each other's rows still add up.
-- `voters` is how much an office counts in its county or state: its registered voters, or else its
-- ballots. An office that gave neither has its last survey's number, or its next one's. It has none if
-- it's gone: it never gave a number again, or in the newest survey a place of the same name did, as when
-- a town becomes a village.
WITH worker_ratios AS (
  SELECT "Year", "State_Abbr", nullif(pworker_tot, 0) / nullif(precinct_tot, 0) AS per_precinct,
         nullif(pworker_tot, 0) / nullif(coalesce(pollplace_ed_tot, pollplace_tot), 0) AS per_place
  FROM timeseries
), worker_minimums AS (
  SELECT "Year", "State_Abbr",
         count(per_precinct) >= 10 AND percentile_cont(0.03) WITHIN GROUP (ORDER BY per_precinct) = percentile_cont(0.97) WITHIN GROUP (ORDER BY per_precinct)
           OR count(per_place) >= 10 AND percentile_cont(0.03) WITHIN GROUP (ORDER BY per_place) = percentile_cont(0.97) WITHIN GROUP (ORDER BY per_place) AS workers_are_minimum
  FROM worker_ratios
  GROUP BY "Year", "State_Abbr"
), placed AS (
  SELECT t.*, m.workers_are_minimum IS TRUE AS workers_are_minimum, b.canonical_geo_id, b.geo_resolution, b.regist_tot_jump_flag,
         CASE WHEN b.eavs_row_id IS NULL THEN t.county_fips ELSE coalesce(b.county_fips_2022, c.county_fips_2022) END AS county_fips_2022,
         CASE WHEN b.eavs_row_id IS NULL THEN t.county_fips ELSE coalesce(b.county_fips_2020, c.county_fips_2022) END AS county_fips_2020,
         -- The corrections mark both answers as inconsistent. Keep them here so
         -- survey_unanswered_numbers can still distinguish them from missing answers.
         (t.regist_tot >= 0 AND t.regist_actv > t.regist_tot) IS TRUE AS registration_conflict,
         -- The largest number of voters taken off the list for any one reason.
         greatest(t.remov_moved, t.remov_death, t.remov_convic, t.remov_novote) AS removed_most,
         -- The same for mail ballots turned away.
         greatest(t.mail_rej_late, t.mail_rej_novotersign, t.mail_rej_nomatchsign) AS rejected_most,
         greatest(t.prov_tot, t.prov_countfull, t.prov_countpart, t.prov_rej) AS provisional_most,
         (coalesce(t.remov_moved, 0) + coalesce(t.remov_death, 0) + coalesce(t.remov_convic, 0) + coalesce(t.remov_novote, 0)
           > 1.05 * nullif(t.remov_tot, 0) + 20) IS TRUE AS reasons_above_total
  FROM timeseries t
  LEFT JOIN worker_minimums m ON m."Year" = t."Year" AND m."State_Abbr" = t."State_Abbr"
  LEFT JOIN eavs_geo_bridge b ON b.eavs_row_id = t.eavs_row_id
  LEFT JOIN split_cities c ON c.place_id = b.canonical_geo_id AND c.is_main
), asked AS (
  SELECT * REPLACE (
           unless(regist_tot = 0 AND ("State_Abbr" <> 'NH' OR count(nullif(regist_tot, 0)) OVER state = 0), regist_tot) AS regist_tot,
           unless(turnout_tot = 0 AND count(turnout_tot) OVER state > 5 AND count(nullif(turnout_tot, 0)) OVER state <= 1, turnout_tot) AS turnout_tot,
           unless(remov_tot = 0 AND (regist_tot > 20000 OR count(remov_tot) OVER state > 5 AND count(nullif(remov_tot, 0)) OVER state <= 1), remov_tot) AS remov_tot,
           unless(reasons_above_total OR remov_moved = 0 AND count(removed_most) OVER state > 5 AND count(nullif(removed_most, 0)) OVER state <= 1, remov_moved) AS remov_moved,
           unless(reasons_above_total OR remov_convic = 0 AND count(removed_most) OVER state > 5 AND count(nullif(removed_most, 0)) OVER state <= 1, remov_convic) AS remov_convic,
           unless(reasons_above_total OR remov_death = 0 AND (regist_tot > 20000 OR count(remov_death) OVER state > 5 AND count(nullif(remov_death, 0)) OVER state <= 1), remov_death) AS remov_death,
           unless(reasons_above_total OR remov_novote = 0 AND count(removed_most) OVER state > 5 AND count(nullif(removed_most, 0)) OVER state <= 1, remov_novote) AS remov_novote,
           unless(confnotc_tot = 0 AND count(confnotc_tot) OVER state > 5 AND count(nullif(confnotc_tot, 0)) OVER state <= 1 + 0.05 * count(confnotc_tot) OVER state, confnotc_tot) AS confnotc_tot,
           unless(mail_trans_tot = 0 AND count(mail_trans_tot) OVER state > 5 AND count(nullif(mail_trans_tot, 0)) OVER state <= 1, mail_trans_tot) AS mail_trans_tot,
           unless(mail_ret = 0 AND count(mail_ret) OVER state > 5 AND count(nullif(mail_ret, 0)) OVER state <= 1, mail_ret) AS mail_ret,
           unless(regist_actv = 0 AND ("State_Abbr" <> 'NH' OR regist_tot > 0 OR count(nullif(regist_tot, 0)) OVER state = 0), regist_actv) AS regist_actv,
           unless(mail_count = 0 AND (mail_ret >= 100 AND mail_ret > coalesce(mail_rej_tot, 0) OR count(mail_count) OVER state > 5 AND count(nullif(mail_count, 0)) OVER state <= 1), mail_count) AS mail_count,
           unless(mail_rej_tot = 0 AND (mail_ret > 10000 OR count(mail_rej_tot) OVER state > 5 AND count(nullif(mail_rej_tot, 0)) OVER state <= 1), mail_rej_tot) AS mail_rej_tot,
           unless(mail_rej_late = 0 AND count(rejected_most) OVER state > 5 AND count(nullif(rejected_most, 0)) OVER state = 0, mail_rej_late) AS mail_rej_late,
           unless(mail_rej_novotersign = 0 AND count(rejected_most) OVER state > 5 AND count(nullif(rejected_most, 0)) OVER state = 0, mail_rej_novotersign) AS mail_rej_novotersign,
           unless(mail_rej_nomatchsign = 0 AND count(rejected_most) OVER state > 5 AND count(nullif(rejected_most, 0)) OVER state = 0, mail_rej_nomatchsign) AS mail_rej_nomatchsign,
           unless(turnout_ed = 0 AND (turnout_tot >= 100 AND coalesce(greatest(turnout_ev, turnout_mail, turnout_allmail), 0) = 0
             OR count(turnout_ed) OVER state > 5 AND count(nullif(turnout_ed, 0)) OVER state <= 1 AND count(nullif(turnout_allmail, 0)) OVER state = 0), turnout_ed) AS turnout_ed,
           unless(turnout_mail = 0 AND (mail_count >= 100 AND coalesce(turnout_allmail, 0) = 0
             OR count(turnout_mail) OVER state > 5 AND count(nullif(turnout_mail, 0)) OVER state <= 1 AND count(nullif(turnout_allmail, 0)) OVER state = 0), turnout_mail) AS turnout_mail,
           unless(turnout_ev = 0 AND count(turnout_ev) OVER state > 5 AND count(nullif(turnout_ev, 0)) OVER state <= 1 AND "State_Abbr" IN ('IN', 'SD'), turnout_ev) AS turnout_ev,
           -- Everyone may vote a regular ballot in these states (plus ID/WY in HAVA-exempt cycles), so there no provisional ballots is a count (-88).
           unless(prov_tot = 0 AND "State_Abbr" NOT IN ('MN', 'ND', 'NH', 'ID', 'WY') AND count(provisional_most) OVER state > 5 AND count(nullif(provisional_most, 0)) OVER state = 0, prov_tot) AS prov_tot,
           unless(prov_rej = 0 AND "State_Abbr" NOT IN ('MN', 'ND', 'NH', 'ID', 'WY') AND count(provisional_most) OVER state > 5 AND count(nullif(provisional_most, 0)) OVER state = 0, prov_rej) AS prov_rej,
           unless(workers_are_minimum OR pworker_tot = 0 AND (coalesce(turnout_ed, 0) + coalesce(turnout_ev, 0) >= 300 OR turnout_tot = 0 AND regist_tot >= 30 OR count(pworker_tot) OVER state > 5 AND count(nullif(pworker_tot, 0)) OVER state <= 1), pworker_tot) AS pworker_tot,
           unless(workers_are_minimum, pworker_ed) AS pworker_ed,
           unless(pollplace_ed_tot = 0 AND (turnout_ed >= 300
             -- Without a number for Election Day, the ballots that weren't cast by mail say it.
             OR turnout_ed IS NULL AND turnout_tot - coalesce(greatest(turnout_mail, turnout_allmail, mail_count), 0) >= 300), pollplace_ed_tot) AS pollplace_ed_tot),
         (regist_tot = 0) IS TRUE AS filed_no_voters,
         (turnout_tot = 0) IS TRUE AS filed_no_ballots
  FROM placed
  WINDOW state AS (PARTITION BY "Year", "State_Abbr")
), answered AS (
  SELECT * REPLACE (
           total_of(regist_tot, greatest(turnout_tot, regist_actv, regist_inctv)) AS regist_tot,
           total_of(turnout_tot, greatest(turnout_ed, turnout_ev, turnout_mail, turnout_allmail)) AS turnout_tot,
           total_of(remov_tot, greatest(remov_moved, remov_death, remov_convic, remov_novote)) AS remov_tot,
           total_of(confnotc_tot, greatest(confnotc_udeliv, confnotc_unret, confnotc_nochange, confnotc_update)) AS confnotc_tot,
           total_of(mail_trans_tot, greatest(mail_ret, mail_count)) AS mail_trans_tot,
           total_of(mail_ret, mail_count) AS mail_ret,
           total_of(mail_rej_tot, greatest(
             mail_rej_late, mail_rej_postmark, mail_rej_novotersign, mail_rej_nomatchsign, mail_rej_nowitnsign,
             mail_rej_noeosign, mail_rej_unofenvel, mail_rej_missballot, mail_rej_nosecrenvel, mail_rej_multballot,
             mail_rej_unsealenvel, mail_rej_noaddress, mail_rej_noreqdoc)) AS mail_rej_tot,
           total_of(prov_tot, greatest(prov_countfull, prov_countpart, prov_rej, prov_oth)) AS prov_tot,
           total_of(pworker_tot, greatest(pworker_ed, pworker_ev)) AS pworker_tot),
         filed_no_ballots AND (turnout_tot IS NULL OR regist_tot IS NULL OR regist_tot >= 30) IS TRUE AS ballots_unanswered,
         coalesce(greatest(turnout_mail, turnout_ed, turnout_ev, turnout_allmail), 0) <= 0 AS no_kinds
  FROM asked
), sized AS (
  SELECT *,
         CASE WHEN registration_conflict THEN unless(turnout_tot < 0, turnout_tot)
              ELSE coalesce(unless(regist_tot < 0, regist_tot), unless(regist_actv < 0, regist_actv), unless(turnout_tot < 0, turnout_tot)) END AS own_voters,
         regexp_replace("Jurisdiction_Name", '^(TOWN|VILLAGE|CITY) OF ', '') AS bare_name
  FROM answered
), weighed AS (
  SELECT * EXCEPT (own_voters, bare_name),
         coalesce(own_voters, unless(
           count(own_voters) OVER later = 0 AND ("Year" < max("Year") OVER () OR count(own_voters) OVER namesakes > 0),
           coalesce(last_value(own_voters) IGNORE NULLS OVER place, first_value(own_voters) IGNORE NULLS OVER later))) AS voters
  FROM sized
  WINDOW place AS (PARTITION BY "State_Abbr", coalesce(canonical_geo_id, eavs_row_id) ORDER BY "Year" ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING),
         later AS (PARTITION BY "State_Abbr", coalesce(canonical_geo_id, eavs_row_id) ORDER BY "Year" ROWS BETWEEN 1 FOLLOWING AND UNBOUNDED FOLLOWING),
         namesakes AS (PARTITION BY "Year", "State_Abbr", bare_name)
), wrong AS (
  -- `regist_*;turnout_tot` becomes a pattern for every name that starts with regist_, and for turnout_tot.
  SELECT *, '^(' || replace(replace(columns, '*', '.*'), ';', '|') || ')$' AS names FROM corrections WHERE action = 'blank'
), bridge_counties AS (
  SELECT canonical_geo_id, min(county_fips_2022) AS county_fips_2022
  FROM eavs_geo_bridge
  WHERE canonical_geo_id IS NOT NULL AND county_fips_2022 IS NOT NULL
  GROUP BY canonical_geo_id
  HAVING count(DISTINCT county_fips_2022) = 1
), local_swaps AS (
  -- Two or more towns in the same 2022 county/Planning Region whose rows traded numbers still add up for that county.
  -- Never use substr(canonical_geo_id, 1, 5): legacy CT counties split across 2022 Planning Regions.
  SELECT w."Year", w."State_Abbr", w.erratum_id
  FROM wrong w
  LEFT JOIN placed p
    ON p."Year" IS NOT DISTINCT FROM w."Year" AND p."State_Abbr" IS NOT DISTINCT FROM w."State_Abbr"
   AND p."FIPSCode" IS NOT DISTINCT FROM w."FIPSCode" AND p."Jurisdiction_Name" IS NOT DISTINCT FROM w."Jurisdiction_Name"
  LEFT JOIN bridge_counties b ON b.canonical_geo_id = w.canonical_geo_id
  WHERE w.erratum_id IS NOT NULL
  GROUP BY w."Year", w."State_Abbr", w.erratum_id
  HAVING bool_and(coalesce(w.cause = 'rows' AND w.level = 'row' AND length(w.canonical_geo_id) = 10
                           AND coalesce(p.county_fips_2022, b.county_fips_2022) IS NOT NULL, false))
     AND count(DISTINCT w.canonical_geo_id) >= 2
     AND count(DISTINCT coalesce(p.county_fips_2022, b.county_fips_2022)) = 1
), state_swaps AS (
  -- Two or more offices in the same state whose rows traded numbers still add up for the state
  -- (allowing companion county_total blanks, while excluding state_total blanks like IL_2010_REJECTED_FORMS_TRADED).
  SELECT "Year", "State_Abbr", erratum_id
  FROM wrong
  WHERE erratum_id IS NOT NULL
  GROUP BY "Year", "State_Abbr", erratum_id
  HAVING bool_and(coalesce(cause = 'rows' AND level IN ('row', 'county_total'), false))
     AND count(DISTINCT canonical_geo_id) FILTER (WHERE level = 'row') >= 2
), official AS (
  -- The state's own count, to use in place of the survey's.
  SELECT "Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name",
         max(correct_value) FILTER (WHERE columns = 'turnout_tot') AS turnout_tot,
         max(correct_value) FILTER (WHERE columns = 'mail_rej_tot') AS mail_rej_tot
  FROM corrections WHERE action = 'set' AND level = 'row' GROUP BY "Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name"
), wrong_rows AS (
  -- `answers` leaves out numbers that only traded rows within one 2022 county; `state_answers` leaves out
  -- numbers that only traded rows within one state. Single-row copies, old-year rows, and other marks stay marked.
  -- `local_swap_id` only tags rate-bearing swaps so equipment-only swaps (e.g. scanner_count1)
  -- never collapse unrelated towns inside county_rate_rows.sql.
  SELECT w."Year", w."State_Abbr", w."FIPSCode", w."Jurisdiction_Name", string_agg(w.names, '|') AS names,
         string_agg(w.names, '|') FILTER (WHERE ls.erratum_id IS NULL) AS answers,
         string_agg(w.names, '|') FILTER (WHERE ss.erratum_id IS NULL) AS state_answers,
         min(ls.erratum_id) FILTER (
           WHERE regexp_like(w.columns, '(^|;)(mail_|turnout_(mail|\*)|remov_|regist_|confnotc_|pworker_|dropbox_|\*)')
         ) AS local_swap_id
  FROM wrong w
  LEFT JOIN local_swaps ls
    ON ls."Year" = w."Year" AND ls."State_Abbr" = w."State_Abbr" AND ls.erratum_id = w.erratum_id
  LEFT JOIN state_swaps ss
    ON ss."Year" = w."Year" AND ss."State_Abbr" = w."State_Abbr" AND ss.erratum_id = w.erratum_id
  WHERE w.level = 'row'
  GROUP BY w."Year", w."State_Abbr", w."FIPSCode", w."Jurisdiction_Name"
), wrong_counties AS (
  -- A county that reports as one row has no line of its own for the total. Where a city's office counts too, the
  -- total still includes the county office's wrong number.
  SELECT "Year", canonical_geo_id AS county, string_agg(names, '|') AS names
  FROM wrong WHERE length(canonical_geo_id) = 5 GROUP BY "Year", canonical_geo_id
), wrong_states AS (
  SELECT "Year", "State_Abbr", string_agg(names, '|') AS names FROM wrong WHERE level = 'state_total' GROUP BY "Year", "State_Abbr"
)
SELECT p.* EXCEPT (no_kinds)
         REPLACE (coalesce(o.turnout_tot, unless(ballots_unanswered, p.turnout_tot)) AS turnout_tot,
                  coalesce(o.mail_rej_tot, p.mail_rej_tot) AS mail_rej_tot,
                  unless(ballots_unanswered AND no_kinds, turnout_mail) AS turnout_mail,
                  unless(ballots_unanswered AND no_kinds, turnout_ed) AS turnout_ed,
                  unless(ballots_unanswered AND no_kinds, turnout_ev) AS turnout_ev,
                  unless(ballots_unanswered AND no_kinds, turnout_allmail) AS turnout_allmail),
       r.names AS wrong_row, r.answers AS wrong_answer, r.state_answers AS wrong_state_answer,
       r.local_swap_id, c.names AS wrong_county, s.names AS wrong_state
FROM weighed p
LEFT JOIN wrong_rows r
  ON r."Year" IS NOT DISTINCT FROM p."Year" AND r."State_Abbr" IS NOT DISTINCT FROM p."State_Abbr"
 AND r."FIPSCode" IS NOT DISTINCT FROM p."FIPSCode" AND r."Jurisdiction_Name" IS NOT DISTINCT FROM p."Jurisdiction_Name"
LEFT JOIN official o
  ON o."Year" IS NOT DISTINCT FROM p."Year" AND o."State_Abbr" IS NOT DISTINCT FROM p."State_Abbr"
 AND o."FIPSCode" IS NOT DISTINCT FROM p."FIPSCode" AND o."Jurisdiction_Name" IS NOT DISTINCT FROM p."Jurisdiction_Name"
LEFT JOIN wrong_counties c ON c."Year" = p."Year" AND c.county = p.county_fips_2022
LEFT JOIN wrong_states s ON s."Year" = p."Year" AND s."State_Abbr" = p."State_Abbr"
