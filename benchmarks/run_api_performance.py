"""Local authenticated HTTP benchmark. Start uvicorn without reload first."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from getpass import getpass
import json
import math
from pathlib import Path
from time import perf_counter
import httpx


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--requests',type=int,default=40,choices=range(1,501))
    p.add_argument('--workers',type=int,default=5,choices=range(1,11))
    args=p.parse_args()
    with httpx.Client(base_url='http://127.0.0.1:8000',timeout=30,trust_env=False) as client:
        login=client.post('/api/v1/auth/login',json={'email':input('Demo email: ').strip(),'password':getpass('Demo password: ')})
        if login.status_code!=200: raise SystemExit(f'Login failed: HTTP {login.status_code}')
        client.headers['Authorization']='Bearer '+login.json()['access_token']
        cases=[{'q':'beach Goa','limit':20},{'q':'beach','country':'India','min_price':5000,'max_price':30000,'sort':'price_asc','limit':20},{'q':'beach','limit':100}]
        def request(i):
            start=perf_counter()
            try:
                response=client.get('/api/v1/tours/search',params=cases[i%len(cases)])
                status=response.status_code
                if status==200 and 'results' not in response.json(): status='invalid_body'
            except (httpx.HTTPError,ValueError): status='request_error'
            return {'ms':(perf_counter()-start)*1000,'status':status,'case':i%len(cases)}
        report=[]
        for workers in sorted({1,args.workers}):
            for i in range(len(cases)):
                if request(i)['status']!=200: raise SystemExit('Warmup failed')
            start=perf_counter()
            with ThreadPoolExecutor(max_workers=workers) as pool: results=list(pool.map(request,range(args.requests)))
            elapsed=perf_counter()-start
            times=sorted(r['ms'] for r in results if r['status']==200)
            summary={'workers':workers,'requests':len(results),'failures':len(results)-len(times),'requests_per_second':len(results)/elapsed,'min_ms':min(times) if times else None,'mean_ms':sum(times)/len(times) if times else None,'p95_ms':times[math.ceil(.95*len(times))-1] if times else None,'max_ms':max(times) if times else None,'samples':results}
            report.append(summary)
            print({k:v for k,v in summary.items() if k!='samples'})
        Path('benchmarks/day8_api_results.json').write_text(json.dumps({'cases':cases,'runs':report},indent=2),encoding='utf-8')
        print('Saved benchmarks/day8_api_results.json (no tokens or passwords)')

if __name__=='__main__': main()
