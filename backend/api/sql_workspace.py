import os
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from services import sql_workspace as sql
from core.workspace_context import workspace_user


class ConnectionRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    dsn: SecretStr | None = Field(default=None, max_length=4096)


class SchemaRequest(ConnectionRequest):
    source: Literal['uploads', 'postgres'] = 'uploads'
    dataset_ids: list[str] = Field(default_factory=list, max_length=10)


class QueryRequest(SchemaRequest):
    query: str = Field(min_length=1, max_length=50000)
    materialize: bool = False
    name: str | None = Field(default=None, min_length=1, max_length=150)


class SavedQueryRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=1, max_length=150)
    query: str = Field(min_length=1, max_length=50000)
    source: Literal['uploads', 'postgres'] = 'uploads'
    dataset_ids: list[str] = Field(default_factory=list, max_length=10)


def build_router(store):
    router = APIRouter(prefix='/api/sql', tags=['SQL workspace'])

    def require_postgres_access(dsn=None):
        user = workspace_user.get()
        if dsn is None and user and user["role"] != "admin":
            raise HTTPException(403, "Only administrators can access the server-configured PostgreSQL source. Share query-result datasets with other accounts.")

    @router.get('/connection')
    def connection_status():
        user = workspace_user.get()
        return {'configured': bool(os.getenv('EDA_POSTGRES_DSN')) if not user or user['role'] == 'admin' else False}

    @router.post('/connection/test')
    def connection_test(request: ConnectionRequest):
        require_postgres_access(request.dsn)
        return sql.test_postgres(request.dsn)

    @router.get('/schema')
    def schema(source: Literal['uploads', 'postgres'] = 'uploads', dataset_ids: str = Query('', max_length=1000)):
        if source == 'postgres':
            require_postgres_access()
        ids = [value.strip() for value in dataset_ids.split(',') if value.strip()]
        if len(ids) > 10:
            raise HTTPException(422, 'Select at most 10 uploaded datasets per query.')
        return sql.upload_schema(store, ids) if source == 'uploads' else sql.postgres_schema()

    @router.post('/schema')
    def request_schema(request: SchemaRequest):
        if request.source == 'postgres':
            require_postgres_access(request.dsn)
        return sql.upload_schema(store, request.dataset_ids) if request.source == 'uploads' else sql.postgres_schema(request.dsn)

    @router.post('/query')
    def query(request: QueryRequest):
        if request.source == 'postgres':
            require_postgres_access(request.dsn)
        return sql.execute_query(store, request)

    @router.get('/saved')
    def saved():
        return sql.saved_queries(store)

    @router.post('/saved', status_code=201)
    def save(request: SavedQueryRequest):
        return sql.save_query(store, request)

    @router.put('/saved/{identifier}')
    def update(identifier: UUID, request: SavedQueryRequest):
        return sql.save_query(store, request, str(identifier))

    @router.delete('/saved/{identifier}', status_code=204)
    def delete(identifier: UUID):
        sql.delete_saved_query(store, str(identifier))
        return Response(status_code=204)

    return router
