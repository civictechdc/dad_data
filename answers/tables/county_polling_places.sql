-- Polling places, precincts and voters by county in 2020 and 2024, without site counts that are
-- clearly typing mistakes. Voters per site uses only the offices that report both.
-- Every sum that `county_totals` has too comes from there, so that no county has two different ones.
-- Sites and mail voters are worked out here by the same rules: numbers marked as wrong are left out,
-- and where that leaves out more than 1% of the county, it has no total.
WITH offices AS (
  SELECT "Year", "State_Abbr", county_fips_2022, voters, reported(regist_actv) AS active, reported(turnout_ed) AS election_day,
         -- Some offices count all-mail voters inside their mail voters. Then only the larger number counts.
         CASE WHEN reported(turnout_mail) > 0 AND reported(turnout_allmail) > 0
                   AND coalesce(reported(turnout_ed), 0.0) + coalesce(reported(turnout_ev), 0.0)
                       + reported(turnout_mail) + reported(turnout_allmail) > 1.05 * reported(turnout_tot)
                   AND reported(turnout_tot) > 0
              THEN greatest(reported(turnout_mail), reported(turnout_allmail))
              WHEN coalesce(reported(turnout_mail), reported(turnout_allmail)) IS NOT NULL
              THEN coalesce(reported(turnout_mail), 0.0) + coalesce(reported(turnout_allmail), 0.0)
         END AS mail_filed,
         reported(pollplace_ed_tot) AS sites_filed,
         impossible_sites(reported(pollplace_ed_tot), reported(regist_actv), reported(precinct_tot)) AS sites_impossible,
         -- A mark on a zero placeholder leaves a positive companion count intact (e.g., Weber County, UT's 103,138 all-mail voters).
         (regexp_like('turnout_mail', wrong_answer) IS TRUE AND reported(turnout_mail) IS NOT NULL
          AND (reported(turnout_mail) > 0 OR coalesce(reported(turnout_allmail), 0.0) <= 0))
         OR (regexp_like('turnout_allmail', wrong_answer) IS TRUE AND reported(turnout_allmail) IS NOT NULL
             AND (reported(turnout_allmail) > 0 OR coalesce(reported(turnout_mail), 0.0) <= 0)) AS mail_marked,
         regexp_like('pollplace_ed_tot', wrong_answer) IS TRUE AS sites_marked,
         regexp_like('turnout_ed', wrong_answer) IS TRUE AS election_day_marked,
         regexp_like('regist_actv', wrong_answer) IS TRUE AS active_marked
  FROM county_rows
  WHERE "Year" IN (2020, 2024)
), clean AS (
  SELECT "Year", "State_Abbr", county_fips_2022, voters, mail_filed, mail_marked, sites_filed, sites_marked,
         unless(mail_marked, mail_filed) AS mail,
         unless(sites_marked OR sites_impossible, sites_filed) AS sites,
         unless(election_day_marked, election_day) AS election_day,
         unless(active_marked, active) AS active
  FROM offices
), counties AS (
  SELECT "Year", "State_Abbr", county_fips_2022,
         unless(few_answered(sum(voters) FILTER (WHERE mail IS NOT NULL), sum(voters))
                OR material_blank(sum(mail_filed) FILTER (WHERE mail_marked AND mail_filed IS NOT NULL), sum(mail_filed),
                                  sum(voters) FILTER (WHERE mail_marked AND mail_filed IS NOT NULL), sum(voters)),
                sum(mail)) AS mail,
         unless(few_answered(sum(voters) FILTER (WHERE sites IS NOT NULL), sum(voters))
                OR material_blank(sum(sites_filed) FILTER (WHERE sites_marked AND sites_filed IS NOT NULL), sum(sites_filed),
                                  sum(voters) FILTER (WHERE sites_marked AND sites_filed IS NOT NULL), sum(voters)),
                sum(sites)) AS all_sites,
         unless(few_answered(sum(voters) FILTER (WHERE sites IS NOT NULL AND election_day IS NOT NULL), sum(voters)),
                share(sum(election_day) FILTER (WHERE sites > 0), sum(sites) FILTER (WHERE election_day IS NOT NULL))) AS voters_per_site,
         unless(few_answered(sum(voters) FILTER (WHERE sites IS NOT NULL AND active IS NOT NULL), sum(voters)),
                share(sum(active) FILTER (WHERE sites > 0), sum(sites) FILTER (WHERE active IS NOT NULL))) AS active_per_site
  FROM clean
  GROUP BY "Year", "State_Abbr", county_fips_2022
), with_totals AS (
  SELECT c.* EXCEPT ("State_Abbr"), t.eavs_regist_actv AS active, t.eavs_turnout_tot AS turnout, t.eavs_turnout_ed AS election_day, t.eavs_turnout_ev AS early,
         t.eavs_precinct_tot AS precincts, t.eavs_pollplace_ev_tot AS early_sites, t.eavs_pworker_tot AS workers
  FROM counties c
  JOIN county_totals t ON t."Year" = c."Year" AND t."State_Abbr" = c."State_Abbr" AND t.county_fips_2022 = c.county_fips_2022
)
SELECT * EXCEPT (all_sites, voters_per_site, active_per_site), unless(impossible_sites(all_sites, active, precincts), all_sites) AS sites,
       unless(impossible_sites(all_sites, active, precincts), voters_per_site) AS voters_per_site,
       unless(impossible_sites(all_sites, active, precincts), active_per_site) AS active_per_site,
       (coalesce(election_day, 0.0) + coalesce(early, 0.0) + coalesce(mail, 0.0) <= 1.05 * turnout) IS TRUE AS modes_add_up
FROM with_totals
