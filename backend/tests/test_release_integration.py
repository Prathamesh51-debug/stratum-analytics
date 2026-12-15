import io
import json

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from main import app, store


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(store, 'root', tmp_path)
    monkeypatch.setattr('config.PASSWORD', '')
    return TestClient(app)


@pytest.mark.parametrize('value', ['x' * 32768, 'hello\x01world'])
def test_real_excel_route_rejects_lossy_values_without_changing_csv(client, value):
    original = ('text\n' + value + '\n').encode()
    response = client.post('/api/dataset/upload', files={'file': ('export.csv', original)})
    identifier = response.json()['id']
    assert client.get(f'/api/dataset/{identifier}/export/excel').status_code == 422
    assert client.get(f'/api/dataset/{identifier}/export/csv').content == original


def test_long_header_real_pdf_route_is_readable(client):
    identifier = client.post('/api/dataset/upload', files={'file': ('long.csv', ('abcde' * 600 + '\n1\n').encode())}).json()['id']
    response = client.post(f'/api/dataset/{identifier}/report')
    assert response.status_code == 200, response.text
    text = '\n'.join(page.extract_text() for page in PdfReader(io.BytesIO(response.content)).pages)
    assert 'Full source headings' in text


def test_import_router_preserves_original_bytes_and_explicit_identifiers(client):
    original = 'Account;Date;Amount\n1.00;31/01/2026;10\n1.0;01/02/2026;20\n'.encode('cp1252')
    options = {'delimiter': 'semicolon', 'encoding': 'cp1252', 'date_format': '%d/%m/%Y', 'column_types': {'Account': 'text', 'Date': 'date'}}
    preview = client.post('/api/import/preview', files={'file': ('legacy.csv', original)}, data={'options': json.dumps(options)})
    assert preview.status_code == 200, preview.text
    committed = client.post('/api/import/commit', files={'file': ('legacy.csv', original)}, data={'options': json.dumps(options), 'confirmed': 'true'})
    assert committed.status_code == 201, committed.text
    identifier = committed.json()['id']
    assert (store.path(identifier) / 'original.csv').read_bytes() == original
    assert store.frame(store.path(identifier))['Account'].tolist() == ['1.00', '1.0']
    assert client.get(f'/api/dataset/{identifier}/preview').json()['rows'][0]['Date'] == '2026-01-31'


def test_run_pdf_gate_exception_download_and_stale_sources(client):
    original = b'Date,Customer,Amount\n2026-01-01,A,10\n2026-02-01,A,20\n2026-02-02,B,\n'
    identifier = client.post('/api/dataset/upload', files={'file': ('quality.csv', original)}).json()['id']
    metric = {'date_column': 'Date', 'value_column': 'Amount', 'entity_column': 'Customer', 'period_start': '2026-01-01', 'period_end': '2026-03-01'}
    created = client.post('/api/business/workflows', json={'dataset_id': identifier, 'name': 'Gated report', 'config': {'metrics': metric, 'cohorts': metric, 'quality': {'rules': [{'kind': 'required', 'column': 'Amount'}]}, 'gate_on_quality': True}})
    assert created.status_code == 201, created.text
    workflow = created.json()['id']
    failed = client.post(f'/api/business/workflows/{workflow}/run', json={}).json()
    assert failed['quality_gate']['blocked']
    assert client.get(f"/api/business/runs/{failed['id']}/pdf").status_code == 409
    csv = client.get(f"/api/business/runs/{failed['id']}/exceptions")
    assert csv.status_code == 200 and 'Failed rules' in csv.text and '2026-02-02' in csv.text
    assert client.post(f'/api/dataset/{identifier}/clean', json={'operation': 'median', 'column': 'Amount', 'confirmed': True}).status_code == 200
    assert client.get(f"/api/business/runs/{failed['id']}/pdf").status_code == 409
    passed = client.post(f'/api/business/workflows/{workflow}/run', json={}).json()
    assert not passed['quality_gate']['blocked']
    response = client.get(f"/api/business/runs/{passed['id']}/pdf")
    assert response.status_code == 200, response.text
    text = '\n'.join(page.extract_text() for page in PdfReader(io.BytesIO(response.content)).pages)
    assert 'Business metrics' in text and 'Cohort retention' in text and 'Quality rule results' in text
    assert client.post(f'/api/dataset/{identifier}/report').status_code == 200
