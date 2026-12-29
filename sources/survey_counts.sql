-- The survey's main counts, by office. No office that ran an election had no voters and no ballots, so a 0 there is no answer.
SELECT eavs_row_id, "Year", "State_Abbr", "Jurisdiction_Name" AS office_name, nullif(regist_tot, 0) AS registered_voters, nullif(turnout_tot, 0) AS ballots,
       CAST(turnout_ed AS DOUBLE) AS turnout_ed, CAST(turnout_ev AS DOUBLE) AS turnout_ev, CAST(turnout_mail AS DOUBLE) AS turnout_mail,
       CAST(turnout_allmail AS DOUBLE) AS turnout_allmail, CAST(turnout_uocava AS DOUBLE) AS turnout_uocava,
       CAST(turnout_prov AS DOUBLE) AS turnout_prov, CAST(regist_actv AS DOUBLE) AS regist_actv, CAST(regist_inctv AS DOUBLE) AS regist_inctv,
       CAST(remov_tot AS DOUBLE) AS remov_tot, CAST(remov_moved AS DOUBLE) AS remov_moved, CAST(remov_death AS DOUBLE) AS remov_death,
       CAST(remov_convic AS DOUBLE) AS remov_convic, CAST(remov_novote AS DOUBLE) AS remov_novote, CAST(confnotc_tot AS DOUBLE) AS confnotc_tot,
       CAST(confnotc_udeliv AS DOUBLE) AS confnotc_udeliv, CAST(confnotc_unret AS DOUBLE) AS confnotc_unret,
       CAST(confnotc_nochange AS DOUBLE) AS confnotc_nochange, CAST(confnotc_update AS DOUBLE) AS confnotc_update,
       CAST(mail_trans_tot AS DOUBLE) AS mail_trans_tot, CAST(mail_ret AS DOUBLE) AS mail_ret, CAST(mail_count AS DOUBLE) AS mail_count,
       CAST(mail_rej_tot AS DOUBLE) AS mail_rej_tot, CAST(mail_rej_late AS DOUBLE) AS mail_rej_late,
       CAST(mail_rej_novotersign AS DOUBLE) AS mail_rej_novotersign, CAST(mail_rej_nomatchsign AS DOUBLE) AS mail_rej_nomatchsign,
       CAST(mail_cure_tot AS DOUBLE) AS mail_cure_tot, CAST(mail_cure_count AS DOUBLE) AS mail_cure_count,
       CAST(mail_cure_rej AS DOUBLE) AS mail_cure_rej, CAST(prov_tot AS DOUBLE) AS prov_tot, CAST(prov_countfull AS DOUBLE) AS prov_countfull,
       CAST(prov_countpart AS DOUBLE) AS prov_countpart, CAST(prov_rej AS DOUBLE) AS prov_rej, CAST(pworker_tot AS DOUBLE) AS pworker_tot,
       CAST(pworker_ed AS DOUBLE) AS pworker_ed, CAST(pworker_ev AS DOUBLE) AS pworker_ev, CAST(pworker_new AS DOUBLE) AS pworker_new,
       CAST(precinct_tot AS DOUBLE) AS precinct_tot, CAST(pollplace_tot AS DOUBLE) AS pollplace_tot,
       CAST(pollplace_ed_tot AS DOUBLE) AS pollplace_ed_tot, CAST(pollplace_ev_tot AS DOUBLE) AS pollplace_ev_tot
FROM timeseries
