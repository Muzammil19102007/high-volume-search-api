-- Run against travel_search, not the test database. Read-only benchmark.
BEGIN READ ONLY;
EXPLAIN (ANALYZE, BUFFERS)
SELECT t.id, t.tour_reference, t.title, t.category, t.destination_id,
       d.name AS destination_name, d.country, t.price, t.currency,
       t.duration_days, t.start_date, t.end_date, t.available_seats, t.rating,
       ts_rank_cd(t.search_vector, websearch_to_tsquery('english', 'beach Goa')) AS relevance
FROM tours t JOIN destinations d ON d.id = t.destination_id
WHERE t.is_active IS TRUE
  AND numnode(websearch_to_tsquery('english', 'beach Goa')) > 0
  AND querytree(websearch_to_tsquery('english', 'beach Goa')) <> 'T'
  AND t.search_vector @@ websearch_to_tsquery('english', 'beach Goa')
  AND lower(d.country) = lower('India')
  AND t.price BETWEEN 5000 AND 50000
  AND t.rating >= 3
ORDER BY t.price ASC, t.id ASC LIMIT 20;
ROLLBACK;
