-- Ballots counted and the citizens who could vote, by state and general election since 1980.
SELECT u."Year", u."State_Abbr",
       u.total_ballots_counted AS ballots_counted,
       -- From 2026 on the file says which counts are final. Before that it doesn't, but every estimate is a round number.
       -- Oklahoma's 1,124,000 in 2026 is one too, although it says "Official": the file of November 7 had it as a first estimate.
       CASE WHEN u.total_ballots_counted IS NOT NULL
            THEN u.total_ballots_counted % 1000 = 0
                 OR (u."Year" >= 2026 AND (u.ballots_status IS NULL OR lower(u.ballots_status) LIKE '%inflated%')) END AS is_count_estimated,
       -- Fewer ballots than votes for the top office, or 10% more, can't be right. In 2022 Virginia had
       -- fewer, and Missouri had the survey's total, which counts absentee voters twice.
       CASE WHEN u.total_ballots_counted IS NOT NULL
            THEN (u.total_ballots_counted NOT BETWEEN coalesce(f.fec_pres_total_votes, h.fec_highest_office_votes)
                    AND 1.1 * coalesce(f.fec_pres_total_votes, h.fec_highest_office_votes)) IS TRUE
                 OR (u.total_ballots_counted < u.highest_office_votes) IS TRUE END AS is_count_doubtful,
       u.ballots_status AS count_status,
       u.ballots_source AS count_source_url,
       u.vep AS eligible_citizens,
       u.vep_turnout_rate AS turnout_rate,
       u.vap AS voting_age_people,
       u.vap_turnout_rate AS voting_age_turnout_rate,
       u.noncitizen_pct AS noncitizen_share,
       u.ineligible_felons_total AS barred_by_felony,
       u.highest_office_votes AS top_office_votes
FROM uf_vep u
LEFT JOIN fec_president f ON f."Year" = u."Year" AND f."State_Abbr" = u."State_Abbr"
LEFT JOIN fec_congress h ON h."Year" = u."Year" AND h."State_Abbr" = u."State_Abbr"
