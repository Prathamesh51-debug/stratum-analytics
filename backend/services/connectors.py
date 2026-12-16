"""Administrator-owned, environment-secret PostgreSQL refresh profiles."""
from contextlib import contextmanager, ExitStack
from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import threading
import time
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL

import pandas as pd
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from services.datasets import DatasetStore, write_json
from services.sql_workspace import validate_query, postgres_connection, test_postgres, bounded_sql, _plain
from services.platform import check_quota, storage_reservation
from services.numeric import parse_numbers, lossless_numeric_mask

MAX_ROWS = 1000
MAX_SNAPSHOT_ROWS = 10000
MAX_BYTES = 10 * 1024**2
_lock = threading.RLock()
_TYPES = {'text', 'number', 'date', 'datetime', 'boolean'}
_OID_TYPES = {16:'boolean',20:'number',21:'number',23:'number',26:'number',700:'number',701:'number',1700:'number',
              25:'text',1042:'text',1043:'text',2950:'text',1082:'date',1114:'datetime',1184:'datetime'}

class Profile(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=1,max_length=100)
    customer_label: str = Field(min_length=1,max_length=100)
    secret_env: str = Field(pattern=r'^EDA_CONNECTOR_[A-Z][A-Z0-9_]{0,100}$')
    query: str = Field(min_length=1,max_length=20000)
    contract: dict[str,str] = Field(min_length=1,max_length=100)
    key_columns: list[str] = Field(min_length=1,max_length=10)
    watermark_column: str | None = None
    interval_seconds: int = Field(default=0,ge=0,le=86400*30)

    @model_validator(mode='after')
    def validate_profile(self):
        validate_query(self.query, 'postgres')
        if self.interval_seconds and self.interval_seconds < 60:
            raise ValueError('Refresh schedules must be at least 60 seconds apart.')
        if any(not k or len(k)>128 or v not in _TYPES for k,v in self.contract.items()):
            raise ValueError('Contract columns need text, number, date, datetime or boolean logical types.')
        if len(set(self.key_columns)) != len(self.key_columns) or any(k not in self.contract for k in self.key_columns):
            raise ValueError('Choose unique key columns included in the contract.')
        if self.watermark_column and self.contract.get(self.watermark_column) not in {'number','date','datetime'}:
            raise ValueError('The watermark must be a numeric, date or datetime contract column.')
        return self

@contextmanager
def connect(root):
    directory = Path(root) / '.system'
    directory.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(directory / 'connectors.sqlite3', timeout=5)
    try:
        db.row_factory = sqlite3.Row
        db.executescript('''CREATE TABLE IF NOT EXISTS profiles(id TEXT PRIMARY KEY,data TEXT NOT NULL,state TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS refresh_runs(id TEXT PRIMARY KEY,profile_id TEXT NOT NULL,data TEXT NOT NULL);''')
        with db:
            yield db
    finally:
        db.close()


def _id(identifier):
    try:
        return str(UUID(identifier))
    except (ValueError, TypeError):
        raise HTTPException(404,'Connector not found.') from None


def get(root, identifier):
    with connect(root) as db:
        row = db.execute('SELECT * FROM profiles WHERE id=?',(_id(identifier),)).fetchone()
    if not row:
        raise HTTPException(404,'Connector not found.')
    return json.loads(row['data']), json.loads(row['state'])


def profiles(root):
    with connect(root) as db:
        rows = db.execute('SELECT * FROM profiles ORDER BY rowid DESC').fetchall()
    return [{**json.loads(row['data']), **{k:v for k,v in json.loads(row['state']).items() if k != 'rows'}} for row in rows]


def create(root, body, owner_id):
    payload = {**body.model_dump(),'id':str(uuid4()),'owner_id':owner_id,'created_at':datetime.now(timezone.utc).isoformat()}
    fingerprint = hashlib.sha256(json.dumps({k:payload[k] for k in ('secret_env','query','contract','key_columns','watermark_column')},sort_keys=True).encode()).hexdigest()
    payload['source_fingerprint'] = fingerprint
    state = {'checkpoint':None,'last_dataset_id':None,'rows':[], 'next_refresh_at': time.time() + body.interval_seconds if body.interval_seconds else None}
    with _lock, connect(root) as db:
        if db.execute('SELECT COUNT(*) FROM profiles').fetchone()[0] >= 100:
            raise HTTPException(409, 'The 100 connector profile limit is reached.')
        db.execute('INSERT INTO profiles VALUES(?,?,?)',(payload['id'],json.dumps(payload),json.dumps(state)))
    return {**payload, **{k:v for k,v in state.items() if k != 'rows'}}


def _secret(profile):
    value = os.getenv(profile['secret_env'])
    if not value:
        raise HTTPException(422,'The configured connector environment secret is unavailable.')
    return SecretStr(value)


def _source_identity(profile):
    # A rotated password keeps the source identity; a different host/database/user requires a new profile.
    try:
        settings = conninfo_to_dict(_secret(profile).get_secret_value())
    except Exception:
        raise HTTPException(422, 'The configured connector connection string is invalid.') from None
    identity = {key: settings.get(key, '') for key in ('host', 'hostaddr', 'port', 'dbname', 'user', 'service', 'options')}
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def test(root, identifier):
    profile, _ = get(root, identifier)
    return test_postgres(_secret(profile), trusted=True)


@bounded_sql
def fetch(profile, checkpoint):
    expression = validate_query(profile['query'], 'postgres')
    query = sql.SQL('SELECT * FROM ({}) AS _eda_source').format(sql.SQL(expression.sql(dialect='postgres')))
    params = []
    if profile['watermark_column'] and checkpoint is not None:
        query += sql.SQL(' WHERE {} >= %s').format(sql.Identifier(profile['watermark_column']))
        params.append(checkpoint)
    query += sql.SQL(' LIMIT {}').format(sql.Literal(MAX_ROWS + 1))
    with postgres_connection(_secret(profile), trusted=True) as connection:
        with connection.cursor() as cursor:
            cursor.execute(query, params)
            columns = [(str(item[0]),_OID_TYPES.get(item[1])) for item in cursor.description]
            if len(dict(columns)) != len(columns) or dict(columns) != profile['contract']:
                raise HTTPException(409,'Connector schema drift: query columns or logical types differ from the approved contract.')
            rows = cursor.fetchmany(MAX_ROWS + 1)
    if len(rows) > MAX_ROWS:
        raise HTTPException(422,'Refresh exceeds 1,000 incoming rows. Narrow the source query; checkpoint was not advanced.')
    result = []
    for values in rows:
        row = {}
        for (name,kind), value in zip(columns,values):
            if isinstance(value,float) and not math.isfinite(value) or isinstance(value,Decimal) and not value.is_finite():
                raise HTTPException(422,'Connector results contain nonfinite numbers.')
            row[name] = _plain(value)
        result.append(row)
    if len(json.dumps(result).encode()) > MAX_BYTES:
        raise HTTPException(413,'Connector result exceeds 10 MB.')
    return result


def _key(row, columns):
    if any(row.get(k) is None for k in columns):
        raise HTTPException(409,'Connector keys cannot contain missing values.')
    return json.dumps([row[k] for k in columns], sort_keys=True, separators=(',',':'))


def _watermark(value, kind):
    if value is None:
        raise HTTPException(409,'Incremental watermark cannot contain missing values.')
    try:
        return Decimal(str(value)) if kind == 'number' else datetime.fromisoformat(value.replace('Z','+00:00')) if kind == 'datetime' else date.fromisoformat(value)
    except (ValueError,TypeError):
        raise HTTPException(409,'Incremental watermark does not match the approved logical type.') from None


def refresh(store, identifier):
    root = store._base_root
    with _lock, ExitStack() as reservations:
        profile, state = get(root,identifier)
        from core.accounts import AccountStore
        owner = next((u for u in AccountStore(Path(root)/'.system').list_users() if u['id'] == profile['owner_id']),None)
        if not owner or owner['disabled'] or owner['role'] != 'admin':
            raise HTTPException(403,'The connector owner must remain an enabled administrator.')
        check_quota(root)
        identity = _source_identity(profile)
        if state.get('connection_identity') and state['connection_identity'] != identity:
            raise HTTPException(409, 'The connector source identity changed. Create a new approved profile instead of reusing its checkpoint.')
        incoming = fetch(profile,state['checkpoint'])
        fresh = {}
        for row in incoming:
            if set(row) != set(profile['contract']):
                raise HTTPException(409,'Connector schema differs from the approved contract.')
            key = _key(row,profile['key_columns'])
            if key in fresh and fresh[key] != row:
                raise HTTPException(409,'Connector key is not unique within this refresh.')
            fresh[key] = row
        merged = {_key(row,profile['key_columns']):row for row in state['rows']} if profile['watermark_column'] else {}
        watermark = profile['watermark_column']
        if watermark and state['checkpoint'] is not None:
            old = _watermark(state['checkpoint'],profile['contract'][watermark])
            if any(_watermark(row[watermark],profile['contract'][watermark]) < old for row in incoming):
                raise HTTPException(409,'Source returned rows before the committed checkpoint.')
        merged.update(fresh)
        rows = [merged[k] for k in sorted(merged)]
        if len(rows) > MAX_SNAPSHOT_ROWS or len(json.dumps(rows).encode()) > MAX_BYTES:
            raise HTTPException(413,'Connector snapshot exceeds 10,000 rows or 10 MB; checkpoint was not advanced.')
        # Account for staged CSV/original/working data and SQLite checkpoint replacement/journal growth.
        reservations.enter_context(storage_reservation(root, len(json.dumps(rows).encode())*6 + len(json.dumps(state['rows']).encode())*2 + 64*1024))
        checkpoint = state['checkpoint']
        if watermark and rows:
            checkpoint = max((row[watermark] for row in rows), key=lambda v:_watermark(v,profile['contract'][watermark]))
        snapshot = hashlib.sha256(json.dumps(rows,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        dataset_id = str(uuid5(NAMESPACE_URL,profile['id'] + profile['source_fingerprint'] + snapshot)) if rows else None
        replayed = dataset_id is not None and dataset_id == state['last_dataset_id']
        if dataset_id is not None and not (Path(root)/dataset_id/'metadata.json').exists():
            materialized = pd.DataFrame(rows,columns=list(profile['contract']))
            for column, kind in profile['contract'].items():
                if kind == 'number':
                    values = materialized[column].astype('string')
                    if not lossless_numeric_mask(values, parse_numbers(values)).all():
                        raise HTTPException(409, 'A connector numeric column cannot be preserved in the analytical dataset. Cast large identifiers to text or narrow the numeric range before approving a replacement profile.')
            buffer = materialized.to_csv(index=False).encode()
            check_quota(root,len(buffer))
            with tempfile.TemporaryDirectory(prefix='connector-', dir=Path(root)/'.system') as scratch:
                temporary = DatasetStore(Path(scratch))
                types = {k: {'text':'text','number':'number','date':'date','datetime':'datetime','boolean':'text'}[v] for k,v in profile['contract'].items()}
                metadata = temporary.create(profile['name'] + '.csv',buffer,column_types=types,
                                            import_options={'logical_types': types, 'timezone': 'UTC'})
                folder = Path(scratch)/metadata['id']
                metadata['id'] = dataset_id
                metadata['provenance'] = {'operation':'connector_refresh','connector_id':profile['id'],'customer_label':profile['customer_label'],
                    'source_fingerprint':profile['source_fingerprint'],'snapshot_sha256':snapshot,'checkpoint':checkpoint,
                    'schema_contract':profile['contract']}
                write_json(folder/'metadata.json',metadata)
                with store.lock(dataset_id):
                    if not (Path(root)/dataset_id).exists():
                        os.replace(folder,Path(root)/dataset_id)
        result = {'id':str(uuid4()),'profile_id':profile['id'],'dataset_id':dataset_id,'rows':len(rows),'incoming_rows':len(incoming),
                  'source_fingerprint':profile['source_fingerprint'],'checkpoint':checkpoint,'replayed':replayed,
                  'created_at':datetime.now(timezone.utc).isoformat()}
        state.update(rows=rows,checkpoint=checkpoint,last_dataset_id=dataset_id,connection_identity=identity,
                     next_refresh_at=time.time()+profile['interval_seconds'] if profile['interval_seconds'] else None)
        with connect(root) as db:
            db.execute('UPDATE profiles SET state=? WHERE id=?',(json.dumps(state),profile['id']))
            db.execute('INSERT INTO refresh_runs VALUES(?,?,?)',(result['id'],profile['id'],json.dumps(result)))
            db.execute('DELETE FROM refresh_runs WHERE profile_id=? AND id NOT IN (SELECT id FROM refresh_runs WHERE profile_id=? ORDER BY rowid DESC LIMIT 100)',(profile['id'],profile['id']))
            db.execute('DELETE FROM refresh_runs WHERE rowid NOT IN (SELECT rowid FROM refresh_runs ORDER BY rowid DESC LIMIT 10000)')
        return result


def runs(root,identifier):
    identifier = _id(identifier)
    with connect(root) as db:
        values = [json.loads(r['data']) for r in db.execute('SELECT data FROM refresh_runs WHERE profile_id=? ORDER BY rowid DESC LIMIT 100',(identifier,))]
        if not values and not db.execute('SELECT 1 FROM profiles WHERE id=?',(identifier,)).fetchone():
            raise HTTPException(404, 'Connector not found.')
        return values


def set_interval(root, identifier, interval_seconds):
    if interval_seconds != 0 and not 60 <= interval_seconds <= 86400*30:
        raise HTTPException(422, 'Use zero to pause or an interval from 60 seconds to 30 days.')
    with _lock:
        profile, state = get(root, identifier)
        profile['interval_seconds'] = interval_seconds
        state['next_refresh_at'] = time.time()+interval_seconds if interval_seconds else None
        with connect(root) as db:
            db.execute('UPDATE profiles SET data=?,state=? WHERE id=?',(json.dumps(profile),json.dumps(state),profile['id']))
        return {**profile, **{k:v for k,v in state.items() if k != 'rows'}}


def delete(root, identifier):
    with _lock:
        profile, _ = get(root, identifier)
        with connect(root) as db:
            # Retain bounded refresh receipts as offboarding evidence; only configuration/checkpoints are removed.
            db.execute('DELETE FROM profiles WHERE id=?',(profile['id'],))
    return {'deleted': True, 'output_datasets_retained': True, 'refresh_receipts_retained': True}
