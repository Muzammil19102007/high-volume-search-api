# Day 8 – Performance Benchmark Report

## 1. Testing Environment

- Backend: FastAPI
- Database: PostgreSQL 18
- Dataset: 120,000 travel tours
- Database shared buffers: 512 MB
- Testing environment: Local Windows machine

## 2. Performance Optimizations

- Indexed full-text search using PostgreSQL GIN indexes.
- Partial GIN index for active tours.
- Optimized combined search filters.
- Materialized CTE for search-page retrieval.
- Database maintenance using VACUUM and ANALYZE.
- Stable cursor-based pagination.
- Alembic migration for the new partial index.

## 3. Database Performance

- Total benchmark scenarios: 14
- Scenarios consistently below 100 ms: 13
- Scenarios requiring further optimization: 1
- Common-keyword average execution time: 117.297 ms
- Common-keyword maximum execution time: 152.92 ms

The common-keyword search remains above the target because relevance ranking processes a large number of matching records.

## 4. API Load Testing

| Workers | Requests | Mean (ms) | P95 (ms) | Requests/sec | Failures |
|---|---:|---:|---:|---:|---:|
| 1 | 200 | 50.67 | 119.08 | 19.72 | 0 |
| 5 | 200 | 70.31 | 155.94 | 69.79 | 0 |
| 1 | 500 | 48.06 | 116.60 | 20.79 | 0 |
| 10 | 500 | 121.47 | 211.59 | 81.15 | 0 |

- Total recorded requests: 1,400
- Failed requests: 0
- Success rate: 100%
- Maximum tested concurrency: 10 workers

## 5. Pagination Verification

- Pages traversed: 50
- Unique tours retrieved: 1,000
- Duplicate tours observed: 0

## 6. Known Limitations

- Broad relevance-ranked searches may exceed 100 ms.
- Average HTTP latency exceeds 100 ms under the tested 10-worker load.
- Local benchmarks do not guarantee production performance.
- The original 100-request baseline file was not retained. Recorded 200-request and 500-request single-worker runs are used instead.

## 7. Conclusion

The search API successfully handles 120,000 travel records with indexed search, advanced filtering, sorting and cursor pagination. All recorded HTTP benchmark requests completed without failures. Thirteen of fourteen database benchmark scenarios consistently achieved the required execution time of under 100 ms. Further optimization is required for broad relevance-ranked searches.