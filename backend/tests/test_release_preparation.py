import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.workspace_context import workspace_user
from services.datasets import Confirmation, DatasetStore, read_csv, read_json


@pytest.fixture
def prepared(tmp_path):
    from api.preparation import build_router
    store = DatasetStore(tmp_path)
    app = FastAPI()
    app.include_router(build_router(store))
    return TestClient(app), store


def send_import(client, path, content, options, confirmed=False):
    return client.post('/api/import/' + path, files={'file': ('source.csv', content)},
                       data={'options': json.dumps(options), 'confirmed': str(confirmed).lower()})


def test_preview_and_import_preserve_original_bytes_and_identifier_type(prepared):
    client, store = prepared
    content = 'id;amount;date;name\n001;3.5;31/01/2026;Café\n002;4;01/02/2026;B\n'.encode('cp1252')
    options = {'delimiter': 'auto', 'encoding': 'cp1252', 'column_types': {'id': 'text', 'date': 'date'},
               'date_format': '%d/%m/%Y', 'timezone': 'Asia/Kolkata'}
    response = send_import(client, 'preview', content, options)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview['columns'] == ['id', 'amount', 'date', 'name']
    assert preview['rows'][0]['id'] == '001'
    assert preview['rows'][0]['date'] == '2026-01-31'
    assert store.list() == []
    assert send_import(client, 'commit', content, options).status_code == 409
    response = send_import(client, 'commit', content, options, True)
    assert response.status_code == 201, response.text
    info = response.json()
    folder = store.path(info['id'])
    assert info['size'] == len(content)
    assert (folder / 'original.csv').read_bytes() == content
    frame = store.frame(folder)
    assert frame['id'].tolist() == ['001', '002']
    assert frame['amount'].tolist() == [3.5, 4]
    assert frame.attrs['column_types']['id'] == 'text'


def test_import_requires_acknowledging_invalid_coercion_and_valid_timezone(prepared):
    client, store = prepared
    content = b'value,date\nwrong,2026-01-31 12:00\n2,2026-01-31 13:00\n'
    options = {'column_types': {'value': 'number', 'date': 'datetime'}, 'timezone': 'Asia/Kolkata'}
    preview = send_import(client, 'preview', content, options).json()
    assert preview['invalid_counts']['value'] == 1
    assert preview['rows'][0]['date'] == '2026-01-31T06:30:00+00:00'
    assert send_import(client, 'commit', content, options, True).status_code == 422
    assert store.list() == []
    assert send_import(client, 'commit', content, {**options, 'allow_invalid': True}, True).status_code == 201
    assert send_import(client, 'preview', content, {**options, 'timezone': 'Imaginary/Place'}).status_code == 422


def test_recipe_preview_apply_stale_and_single_undo(prepared):
    client, store = prepared
    content = b'id,x\na,2\na,2\nb,\nc,4\n'
    info = store.create('x.csv', content)
    folder = store.path(info['id'])
    response = client.post('/api/recipes', json={'name': 'Fill and deduplicate', 'steps': [
        {'operation': 'duplicates'}, {'operation': 'mean', 'column': 'amount'}]})
    assert response.status_code == 201, response.text
    recipe = response.json()
    request = {'dataset_id': info['id'], 'column_mapping': {'amount': 'x'}}
    preview = client.post(f"/api/recipes/{recipe['id']}/preview", json=request)
    assert preview.status_code == 200, preview.text
    assert preview.json()['before']['rows'] == 4
    assert preview.json()['after'] == {'rows': 3, 'missing': 0, 'duplicates': 0}
    assert (folder / 'working.csv').read_bytes() == content
    assert read_json(folder / 'cleaning_history.json') == []
    apply_url = f"/api/recipes/{recipe['id']}/apply"
    assert client.post(apply_url, json={**request, 'expected_version': 'original'}).status_code == 409
    response = client.post(apply_url, json={**request, 'expected_version': 'original', 'confirmed': True})
    assert response.status_code == 200, response.text
    assert response.json()['operation'] == 'recipe'
    assert len(read_json(folder / 'cleaning_history.json')) == 1
    assert read_csv(folder / 'working.csv')['x'].tolist() == ['2', '3.0', '4']
    assert client.post(apply_url, json={**request, 'expected_version': 'original', 'confirmed': True}).status_code == 409
    store.undo(folder, Confirmation(confirmed=True))
    assert (folder / 'working.csv').read_bytes() == content
    assert (folder / 'original.csv').read_bytes() == content


def test_recipe_failure_has_no_partial_write_and_workspace_isolation(prepared):
    client, store = prepared
    info = store.create('x.csv', b'x\n1\n1\n')
    folder = store.path(info['id'])
    recipe = client.post('/api/recipes', json={'name': 'Invalid later step', 'steps': [
        {'operation': 'duplicates'}, {'operation': 'mean', 'column': 'absent'}]}).json()
    response = client.post(f"/api/recipes/{recipe['id']}/apply", json={
        'dataset_id': info['id'], 'expected_version': 'original', 'confirmed': True})
    assert response.status_code == 422
    assert (folder / 'working.csv').read_bytes() == b'x\n1\n1\n'
    assert read_json(folder / 'cleaning_history.json') == []
    token = workspace_user.set({'id': 'different-user', 'role': 'member'})
    try:
        assert client.get('/api/recipes').json() == []
        assert client.post(f"/api/recipes/{recipe['id']}/preview", json={'dataset_id': info['id']}).status_code == 404
    finally:
        workspace_user.reset(token)
    assert client.post('/api/recipes', json={'name': 'Too long', 'steps': [{'operation': 'duplicates'}] * 21}).status_code == 422


def test_cleaning_history_preserves_outlier_method_for_saved_recipe(prepared):
    from services.datasets import Cleaning
    _, store = prepared
    info = store.create('x.csv', b'x\n1\n2\n3\n100\n')
    entry = store.clean(store.path(info['id']), Cleaning(operation='cap_outliers', column='x', method='zscore', confirmed=True))
    assert entry['method'] == 'zscore'


def test_import_ambiguous_local_timestamp_is_invalid_instead_of_crashing(prepared):
    client, _ = prepared
    response = send_import(client, 'preview', b'date\n2026-11-01 01:30\n', {
        'column_types': {'date': 'datetime'}, 'timezone': 'America/New_York'})
    assert response.status_code == 200, response.text
    assert response.json()['invalid_counts']['date'] == 1


def test_recipe_conversion_types_survive_apply_and_undo(prepared):
    client, store = prepared
    info = store.create('x.csv', b'x\n1\n2\n')
    folder = store.path(info['id'])
    recipe = client.post('/api/recipes', json={'name': 'Identifiers', 'steps': [
        {'operation': 'convert', 'column': 'x', 'dtype': 'text'}]}).json()
    response = client.post(f"/api/recipes/{recipe['id']}/apply", json={
        'dataset_id': info['id'], 'expected_version': 'original', 'confirmed': True})
    assert response.status_code == 200, response.text
    assert store.frame(folder)['x'].tolist() == ['1', '2']
    store.undo(folder, Confirmation(confirmed=True))
    assert store.frame(folder)['x'].tolist() == [1, 2]
