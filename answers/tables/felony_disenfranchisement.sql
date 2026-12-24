-- People who can't vote because of a felony conviction, by state and year.
SELECT t."Year", t."State_Abbr", t.total, round(t.share * 100, 2) AS total_pct,
       CASE WHEN t.total = 0 THEN 'No restrictions'
            WHEN t.post_sentence IS NOT NULL THEN 'Prison, parole, probation & post-sentence'
            WHEN t.parole IS NOT NULL THEN 'Prison, parole & probation'
            ELSE 'Prison only' END AS category,
       b.total AS black, round(b.share * 100, 2) AS black_pct, l.total AS latino, round(l.share * 100, 2) AS latino_pct
FROM felony_disenfranchisement_2024 t
JOIN felony_disenfranchisement_2024 b ON b."Year" = t."Year" AND b."State_Abbr" = t."State_Abbr" AND b.people = 'Black'
JOIN felony_disenfranchisement_2024 l ON l."Year" = t."Year" AND l."State_Abbr" = t."State_Abbr" AND l.people = 'Latino'
WHERE t.people = 'total'
