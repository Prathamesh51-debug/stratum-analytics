import io
import shutil
from pathlib import Path
from uuid import UUID, uuid4

import pandas as pd
from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from core.agent import API_KEY, MODEL, ChatRequest, chat
from core.access import install_access, build_router as build_access_router
from core.usage import UsageLedger
from api.sql_workspace import build_router as build_sql_router
from api.business import build_router as build_business_router
from api.operations import build_router as build_operations_router
from api.evaluation import build_router as build_evaluation_router
from api.preparation import build_router as build_preparation_router
from api.analyst_delivery import build_router as build_delivery_router
from api.platform import build_router as build_platform_router
import config
from core.response_parser import ChatReply
from services.analysis import overview, quality, records, statistics
from services.datasets import Cleaning, Confirmation, DatasetStore, read_json, working_version
from services.exports import make_report, make_excel
from services.business import BusinessService, source

ROOT = Path(__file__).resolve().parent
from core import cloud_workspace
cloud = cloud_workspace.configure(config.STORAGE_DIR)
store = DatasetStore(config.STORAGE_DIR)
MAX_UPLOAD = 25 * 1024 * 1024
app = FastAPI(title="Stratum Analytics", version="1.0")
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
                   allow_methods=["*"], allow_headers=["*"])


install_access(app, store)
app.include_router(build_access_router(store))
app.include_router(build_sql_router(store))
app.include_router(build_business_router(store))
app.include_router(build_operations_router(store))
app.include_router(build_evaluation_router(store))
app.include_router(build_preparation_router(store))
app.include_router(build_delivery_router(store))
app.include_router(build_platform_router(store))
if cloud is not None:
    app.add_middleware(cloud_workspace.CloudWorkspaceMiddleware, workspace=cloud)


@app.get("/api/health")
def health():
    return {"status": "ok", "analyst": "openai" if API_KEY else "local", "model": MODEL if API_KEY else None}


@app.get("/api/dataset")
def datasets():
    return store.list()


@app.get("/api/sample")
def sample():
    path = ROOT.parent / "sample_data" / "sales_dataset.csv"
    if not path.is_file():
        raise HTTPException(404, "The sample CSV is unavailable.")
    return download(path.read_bytes(), "text/csv", path.name)


@app.post("/api/dataset/upload", status_code=201)
async def upload(file: UploadFile = File(...)):
    try:
        if not file.filename or not file.filename.lower().endswith(".csv"):
            raise HTTPException(422, "Choose a .csv file.")
        content = await file.read(MAX_UPLOAD + 1)
        if len(content) > MAX_UPLOAD:
            raise HTTPException(413, "This CSV exceeds the 25 MB upload limit.")
        return await run_in_threadpool(store.create, file.filename, content)
    finally:
        await file.close()


@app.get("/api/dataset/{dataset_id}/info")
def info(dataset_id: str):
    with store.lock(dataset_id):
        folder = store.path(dataset_id)
        frame = store.frame(folder)
        return {**read_json(folder / "metadata.json"), "rows": len(frame), "columns": frame.columns.tolist(), "version": frame.attrs["dataset_version"]}


@app.get("/api/dataset/{dataset_id}/preview")
def preview(dataset_id: str, page: int = Query(1, ge=1), size: int = Query(10, ge=1, le=100),
            search: str = Query("", max_length=250)):
    with store.lock(dataset_id):
        frame = store.frame(store.path(dataset_id))
    if search:
        matching = frame.apply(lambda column: column.astype("string").str.contains(search, regex=False, case=False, na=False))
        frame = frame.loc[matching.any(axis=1)]
    offset = (page - 1) * size
    return {"total": len(frame), "rows": records(frame.iloc[offset:offset + size]),
            "columns": frame.columns.tolist(), "page": page, "size": size}


@app.get("/api/dataset/{dataset_id}/eda")
def eda(dataset_id: str):
    with store.lock(dataset_id):
        frame = store.frame(store.path(dataset_id))
    return overview(frame)


@app.get("/api/dataset/{dataset_id}/statistics")
def stats(dataset_id: str):
    with store.lock(dataset_id):
        frame = store.frame(store.path(dataset_id))
    return statistics(frame)


@app.get("/api/dataset/{dataset_id}/quality")
def data_quality(dataset_id: str):
    with store.lock(dataset_id):
        frame = store.frame(store.path(dataset_id))
    return quality(frame)


@app.post("/api/dataset/{dataset_id}/clean")
def clean(dataset_id: str, request: Cleaning):
    with store.lock(dataset_id):
        return store.clean(store.path(dataset_id), request)


@app.get("/api/dataset/{dataset_id}/cleaning-history")
def cleaning_history(dataset_id: str):
    with store.lock(dataset_id):
        return read_json(store.path(dataset_id) / "cleaning_history.json")


@app.post("/api/dataset/{dataset_id}/undo")
def undo(dataset_id: str, request: Confirmation):
    with store.lock(dataset_id):
        return store.undo(store.path(dataset_id), request)


@app.post("/api/agent/chat", response_model=ChatReply)
def analyst(request: ChatRequest):
    with store.lock(request.dataset_id):
        folder = store.path(request.dataset_id)
        ledger = UsageLedger(store.root / ".system")
        reservation_day = ledger.reserve()
        owner_ledger = UsageLedger(store._base_root / '.system' / 'provider-budget', site=True) if API_KEY else None
        owner_day = owner_ledger.reserve() if owner_ledger else None
        result = chat(folder, store.frame(folder), request)
        ledger.record(result.usage, day=reservation_day)
        if owner_ledger:
            owner_ledger.record(result.usage, day=owner_day)
        return result


@app.get("/api/usage")
def usage():
    return UsageLedger(store.root / ".system").snapshot()


@app.get("/api/dataset/{dataset_id}/charts")
def charts(dataset_id: str):
    with store.lock(dataset_id):
        folder = store.path(dataset_id)
        version = working_version(read_json(folder / "cleaning_history.json"))
        paths = sorted((folder / "generated_charts").glob("*.json"), key=lambda path: path.stat().st_mtime)
        return [chart for chart in map(read_json, paths) if chart.get("version", "original") == version]


@app.get("/api/dataset/{dataset_id}/charts/{chart_id}.png")
def chart_image(dataset_id: str, chart_id: UUID):
    with store.lock(dataset_id):
        path = store.path(dataset_id) / "generated_charts" / f"{chart_id}.png"
        if not path.is_file():
            raise HTTPException(404, "Chart not found.")
        return download(path.read_bytes(), "image/png", "analysis-chart.png")


def download(content, media_type, filename):
    return Response(content, media_type=media_type,
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@app.get("/api/dataset/{dataset_id}/export/csv")
def export_csv(dataset_id: str):
    with store.lock(dataset_id):
        return download((store.path(dataset_id) / "working.csv").read_bytes(), "text/csv", "cleaned-data.csv")


@app.get("/api/dataset/{dataset_id}/export/excel")
def export_excel(dataset_id: str):
    with store.lock(dataset_id):
        frame = store.frame(store.path(dataset_id))
    return download(make_excel(frame), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "cleaned-data.xlsx")


@app.post("/api/dataset/{dataset_id}/report")
def report(dataset_id: str):
    with store.lock(dataset_id):
        folder = store.path(dataset_id)
        path = folder / "reports" / "analysis.pdf"
        content = make_report(path, read_json(folder / "metadata.json"), store.frame(folder), folder)
        return download(content, "application/pdf", "eda-report.pdf")


@app.get("/api/dataset/{dataset_id}/reports/{filename}")
def saved_report(dataset_id: str, filename: str):
    import re
    if not re.fullmatch(r"[a-f0-9-]+-(?:original|[a-f0-9-]+)\.pdf", filename):
        raise HTTPException(404, "Report not found.")
    with store.lock(dataset_id):
        path = store.path(dataset_id) / "reports" / filename
        if not path.is_file():
            raise HTTPException(404, "Report not found.")
        return download(path.read_bytes(), "application/pdf", "eda-report.pdf")


@app.get("/api/business/runs/{run_id}/pdf")
def workflow_pdf(run_id: str):
    service = BusinessService(store)
    run = service.load_saved("runs", run_id, "Run")
    expected = {item["dataset_id"]: item["version"] for item in run["sources"]}
    try:
        with service.snapshots(list(expected)) as frames:
            if any(source(identifier, frame)["version"] != expected[identifier] for identifier, frame in frames.items()):
                raise HTTPException(409, "The source data changed after this run. Rerun the workflow before generating its PDF.")
            folder = store.path(run["dataset_id"])
            path = folder / "reports" / f"run-{UUID(run_id)}.pdf"
            content = make_report(path, read_json(folder / "metadata.json"), frames[run["dataset_id"]], folder, run=run)
            return download(content, "application/pdf", "business-report.pdf")
    except HTTPException as exc:
        if exc.status_code == 404:
            raise HTTPException(409, "A source dataset for this run was deleted. Replace it and rerun before exporting.") from exc
        raise


@app.delete("/api/dataset/{dataset_id}", status_code=204)
def delete(dataset_id: str):
    with store.lock(dataset_id):
        folder = store.path(dataset_id)
        removed = store.root / f".deleted-{uuid4()}"
        folder.rename(removed)
        try:
            shutil.rmtree(removed)
        except OSError as exc:
            raise HTTPException(500, "The dataset was removed from the workspace, but some files could not be deleted.") from exc
    return Response(status_code=204)


if config.FRONTEND_DIR.is_dir():
    app.mount("/assets", StaticFiles(directory=config.FRONTEND_DIR / "assets"), name="assets")

    @app.get("/favicon.svg", include_in_schema=False)
    def brand_icon():
        return FileResponse(config.FRONTEND_DIR / "favicon.svg", media_type="image/svg+xml")

    @app.get("/favicon.png", include_in_schema=False)
    def favicon():
        return FileResponse(config.FRONTEND_DIR / "favicon.png")

    @app.get("/", include_in_schema=False)
    def workspace():
        return FileResponse(config.FRONTEND_DIR / "index.html", headers={"Cache-Control": "no-cache"})
else:
    app.add_api_route("/", health, methods=["GET"])
