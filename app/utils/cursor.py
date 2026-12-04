"""Versioned, authenticated continuation tokens; signed, not encrypted."""
import base64
import hashlib
import hmac
import json
import math
from datetime import date
from decimal import Decimal
from app.config import Settings
from app.schemas.search import SearchFilters
from app.utils.exceptions import AppError, ServerConfigurationError


class InvalidCursor(AppError):
    status_code = 422
    code = 'INVALID_CURSOR'
    message = 'Invalid cursor or search parameters changed.'


def _key(settings: Settings) -> bytes:
    problem = settings.jwt_secret_problem()
    if problem:
        raise ServerConfigurationError(problem)
    return hmac.digest(settings.jwt_secret_key.get_secret_value().encode(), b'travel-search-cursor-v1', 'sha256')


def _fingerprint(query, filters):
    data = json.dumps([query, filters.model_dump(mode='json')], sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(data.encode()).hexdigest()


def _b64(data):
    return base64.urlsafe_b64encode(data).decode().rstrip('=')


def encode_cursor(settings, query, filters, item):
    field = {'relevance':'relevance','price_asc':'price','price_desc':'price','rating_desc':'rating',
             'duration_asc':'duration_days','duration_desc':'duration_days','start_date_asc':'start_date','start_date_desc':'start_date'}[filters.sort]
    payload = json.dumps([1, _fingerprint(query, filters), item.id, str(getattr(item, field))], separators=(',', ':')).encode()
    body = _b64(payload)
    return body + '.' + _b64(hmac.digest(_key(settings), body.encode(), 'sha256'))


def decode_cursor(settings, query, filters, token):
    key = _key(settings)
    try:
        if not 1 <= len(token) <= 1024:
            raise ValueError()
        body, signature = token.split('.')
        if not hmac.compare_digest(signature, _b64(hmac.digest(key, body.encode('ascii'), 'sha256'))):
            raise ValueError()
        version, fingerprint, ident, raw = json.loads(base64.urlsafe_b64decode(body + '=' * (-len(body) % 4)))
        if version != 1 or fingerprint != _fingerprint(query, filters) or type(ident) is not int or not 1 <= ident <= 2**63-1 or not isinstance(raw, str):
            raise ValueError()
        if filters.sort == 'relevance':
            value = float(raw)
            if not math.isfinite(value) or value < 0:
                raise ValueError()
        elif filters.sort.startswith(('price', 'rating')):
            value = Decimal(raw)
            if not value.is_finite():
                raise ValueError()
        elif filters.sort.startswith('duration'):
            value = int(raw)
        else:
            value = date.fromisoformat(raw)
        return value, ident
    except (ValueError, TypeError, ArithmeticError, UnicodeError):
        raise InvalidCursor() from None
