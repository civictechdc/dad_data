-- Every number in the federal survey that the answer tables read as no answer, as it was filed, with the reason and
-- the evidence. The rules are in `jurisdictions`. Comparing its rows with the survey's own finds each number, so a
-- new rule there can't take one out unseen: its numbers would have no reason here, and the build would stop.
WITH cells AS (
  SELECT t.*, j.workers_are_minimum, j.reasons_above_total, j.canonical_geo_id AS place_id,
         -- The reasons for taking voters off the list that only `timeseries_details` holds.
         coalesce(d.remov_incomp, 0) + coalesce(d.remov_voterreq, 0) + coalesce(d.remov_duplicate, 0)
           + coalesce(d.remov_oth1, 0) + coalesce(d.remov_oth2, 0) + coalesce(d.remov_oth3, 0) AS other_reasons,
         unnest(make_array({each number in timeseries: named_struct('question', '$c', 'filed', t.$c, 'used', j.$c)})) AS cell
  FROM timeseries t
  JOIN timeseries_details d ON d.eavs_row_id = t.eavs_row_id
  JOIN jurisdictions j ON j.eavs_row_id = t.eavs_row_id
), state_answers AS (
  SELECT "Year", "State_Abbr", cell['question'] AS question, count(cell['filed']) AS answered, count(nullif(cell['filed'], 0)) AS above_zero
  FROM cells GROUP BY "Year", "State_Abbr", cell['question']
), unanswered AS (
  SELECT c.*, cell['question'] AS question, cell['filed'] AS filed_number, a.answered, a.above_zero,
         -- The largest part of a total.
         CASE cell['question']
           WHEN 'turnout_tot' THEN greatest(turnout_ed, turnout_ev, turnout_mail, turnout_allmail)
           WHEN 'remov_tot' THEN greatest(remov_moved, remov_death, remov_convic, remov_novote)
           WHEN 'confnotc_tot' THEN greatest(confnotc_udeliv, confnotc_unret, confnotc_nochange, confnotc_update)
           WHEN 'mail_rej_tot' THEN greatest(
             mail_rej_late, mail_rej_postmark, mail_rej_novotersign, mail_rej_nomatchsign, mail_rej_nowitnsign,
             mail_rej_noeosign, mail_rej_unofenvel, mail_rej_missballot, mail_rej_nosecrenvel, mail_rej_multballot,
             mail_rej_unsealenvel, mail_rej_noaddress, mail_rej_noreqdoc)
           WHEN 'prov_tot' THEN greatest(prov_countfull, prov_countpart, prov_rej, prov_oth)
           WHEN 'pworker_tot' THEN greatest(pworker_ed, pworker_ev)
         END AS largest_part,
         coalesce(remov_moved, 0) + coalesce(remov_death, 0) + coalesce(remov_convic, 0) + coalesce(remov_novote, 0)
           + other_reasons AS reasons_sum,
         coalesce(turnout_ed, 0) + coalesce(turnout_ev, 0) AS in_person
  FROM cells c
  JOIN state_answers a ON a."Year" = c."Year" AND a."State_Abbr" = c."State_Abbr" AND a.question = cell['question']
  WHERE cell['filed'] IS NOT NULL AND cell['used'] IS NULL
), explained AS (
  SELECT *,
         CASE
           WHEN question IN ('pworker_tot', 'pworker_ed') AND workers_are_minimum THEN 'legal_minimum'
           WHEN question IN ('remov_moved', 'remov_death', 'remov_convic', 'remov_novote') AND reasons_above_total THEN 'above_total'
           WHEN filed_number <> 0 THEN NULL
           WHEN largest_part > 0 THEN 'parts_above_zero'
           WHEN question = 'regist_tot' AND greatest(regist_actv, regist_inctv, turnout_tot) > 0 THEN 'other_numbers'
           WHEN question IN ('mail_trans_tot', 'mail_ret') AND greatest(mail_ret, mail_count) > 0 THEN 'other_numbers'
           -- Mirror jurisdictions.sql: only IN and SD use whole_state for turnout_ev; other states (e.g., NJ 2006) are nulled via ballots_unanswered.
           WHEN question = 'turnout_ev' AND "State_Abbr" NOT IN ('IN', 'SD') THEN 'other_numbers'
           WHEN question LIKE 'turnout_%' AND turnout_tot = 0 THEN 'other_numbers'
           WHEN answered > 5 AND (above_zero <= 1 OR question = 'confnotc_tot' AND above_zero <= 1 + 0.05 * answered) THEN 'whole_state'
           ELSE 'other_numbers'
         END AS reason,
         -- The office's other number that rules the 0 out.
         CASE
           WHEN question = 'regist_tot' AND regist_actv > 0 THEN with_commas(regist_actv) || ' active registered voters'
           WHEN question = 'regist_tot' AND regist_inctv > 0 THEN with_commas(regist_inctv) || ' inactive registered voters'
           WHEN question = 'regist_tot' AND turnout_tot > 0 THEN with_commas(turnout_tot) || ' ballots cast'
           WHEN question = 'mail_trans_tot' AND mail_ret > 0 THEN with_commas(mail_ret) || ' mail ballots sent back'
           WHEN question IN ('mail_trans_tot', 'mail_ret') AND mail_count > 0 THEN with_commas(mail_count) || ' mail ballots counted'
           WHEN question = 'regist_actv' AND regist_tot > 0 THEN with_commas(regist_tot) || ' registered voters'
           WHEN question IN ('turnout_tot', 'turnout_ed', 'turnout_ev', 'turnout_mail', 'turnout_allmail') AND turnout_tot = 0 AND regist_tot > 0 THEN with_commas(regist_tot) || ' registered voters and 0 ballots'
           WHEN question = 'turnout_ed' AND turnout_tot > 0 THEN with_commas(turnout_tot) || ' ballots, and no number above 0 for any way of voting'
           WHEN question = 'turnout_mail' AND mail_count > 0 THEN with_commas(mail_count) || ' mail ballots counted'
           WHEN question IN ('remov_tot', 'remov_death') AND regist_tot > 0 THEN with_commas(regist_tot) || ' registered voters'
           WHEN question = 'mail_count' AND mail_ret > 0 THEN with_commas(mail_ret) || ' mail ballots sent back and ' || with_commas(coalesce(mail_rej_tot, 0)) || ' turned away'
           WHEN question = 'mail_rej_tot' AND mail_ret > 0 THEN with_commas(mail_ret) || ' mail ballots sent back'
           WHEN question IN ('pworker_tot', 'pollplace_ed_tot') AND in_person > 0 THEN with_commas(in_person) || ' people who voted in person'
           WHEN question = 'pollplace_ed_tot' AND turnout_tot > 0 THEN with_commas(turnout_tot) || ' ballots, with at most ' || with_commas(coalesce(greatest(turnout_mail, turnout_allmail, mail_count), 0)) || ' cast by mail'
           WHEN question = 'pworker_tot' AND turnout_tot = 0 AND regist_tot > 0 THEN with_commas(regist_tot) || ' registered voters and 0 ballots'
         END AS other_numbers
  FROM unanswered
)
SELECT eavs_row_id, question, "Year", "State_Abbr", place_id, "Jurisdiction_Name" AS place_name, filed_number, reason,
       CASE reason
         WHEN 'legal_minimum' THEN 'Nearly all offices in the state report the same number of poll workers for each precinct or polling place. It seems worked out, not counted.'
         WHEN 'above_total' THEN 'The office says that it took ' || with_commas(remov_tot) || ' voters off the list in all, but its reasons add up to ' || with_commas(reasons_sum) || '.'
         WHEN 'parts_above_zero' THEN 'The office gave 0 as the total, but one of its parts is ' || with_commas(largest_part) || '.'
         WHEN 'whole_state' THEN with_commas(answered - above_zero) || ' of the ' || with_commas(answered) || ' offices in the state that filled in this number have 0, so the 0 stands for no answer.'
         WHEN 'other_numbers' THEN coalesce('The office also reports ' || other_numbers || ', so the 0 stands for no answer.',
           CASE WHEN question IN ('regist_tot', 'regist_actv', 'turnout_tot') THEN 'The office reports no number of registered voters above 0, so the 0 stands for no answer.'
                WHEN question LIKE 'turnout_%' AND turnout_tot = 0 THEN 'The office reports 0 ballots in all and no number above 0 for any way of voting, so the 0 stands for no answer.' END)
       END AS evidence
FROM explained
