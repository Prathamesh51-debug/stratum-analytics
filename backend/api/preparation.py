import json

from fastapi import APIRouter, File, Form, HTTPException, UploadFile, Query, Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from services.preparation import (ImportOptions, PreparationService, RecipeApply,
                                  RecipePreview, RecipeRequest, RecipeUpdate)

MAX_UPLOAD = 25 * 1024 * 1024


def build_router(store):
    router = APIRouter(prefix="/api", tags=["preparation"])
    service = PreparationService(store)

    async def interpret(file, options, commit=False, confirmed=False):
        try:
            try:
                settings = ImportOptions.model_validate(json.loads(options))
            except (ValueError, TypeError, ValidationError) as exc:
                raise HTTPException(422, "Import options must be valid JSON with supported settings: " + str(exc)[:500]) from exc
            content = await file.read(MAX_UPLOAD + 1)
            if len(content) > MAX_UPLOAD:
                raise HTTPException(413, "This CSV exceeds the 25 MB upload limit.")
            return await run_in_threadpool(service.import_file, file.filename, content, settings,
                                           commit=commit, confirmed=confirmed)
        finally:
            await file.close()

    @router.post("/import/preview")
    async def preview_import(file: UploadFile = File(...), options: str = Form("{}")):
        return await interpret(file, options)

    @router.post("/import/commit", status_code=201)
    async def commit_import(file: UploadFile = File(...), options: str = Form("{}"), confirmed: bool = Form(False)):
        return await interpret(file, options, commit=True, confirmed=confirmed)

    @router.get("/recipes")
    def recipes():
        return service.recipes()

    @router.post("/recipes", status_code=201)
    def save_recipe(request: RecipeRequest):
        return service.save_recipe(request)

    @router.post("/recipes/{recipe_id}/preview")
    def preview_recipe(recipe_id: str, request: RecipePreview):
        return service.run_recipe(recipe_id, request)

    @router.put("/recipes/{recipe_id}")
    def update_recipe(recipe_id: str, request: RecipeUpdate):
        return service.update_recipe(recipe_id, request)

    @router.delete("/recipes/{recipe_id}", status_code=204)
    def delete_recipe(recipe_id: str, expected_revision: int = Query(..., ge=1)):
        service.delete_recipe(recipe_id, expected_revision)
        return Response(status_code=204)

    @router.post("/recipes/{recipe_id}/apply")
    def apply_recipe(recipe_id: str, request: RecipeApply):
        return service.run_recipe(recipe_id, request, apply=True)

    return router
