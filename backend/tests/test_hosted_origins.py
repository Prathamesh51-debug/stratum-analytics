import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import config
from core.access import install_access
from services.datasets import DatasetStore


@pytest.mark.parametrize('origin', ['*', 'https://*.vercel.app', 'http://example.com',
                                  'https://example.com/path', 'https://user:secret@example.com',
                                  'https://example.com?key=synthetic', 'null'])
def test_production_frontend_allowlist_rejects_broad_or_invalid_origins(origin):
    with pytest.raises(RuntimeError):
        config.parse_allowed_origins(origin)


def test_proxy_origin_is_explicit_and_does_not_trust_forwarded_host(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'PRODUCTION', True)
    monkeypatch.setattr(config, 'PASSWORD', '')
    monkeypatch.setattr(config, 'ALLOWED_ORIGINS', config.parse_allowed_origins('https://eda.example.com'))
    app = FastAPI()
    install_access(app, DatasetStore(tmp_path))

    @app.post('/api/auth/login')
    def synthetic_login():
        return {'accepted': True}

    client = TestClient(app, base_url='https://backend.example.com')
    assert client.post('/api/auth/login', headers={'Origin': 'https://eda.example.com'}).status_code == 200
    assert client.post('/api/auth/login', headers={'Origin': 'https://attacker.example.com'}).status_code == 403
    assert client.post('/api/auth/login', headers={
        'Origin': 'https://attacker.example.com',
        'X-Forwarded-Host': 'attacker.example.com',
        'X-Forwarded-Proto': 'https',
    }).status_code == 403


def test_origin_list_normalizes_spacing_and_trailing_slash():
    assert config.parse_allowed_origins(' https://eda.example.com/, https://other.example.com ') == {
        'https://eda.example.com', 'https://other.example.com'
    }
