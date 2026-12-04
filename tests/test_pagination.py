"""Exercise every sort with ties, varying keys and signed continuation tokens."""
import pytest
from tests.test_search import PATH, headers, search_data
from tests.test_filters import varied

SORTS = ['relevance','price_asc','price_desc','rating_desc','duration_asc','duration_desc','start_date_asc','start_date_desc']

@pytest.mark.parametrize('sort', SORTS)
@pytest.mark.parametrize('fixture', ['search_data','varied'])
def test_traversal(auth_client, headers, request, sort, fixture):
    word, _ = request.getfixturevalue(fixture)
    params = {'q':word,'sort':sort,'country':'SearchTestLand'}
    full = auth_client.get(PATH, params=params, headers=headers).json()['results']
    collected = []
    for _ in range(4):
        response = auth_client.get(PATH, params={**params,'limit':1}, headers=headers)
        assert response.status_code == 200, response.text
        page = response.json()
        collected.extend(page['results'])
        assert page['returned_count'] == len(page['results'])
        if not page['has_more']:
            assert page['next_cursor'] is None
            break
        assert page['next_cursor']
        params['cursor'] = page['next_cursor']
    else:
        pytest.fail('Traversal did not terminate')
    assert collected == full
    assert len({x['id'] for x in collected}) == 3

@pytest.mark.parametrize('change', ['tamper','query','filter','sort','empty','malformed'])
def test_invalid_cursor(auth_client, headers, search_data, change):
    word, _ = search_data
    params = {'q':word,'limit':1}
    token = auth_client.get(PATH, params=params, headers=headers).json()['next_cursor']
    params['cursor'] = token
    if change == 'tamper': params['cursor'] = token[:-1] + ('A' if token[-1] != 'A' else 'B')
    if change == 'query': params['q'] += ' beach'
    if change == 'filter': params['min_price'] = 1
    if change == 'sort': params['sort'] = 'price_asc'
    if change == 'empty': params['cursor'] = ''
    if change == 'malformed': params['cursor'] = 'bad'
    response = auth_client.get(PATH, params=params, headers=headers)
    assert response.status_code == 422, response.text
    assert response.json()['error']['code'] == 'INVALID_CURSOR'


def test_exact_final_page(auth_client, headers, search_data):
    word, _ = search_data
    page = auth_client.get(PATH, params={'q':word,'limit':3}, headers=headers).json()
    assert page['returned_count'] == 3
    assert page['has_more'] is False and page['next_cursor'] is None


def test_empty_page(auth_client, headers):
    page = auth_client.get(PATH, params={'q':'the and'}, headers=headers).json()
    assert page['results'] == [] and not page['has_more'] and page['next_cursor'] is None
