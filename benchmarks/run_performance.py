"""Run from project root: python -m benchmarks.run_performance (development only)."""
import argparse
import json
import math
from pathlib import Path
from datetime import date
from decimal import Decimal
from sqlalchemy import text
from sqlalchemy.dialects import postgresql
from app.config import get_settings
from app.database import engine
from app.schemas.search import SearchFilters
from app.services.search_service import build_search_statement, search_tours
from sqlalchemy.orm import Session


def explain(conn, q, filters, limit, after=None):
    stmt = build_search_statement(filters, after).params(search_text=q, result_limit=limit+1)
    sql = str(stmt.compile(dialect=postgresql.dialect(), compile_kwargs={'literal_binds': True}))
    # All inputs are fixed benchmark values or database-derived cursor boundaries.
    plan = conn.execute(text('EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) '+sql)).scalar_one()[0]
    return plan


def indexes(node):
    return ([node['Index Name']] if 'Index Name' in node else []) + [i for child in node.get('Plans', []) for i in indexes(child)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runs', type=int, default=5, choices=range(1,21))
    args = parser.parse_args()
    if get_settings().db_name != 'travel_search':
        raise SystemExit('Expected development database travel_search')
    scenarios = [('common', 'beach', {}, 20), ('specific', 'beach Goa', {}, 20), ('no_match', 'zzzxqnonexistent', {}, 20), ('combined', 'beach', {'country':'India','min_price':5000,'max_price':30000,'sort':'price_asc'}, 20), ('max_page','beach',{},100)]
    scenarios += [(s,'beach Goa',{'sort':s},20) for s in ('relevance','price_asc','price_desc','rating_desc','duration_asc','duration_desc','start_date_asc','start_date_desc')]
    report=[]
    with engine.connect() as conn:
        conn.exec_driver_sql('SET TRANSACTION READ ONLY')
        conn.exec_driver_sql("SET LOCAL statement_timeout = '30s'")
        db,count=conn.execute(text('SELECT current_database(), (SELECT count(*) FROM tours)')).one()
        if db!='travel_search' or count<120000: raise SystemExit('Wrong database or insufficient records')
        print(f'Database: {db}; tours: {count}')
        def run(name,q,f,limit,after=None):
            plans=[explain(conn,q,f,limit,after) for _ in range(args.runs)]
            times=sorted(p['Execution Time'] for p in plans)
            result={'scenario':name,'min_ms':min(times),'mean_ms':sum(times)/len(times),'p95_ms':times[math.ceil(.95*len(times))-1],'max_ms':max(times),'indexes':sorted(set(i for p in plans for i in indexes(p['Plan']))),'all_under_100':max(times)<100,'plans':plans}
            report.append(result)
            print(f"{name:20} mean={result['mean_ms']:8.3f} ms max={max(times):8.3f} ms {'PASS' if result['all_under_100'] else 'REVIEW'} indexes={','.join(result['indexes']) or 'none'}")
        for name,q,f,limit in scenarios: run(name,q,SearchFilters(**f),limit)
        f=SearchFilters(sort='price_asc'); after=None; seen=set(); pages=0
        with Session(bind=conn) as session:
            for _ in range(50):
                rows=search_tours(session,'beach',20,f,after=after,lookahead=True)
                page=rows[:20]
                if not page: break
                for row in page:
                    if row.id in seen: raise RuntimeError('Duplicate during traversal')
                    seen.add(row.id)
                pages+=1
                after=(page[-1].price,page[-1].id)
                if len(rows)<=20: break
            if len(rows)>20: run(f'after_page_{pages}','beach',f,20,after)
        print(f'Traversed {pages} pages; {len(seen)} unique tours')
        conn.rollback()
    Path('benchmarks/day8_db_results.json').write_text(json.dumps({'database':db,'tour_count':count,'runs_per_case':args.runs,'pages_traversed':pages,'unique_tours':len(seen),'scenarios':report},indent=2),encoding='utf-8')
    print('Saved benchmarks/day8_db_results.json')

if __name__=='__main__': main()
