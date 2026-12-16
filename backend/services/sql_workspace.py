"""Bounded, read-only SQL execution and workspace-local saved queries."""

import json
import math
import os
import sqlite3
import time
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from functools import wraps
from threading import BoundedSemaphore, RLock
from uuid import uuid4

import pandas as pd
import psycopg
import sqlglot
from fastapi import HTTPException
from sqlglot import exp

from services.datasets import column_names, read_json, write_json

MAX_ROWS = 1000
TIMEOUT_SECONDS = 5
MAX_RESULT_BYTES = 5 * 1024 * 1024
MAX_INPUT_BYTES = 32 * 1024 * 1024
MAX_INPUT_MEMORY_BYTES = 64 * 1024 * 1024
MAX_INPUT_CELLS = 2_000_000
MAX_CONCURRENT_QUERIES = 2
_query_slots = BoundedSemaphore(MAX_CONCURRENT_QUERIES)
_sqlite_casefold = str.maketrans('ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')
_saved_lock = RLock()
_forbidden_nodes = {
    'insert', 'update', 'delete', 'create', 'drop', 'alter', 'merge', 'copy',
    'command', 'transaction', 'commit', 'rollback', 'grant', 'revoke', 'into',
    'lock', 'pragma', 'attach', 'detach', 'execute', 'use', 'set', 'truncate',
}
_unsafe_functions = {
    'load_extension', 'readfile', 'writefile', 'set_config', 'nextval', 'setval',
    'lo_import', 'lo_export', 'lo_get', 'lo_put', 'lo_create', 'lo_unlink',
    'dblink', 'dblink_exec', 'query_to_xml', 'database_to_xml', 'schema_to_xml',
}


def validate_query(query, source='uploads'):
    try:
        expressions = [item for item in sqlglot.parse(query, read='postgres' if source == 'postgres' else 'sqlite') if item is not None]
    except sqlglot.errors.SqlglotError as exc:
        raise HTTPException(422, 'Enter one valid SELECT query.') from exc
    except (RecursionError, TypeError) as exc:
        # The native parser can report exhausted nesting as a ParserCore TypeError.
        raise HTTPException(422, 'The SQL parser could not process this query. Simplify nested expressions or unsupported syntax.') from exc
    if len(expressions) != 1 or not isinstance(expressions[0], (exp.Select, exp.SetOperation)):
        raise HTTPException(422, 'Only one read-only SELECT query is allowed.')
    expression = expressions[0]
    for node in expression.walk():
        if node.key.lower() in _forbidden_nodes:
            raise HTTPException(422, 'Only read-only SELECT queries are allowed; writes and locking clauses are blocked.')
        if isinstance(node, exp.Func):
            name = (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).lower()
            if name in _unsafe_functions or name.startswith(('pg_', 'dblink', 'lo_')):
                raise HTTPException(422, 'This function is unavailable in the read-only SQL workspace.')
    return expression


def bounded_sql(function):
    """Reject excess work before opening DB connections or copying input frames."""
    @wraps(function)
    def run(*args, **kwargs):
        if not _query_slots.acquire(blocking=False):
            raise HTTPException(429, 'The SQL workspace is busy. Retry shortly.', headers={'Retry-After': '1'})
        try:
            return function(*args, **kwargs)
        finally:
            _query_slots.release()
    return run


def _check_deadline(deadline):
    if time.monotonic() >= deadline:
        raise HTTPException(422, 'SQL execution exceeded the 5 second limit.')


def _snapshot(store, dataset_ids, deadline=None):
    deadline = time.monotonic() + TIMEOUT_SECONDS if deadline is None else deadline
    identifiers = [store.identifier(identifier) for identifier in dataset_ids]
    if len(identifiers) > 10:
        raise HTTPException(422, 'Select at most 10 uploaded datasets per query.')
    if len(set(identifiers)) != len(identifiers):
        raise HTTPException(422, 'Select each uploaded dataset only once; use SQL table aliases for self joins.')
    snapshots = []
    input_bytes = memory_bytes = cells = 0
    for index, dataset_id in enumerate(identifiers, 1):
        _check_deadline(deadline)
        lock = store.lock(dataset_id)
        if not lock.acquire(timeout=max(0, deadline - time.monotonic())):
            _check_deadline(deadline)
            raise HTTPException(422, 'SQL input is busy. Retry shortly.')
        try:
            folder = store.path(dataset_id)
            input_bytes += (folder / 'working.csv').stat().st_size
            if input_bytes > MAX_INPUT_BYTES:
                raise HTTPException(422, 'SQL input exceeds the 32 MB limit. Select fewer or smaller datasets.')
            frame = store.frame(folder)
            _check_deadline(deadline)
            cells += frame.size
            memory_bytes += int(frame.memory_usage(index=True, deep=True).sum())
            if cells > MAX_INPUT_CELLS or memory_bytes > MAX_INPUT_MEMORY_BYTES:
                raise HTTPException(422, 'SQL input exceeds the memory or cell limit. Select fewer or smaller datasets.')
            # SQLite folds ASCII identifiers only; non-ASCII case pairs are distinct.
            names = [str(column).translate(_sqlite_casefold) for column in frame.columns]
            if len(names) != len(set(names)):
                raise HTTPException(422, 'SQLite column names are case-insensitive. Rename columns that differ only by case before querying.')
            metadata = read_json(folder / 'metadata.json')
            snapshots.append((frame, {
                'id': metadata['id'], 'version': frame.attrs.get('dataset_version', 'original'),
                'table': f'dataset_{index}', 'filename': metadata['filename'],
            }))
        finally:
            lock.release()
    return snapshots


@bounded_sql
def upload_schema(store, dataset_ids):
    return {'source': 'uploads', 'tables': [
        {'name': source['table'], 'dataset_id': source['id'], 'version': source['version'],
         'filename': source['filename'], 'rows': len(frame),
         'columns': [{'name': str(column), 'type': str(frame[column].dtype)} for column in frame.columns]}
        for frame, source in _snapshot(store, dataset_ids)
    ]}


def _plain(value):
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, (bytes, memoryview)):
        return bytes(value).hex()
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _result(description, raw_rows):
    names = column_names([str(column[0]).strip() for column in description])
    rows = [dict(zip(names, map(_plain, row))) for row in raw_rows[:MAX_ROWS]]
    if len(json.dumps(rows, allow_nan=False).encode('utf-8')) > MAX_RESULT_BYTES:
        raise HTTPException(422, 'The SQL result exceeds 5 MB. Select fewer or smaller columns.')
    types = {}
    for index, name in enumerate(names):
        values = [row[index] for row in raw_rows[:MAX_ROWS] if row[index] is not None]
        types[name] = ('datetime' if values and all(isinstance(value, datetime) for value in values) else
                       'date' if values and all(isinstance(value, date) for value in values) else
                       'number' if values and all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in values) else 'text')
    return {'columns': names, 'rows': rows, 'row_count': len(rows), 'truncated': len(raw_rows) > MAX_ROWS, 'column_types': types}


def _projection_metadata(expression, snapshots, result):
    """Propagate explicit logical meaning through direct SQL projections/aliases.

    Computed expressions keep the executed result type. Unknown/ambiguous lineage
    never borrows a similarly named source column's date semantics.
    """
    if not isinstance(expression, exp.Select):
        return
    sources = {}
    for table in expression.find_all(exp.Table):
        match = next(((frame, source) for frame, source in snapshots if table.name.casefold() == source['table'].casefold()), None)
        if match:
            sources[table.alias_or_name.casefold()] = match[0]
    logical, timezones = {}, {}
    for projection in expression.expressions:
        item = projection.this if isinstance(projection, exp.Alias) else projection
        if isinstance(item, exp.Column) and not item.is_star:
            frames = [frame for alias, frame in sources.items() if (not item.table or item.table.casefold() == alias) and item.name in frame]
            if len(frames) == 1:
                name, frame = projection.alias_or_name, frames[0]
                dtype = frame.attrs.get('logical_types', {}).get(item.name)
                if dtype and name in result['column_types']:
                    logical[name] = dtype
                    result['column_types'][name] = dtype
                    if item.name in frame.attrs.get('column_timezones', {}):
                        timezones[name] = frame.attrs['column_timezones'][item.name]
        elif isinstance(item, exp.Star) or (isinstance(item, exp.Column) and item.is_star):
            frames = [frame for alias, frame in sources.items() if not isinstance(item, exp.Column) or not item.table or item.table.casefold() == alias]
            for frame in frames:
                for name, dtype in frame.attrs.get('logical_types', {}).items():
                    if name in result['column_types'] and sum(name in other for other in frames) == 1:
                        result['column_types'][name] = logical[name] = dtype
                        if name in frame.attrs.get('column_timezones', {}):
                            timezones[name] = frame.attrs['column_timezones'][name]
    result['logical_types'], result['column_timezones'] = logical, timezones


def query_uploads(store, request, expression, deadline=None):
    deadline = time.monotonic() + TIMEOUT_SECONDS if deadline is None else deadline
    snapshots = _snapshot(store, request.dataset_ids, deadline)
    _check_deadline(deadline)
    aliases = {source['table'].lower() for _, source in snapshots}
    connection = sqlite3.connect(':memory:')
    try:
        connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1024 * 1024)
        connection.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        for frame, source in snapshots:
            _check_deadline(deadline)
            try:
                frame.to_sql(source['table'], connection, index=False)
            except OverflowError as exc:
                raise HTTPException(422, 'An input integer exceeds SQLite\'s signed 64-bit range. Convert that column to text before querying.') from exc
            _check_deadline(deadline)
        # SQLite's authorizer enforces the policy even if an unusual AST passes validation.
        def authorize(action, first, second, database, trigger):
            if action == sqlite3.SQLITE_READ:
                return sqlite3.SQLITE_OK if (first or '').lower() in aliases else sqlite3.SQLITE_DENY
            if action in {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE}:
                return sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_FUNCTION and (second or '').lower() not in _unsafe_functions:
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY
        connection.set_authorizer(authorize)
        cursor = connection.execute(request.query)
        result = _result(cursor.description, cursor.fetchmany(MAX_ROWS + 1))
        _projection_metadata(expression, snapshots, result)
        return result, [source for _, source in snapshots]
    except sqlite3.Error as exc:
        if 'interrupted' in str(exc).lower():
            raise HTTPException(422, 'SQL execution exceeded the 5 second limit.') from exc
        raise HTTPException(422, 'SQL could not run. Check table aliases, column names, and supported SQLite syntax.') from exc
    finally:
        connection.close()


def _dsn(secret=None):
    value = secret.get_secret_value() if secret is not None else os.getenv('EDA_POSTGRES_DSN', '')
    if not value:
        raise HTTPException(422, 'Provide a PostgreSQL connection string or configure EDA_POSTGRES_DSN on the server.')
    return value


@contextmanager
def postgres_connection(secret=None, *, trusted=False):
    # Each request owns its connection. Credentials never enter dataset or saved-query metadata.
    try:
        from services.database_boundary import connection_parameters
        supplied = connection_parameters(_dsn(secret)) if secret is not None and not trusted else {}
        with psycopg.connect('' if supplied else _dsn(secret), **supplied, connect_timeout=5, autocommit=True) as connection:
            with connection.transaction():
                with connection.cursor() as cursor:
                    cursor.execute('SET TRANSACTION READ ONLY')
                    cursor.execute("SET LOCAL statement_timeout = '5000ms'")
                    cursor.execute("SET LOCAL lock_timeout = '1000ms'")
                    cursor.execute("SET LOCAL idle_in_transaction_session_timeout = '5000ms'")
                yield connection
    except HTTPException:
        raise
    except psycopg.Error as exc:
        # Database errors can contain connection passwords, hostnames, query text or literal values.
        if getattr(exc, 'sqlstate', None) == '57014':
            raise HTTPException(422, 'SQL execution exceeded the 5 second limit.') from exc
        raise HTTPException(422, 'PostgreSQL request failed. Check the connection, read-only privileges, and query syntax.') from exc


@bounded_sql
def test_postgres(secret=None, *, trusted=False):
    with postgres_connection(secret, trusted=trusted) as connection:
        with connection.cursor() as cursor:
            cursor.execute('SHOW transaction_read_only')
            readonly = cursor.fetchone()[0] == 'on'
    return {'connected': True, 'read_only': readonly}


@bounded_sql
def postgres_schema(secret=None):
    with postgres_connection(secret) as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT table_schema, table_name, column_name, data_type
                FROM information_schema.columns
                WHERE table_schema NOT IN ('pg_catalog', 'information_schema')
                  AND has_table_privilege(format('%I.%I', table_schema, table_name), 'SELECT')
                ORDER BY table_schema, table_name, ordinal_position
                LIMIT 5001
            """)
            columns = cursor.fetchall()
    tables = {}
    for schema, table, column, dtype in columns[:5000]:
        entry = tables.setdefault((schema, table), {'name': table, 'schema': schema, 'columns': []})
        entry['columns'].append({'name': column, 'type': dtype})
    return {'source': 'postgres', 'tables': list(tables.values()), 'truncated': len(columns) > 5000}


def query_postgres(request, expression):
    with postgres_connection(request.dsn) as connection:
        with connection.cursor() as cursor:
            cursor.execute(f'SELECT * FROM ({expression.sql(dialect="postgres")}) AS _eda_result LIMIT {MAX_ROWS + 1}')
            result = _result(cursor.description, cursor.fetchmany(MAX_ROWS + 1))
    sources = [{'schema': table.db or 'public', 'table': table.name} for table in expression.find_all(exp.Table)]
    return result, sources


@bounded_sql
def execute_query(store, request):
    start = time.monotonic()
    expression = validate_query(request.query, request.source)
    result, sources = query_uploads(store, request, expression, start + TIMEOUT_SECONDS) if request.source == 'uploads' else query_postgres(request, expression)
    result.update({'source': request.source, 'sources': sources, 'elapsed_ms': round((time.monotonic() - start) * 1000, 2)})
    if request.materialize:
        if not result['rows']:
            raise HTTPException(422, 'An empty result cannot be materialized. Run a query that returns data.')
        frame = pd.DataFrame(result['rows'], columns=result['columns'], dtype=object)
        content = frame.to_csv(index=False).encode('utf-8')
        filename = ((request.name or 'SQL result').replace('\\', '/').split('/')[-1] or 'SQL result')
        # Use the executed result's values as the schema authority. Numeric-looking
        # strings (including Decimal exports) must retain their text identity.
        metadata = store.create(filename if filename.lower().endswith('.csv') else filename + '.csv', content,
                                column_types=result['column_types'], import_options={
                                    'logical_types': result.get('logical_types', {}), 'column_timezones': result.get('column_timezones', {})})
        metadata['provenance'] = {'type': 'sql', 'source': request.source, 'query': request.query,
                                  'sources': sources, 'truncated': result['truncated'],
                                  'row_limit': MAX_ROWS, 'created_at': datetime.now(timezone.utc).isoformat()}
        with store.lock(metadata['id']):
            write_json(store.path(metadata['id']) / 'metadata.json', metadata)
        result['dataset'] = metadata
    return result


def _saved_path(store):
    return store.root / '.sql-workspace' / 'saved.json'


def saved_queries(store):
    with _saved_lock:
        path = _saved_path(store)
        return read_json(path) if path.is_file() else []


def save_query(store, request, identifier=None):
    validate_query(request.query, request.source)
    with _saved_lock:
        rows = saved_queries(store)
        if identifier is not None and not any(row['id'] == identifier for row in rows):
            raise HTTPException(404, 'Saved query not found.')
        payload = {**request.model_dump(), 'id': identifier or str(uuid4()), 'updated_at': datetime.now(timezone.utc).isoformat()}
        rows = [row for row in rows if row['id'] != payload['id']]
        rows.insert(0, payload)
        _write_saved(store, rows)
        return payload


def delete_saved_query(store, identifier):
    with _saved_lock:
        rows = saved_queries(store)
        remaining = [row for row in rows if row['id'] != identifier]
        if len(remaining) == len(rows):
            raise HTTPException(404, 'Saved query not found.')
        _write_saved(store, remaining)


def _write_saved(store, rows):
    path = _saved_path(store)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f'{uuid4()}.tmp')
    try:
        temporary.write_text(json.dumps(rows, ensure_ascii=False, allow_nan=False), encoding='utf-8')
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
