"""Search integration tests using the existing guarded test database fixtures."""
from datetime import date
from decimal import Decimal
from uuid import uuid4
import pytest
from sqlalchemy import delete
from app.models import Destination, Tour
from app.utils.security import create_access_token

PATH = '/api/v1/tours/search'


@pytest.fixture
def search_data(session_factory):
    word = 'z' + uuid4().hex
    with session_factory() as db:
        dest = Destination(name=word, country='SearchTestLand', region='Test')
        db.add(dest)
        db.flush()
        did = dest.id
        ids = []
        for i, (title, description, active) in enumerate([
            (word + ' beach adventure', 'Coastal holiday', True),
            (word + ' beach adventure', 'Coastal holiday', True),
            ('Mountain holiday', word + ' beach adventure', True),
            (word + ' beach adventure', 'Hidden', False),
        ]):
            tour = Tour(tour_reference='S' + uuid4().hex[:30], destination_id=did,
                        title=title, description=description, category='Leisure',
                        price=Decimal('1234.50'), currency='INR', duration_days=2,
                        start_date=date(2027, 1, 1), end_date=date(2027, 1, 2),
                        group_capacity=10, available_seats=5, rating=Decimal('4.5'), is_active=active)
            db.add(tour)
            db.flush()
            ids.append(tour.id)
        db.commit()
    try:
        yield word, ids
    finally:
        with session_factory.begin() as db:
            db.execute(delete(Tour).where(Tour.destination_id == did))
            db.execute(delete(Destination).where(Destination.id == did))


@pytest.fixture
def headers(create_user, test_settings):
    user = create_user()
    return {'Authorization': 'Bearer ' + create_access_token(user.id, test_settings).token}


def test_rank_ties_and_inactive(auth_client, headers, search_data):
    word, ids = search_data
    r = auth_client.get(PATH, params={'q': word}, headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['returned_count'] == 3
    assert [x['id'] for x in body['results']] == ids[:3]
    assert body['results'][0]['relevance'] > body['results'][2]['relevance']
    assert body['results'][0]['price'] == '1234.50'
    assert 'search_vector' not in body['results'][0]
    assert r.headers['cache-control'] == 'no-store'


def test_limit_and_repeat(auth_client, headers, search_data):
    word, ids = search_data
    params = {'q': word, 'limit': 1}
    first = auth_client.get(PATH, params=params, headers=headers)
    second = auth_client.get(PATH, params=params, headers=headers)
    assert first.status_code == 200
    assert first.json() == second.json()
    assert [x['id'] for x in first.json()['results']] == ids[:1]


@pytest.mark.parametrize('q', ['the and', '!!!', '-beach', 'nonexistentzzzzword', "'; DROP TABLE tours; --"])
def test_safe_empty_search(auth_client, headers, q):
    r = auth_client.get(PATH, params={'q': q}, headers=headers)
    assert r.status_code == 200
    assert r.json()['results'] == []


@pytest.mark.parametrize('params', [{}, {'q': ''}, {'q': '   '}, {'q': 'a'*201}, {'q': 'a\x00b'}, {'q': 'beach', 'limit': 0}, {'q': 'beach', 'limit': 101}, {'q': 'beach', 'limit': 'x'}])
def test_validation(auth_client, headers, params):
    r = auth_client.get(PATH, params=params, headers=headers)
    assert r.status_code == 422
    assert 'error' in r.json()


@pytest.mark.parametrize('header', [{}, {'Authorization': 'Bearer invalid'}])
def test_auth_required(auth_client, header):
    r = auth_client.get(PATH, params={'q': 'beach'}, headers=header)
    assert r.status_code == 401
    assert r.headers['www-authenticate'] == 'Bearer'


@pytest.mark.parametrize('role', ['customer', 'agent', 'admin'])
def test_allowed_roles(auth_client, create_user, test_settings, role):
    user = create_user(role=role)
    token = create_access_token(user.id, test_settings).token
    assert auth_client.get(PATH, params={'q': 'beach'}, headers={'Authorization': 'Bearer '+token}).status_code == 200


def test_phrase_and_case(auth_client, headers, search_data):
    word, ids = search_data
    r = auth_client.get(PATH, params={'q': f'{word.upper()} "beach adventure"'}, headers=headers)
    assert r.status_code == 200
    assert {x['id'] for x in r.json()['results']} == set(ids[:3])
