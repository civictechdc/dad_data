-- Answers of one office where a part is far above its total, for odd_numbers. Most of them are small numbers, so they
-- aren't far from the office's other surveys.
WITH active_only AS (
  -- Mirror lists_not_adding_up.sql: an office whose regist_tot counts active voters only (with >1% inactive reported apart)
  -- cannot be flagged for parts exceeding regist_tot.
  SELECT l.eavs_row_id
  FROM usable_numbers l
  JOIN usable_numbers active ON active.eavs_row_id = l.eavs_row_id AND active.question = 'regist_actv'
  JOIN usable_numbers inactive ON inactive.eavs_row_id = l.eavs_row_id AND inactive.question = 'regist_inctv'
  WHERE l.question = 'regist_tot' AND l.number = active.number AND inactive.number > 0.01 * l.number
), fwab AS (
  -- Section F turnout_uocava can include counted FWABs (fwab_count_tot) alongside regular UOCAVA counted ballots (count_tot).
  SELECT eavs_row_id, number FROM usable_numbers WHERE question = 'fwab_count_tot' AND number > 0
), kinds AS (
  SELECT DISTINCT q.question, totals.total, q.question = totals.total AS is_total
  FROM (SELECT DISTINCT question FROM all_usable_numbers) q
  JOIN survey_totals totals ON totals.total = q.question OR regexp_like(q.question, totals.parts)
), sized AS (
  SELECT n.eavs_row_id, kinds.total,
         max(CASE WHEN kinds.is_total THEN n.number END) AS in_all, max(CASE WHEN NOT kinds.is_total THEN n.number END) AS largest
  FROM all_usable_numbers n
  JOIN kinds ON kinds.question = n.question
  GROUP BY n.eavs_row_id, kinds.total
), pairs AS (
  SELECT sized.eavs_row_id, sized.total, part.question AS part,
         count(*) OVER (PARTITION BY sized.eavs_row_id, sized.total) AS above_it,
         count(*) OVER (PARTITION BY sized.eavs_row_id, part.question) AS below_it
  FROM sized
  JOIN kinds ON kinds.total = sized.total AND NOT kinds.is_total
  JOIN all_usable_numbers part ON part.eavs_row_id = sized.eavs_row_id AND part.question = kinds.question
  LEFT JOIN active_only ao ON ao.eavs_row_id = sized.eavs_row_id
  LEFT JOIN fwab ON fwab.eavs_row_id = sized.eavs_row_id
  -- Without this first line, every total of every office is joined with all its parts, which needs more memory than there is.
  WHERE sized.largest >= greatest(1.5 * sized.in_all, sized.in_all + 5)
    AND NOT (sized.total = 'regist_tot' AND ao.eavs_row_id IS NOT NULL)
    AND part.number >= greatest(
      1.5 * (sized.in_all + CASE WHEN sized.total = 'count_tot' AND part.question = 'turnout_uocava' THEN coalesce(fwab.number, 0.0) ELSE 0.0 END),
      sized.in_all + CASE WHEN sized.total = 'count_tot' AND part.question = 'turnout_uocava' THEN coalesce(fwab.number, 0.0) ELSE 0.0 END + 5
    )
)
SELECT n.eavs_row_id, n.question, n."Year", n."State_Abbr", n.place_id, n.place_name, n.number
FROM (
  -- Of two answers that don't fit, the one that fits fewer of the office's other answers. Both where that is equal.
  SELECT eavs_row_id, total AS question FROM pairs WHERE above_it >= below_it
  UNION
  SELECT eavs_row_id, part FROM pairs WHERE below_it >= above_it
) one
JOIN all_usable_numbers n ON n.eavs_row_id = one.eavs_row_id AND n.question = one.question
