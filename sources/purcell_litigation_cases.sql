WITH cases AS (
  SELECT 'democracy_docket' AS source_feed, case_id, "State_Abbr", case_name, date_filed, date_decided, case_text, false AS is_emergency
  FROM democracy_docket_cases
  UNION ALL
  SELECT 'healthy_elections_2020', concat_ws(' ', case_id, case_name), "State_Abbr", case_name, date_filed, date_decided, case_text, false
  FROM healthy_elections_cases
  UNION ALL
  -- Purcell v. Gonzalez and RNC v. DNC were both decided on emergency requests.
  SELECT 'scdb_2026_01', case_id, "State_Abbr", case_name, NULL, date_decided, concat_ws(' ', citation, case_name), coalesce(citation IN ('549 U.S. 1', '589 U.S. 423'), false)
  FROM supreme_court_voting_cases
  UNION ALL
  SELECT 'fjc_idb_nos_441', concat_ws(' ', "State_Abbr", date_filed, case_number), "State_Abbr", NULL, date_filed, date_decided, NULL, false
  FROM federal_voting_cases
)
SELECT
  source_feed,
  case_id,
  "State_Abbr",
  case_name,
  date_filed,
  date_decided,
  coalesce(date_filed, date_decided) AS effective_date,
  -- "Purcell" alone is often a person's name, so it needs a legal word beside it.
  coalesce(regexp_like(case_text, '\b(purcell (principle|doctrine|rule|bar|factor|v[.] gonzalez|stay|limit|restraint|exception|concern|standard|rationale|precedent)|(citing|under|invok(e|ed|es|ing)|barred by|pursuant to) purcell|549 u[.]s[.] 1|helen purcell.{0,80}gonzalez)\b', 'i'), false) AS purcell_mentioned_flag,
  is_emergency OR coalesce(regexp_like(case_text, '\b(emergency (stay|application|injunction|relief)|preliminary injunction|temporary restraining order|writ of injunction|stay (granted|denied|pending)|enjoined|vacate stay|shadow docket)\b', 'i'), false) AS emergency_relief_flag
FROM cases
