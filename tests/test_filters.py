"""Integration tests for combined filters and stable ordering."""
from datetime import date, timedelta
from decimal import Decimal
import pytest
from sqlalchemy import update
from app.models import Tour
from tests.test_search import PATH, headers, search_data


@pytest.fixture
def varied(session_factory, search_data):
    word, ids = search_data
    with session_factory.begin() as db:
        for i, ident in enumerate(ids[:3]):
            start = date(2027, 1, 1) + timedelta(days=i)
            db.execute(update(Tour).where(Tour.id == ident).values(
                price=Decimal(1000 + i*1000), duration_days=i+2,
                start_date=start, end_date=start+timedelta(days=i+1),
                rating=Decimal(3+i), available_seats=i+3))
    return word, ids[:3]


@pytest.mark.parametrize('sort,reverse', [('price_asc',False),('price_desc',True),('duration_asc',False),('duration_desc',True),('rating_desc',True),('start_date_asc',False),('start_date_desc',True),('relevance',False)])
def test_sort(auth_client, headers, varied, sort, reverse):
    word, ids = varied
    r = auth_client.get(PATH, params={'q':word,'sort':sort}, headers=headers)
    assert r.status_code == 200, r.text
    assert [x['id'] for x in r.json()['results']] == (ids[::-1] if reverse else ids)


@pytest.mark.parametrize('filters,indexes', [({'min_price':2000},[1,2]),({'max_price':2000},[0,1]),({'min_duration':3},[1,2]),({'max_duration':3},[0,1]),({'start_date_from':'2027-01-02'},[1,2]),({'start_date_to':'2027-01-02'},[0,1]),({'min_rating':4},[1,2]),({'min_available_seats':4},[1,2]),({'country':'searchtestland','category':' LEISURE '},[0,1,2]),({'country':'notfound'},[]),({'category':"' OR 1=1 --"},[])])
def test_filters(auth_client, headers, varied, filters, indexes):
    word, ids = varied
    r = auth_client.get(PATH, params={'q':word, **filters}, headers=headers)
    assert r.status_code == 200, r.text
    assert [x['id'] for x in r.json()['results']] == [ids[i] for i in indexes]


def test_combined(auth_client, headers, varied):
    word, ids = varied
    r = auth_client.get(PATH, params={'q':word,'destination':word.upper(),'country':'SearchTestLand','category':'Leisure','min_price':2000,'max_price':2000,'min_duration':3,'max_duration':3,'start_date_from':'2027-01-02','start_date_to':'2027-01-02','min_rating':4,'min_available_seats':4,'sort':'price_desc'}, headers=headers)
    assert r.status_code == 200, r.text
    assert [x['id'] for x in r.json()['results']] == ids[1:2]


@pytest.mark.parametrize('filters',[{'min_price':-1},{'min_price':2,'max_price':1},{'min_price':'NaN'},{'max_price':'Infinity'},{'min_duration':0},{'min_duration':4,'max_duration':3},{'start_date_from':'2027-02-01','start_date_to':'2027-01-01'},{'start_date_from':'bad'},{'min_rating':6},{'min_available_seats':-1},{'sort':'invalid'},{'country':'  '},{'destination':'a\x00b'},{'category':'x'*51}])
def test_invalid_filters(auth_client, headers, filters):
    r = auth_client.get(PATH, params={'q':'beach',**filters}, headers=headers)
    assert r.status_code == 422, r.text
    assert 'error' in r.json()


@pytest.mark.parametrize('sort',['price_asc','price_desc','rating_desc','duration_asc','duration_desc','start_date_asc','start_date_desc'])
def test_sort_ties(auth_client, headers, search_data, sort):
    word, ids = search_data
    r = auth_client.get(PATH, params={'q':word,'sort':sort}, headers=headers)
    assert r.status_code == 200, r.text
    assert [x['id'] for x in r.json()['results']] == ids[:3]
