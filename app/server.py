from __future__ import annotations

from pathlib import Path
from threading import Thread

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.config import load_settings
from app.pipeline import JobStore, run_evaluation


settings = load_settings()
for directory in (
    settings.uploads_dir,
    settings.output_dir,
    settings.temp_dir,
    settings.jobs_dir,
):
    directory.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Presentation & Soft skills evaluator")
app.mount("/static", StaticFiles(directory=settings.root_dir / "static"), name="static")
app.mount("/artifacts", StaticFiles(directory=settings.output_dir), name="artifacts")
templates = Jinja2Templates(directory=str(settings.root_dir / "templates"))
job_store = JobStore(settings.jobs_dir)

ALLOWED_EXTENSIONS = {".avi", ".m4v", ".mov", ".mp4", ".mpeg", ".mpg", ".webm"}
CHUNK_SIZE = 1024 * 1024


async def _save_upload(file: UploadFile, job_id: str) -> Path:
    extension = Path(file.filename or "").suffix.lower()
    content_length = file.headers.get("content-length")
    if extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Unsupported file type.")
    if content_length:
        try:
            if int(content_length) > settings.max_upload_bytes:
                raise HTTPException(
                    status_code=413,
                    detail=f"File exceeds the {settings.max_upload_mb}MB upload limit.",
                )
        except ValueError:
            pass

    target_dir = settings.uploads_dir / job_id
    target_dir.mkdir(parents=True, exist_ok=True)
    destination = target_dir / (Path(file.filename or "presentation").name)

    total_bytes = 0
    try:
        with destination.open("wb") as handle:
            while True:
                chunk = await file.read(CHUNK_SIZE)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > settings.max_upload_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"File exceeds the {settings.max_upload_mb}MB upload limit.",
                    )
                handle.write(chunk)
    except HTTPException:
        if destination.exists():
            destination.unlink()
        raise
    finally:
        await file.close()

    return destination


def _run_job(job_id: str, source_path: Path) -> None:
    job_store.update(
        job_id,
        status="processing",
        stage="starting",
        progress=10,
        message="Preparing the uploaded video for evaluation.",
    )
    try:
        result = run_evaluation(
            settings,
            job_id,
            source_path,
            progress_callback=lambda stage, progress, message, live_state: job_store.update(
                job_id,
                status="processing",
                stage=stage,
                progress=progress,
                message=message,
                live_state=live_state,
            ),
        )
    except Exception as exc:  # noqa: BLE001
        job_store.update(
            job_id,
            status="failed",
            stage="failed",
            message="Evaluation failed.",
            error=str(exc),
        )
        return

    job_store.update(
        job_id,
        status="completed",
        stage="completed",
        progress=100,
        message="Evaluation completed.",
        live_state=result.get("live_state"),
        result=result,
    )


@app.get("/", response_class=HTMLResponse)
async def index(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "max_upload_mb": settings.max_upload_mb,
            "mock_scoring": settings.mock_scoring,
            "judge_provider": settings.judge_provider,
        },
    )


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/evaluations")
async def create_evaluation(file: UploadFile = File(...)) -> JSONResponse:
    if not file.filename:
        raise HTTPException(status_code=400, detail="A video file is required.")
    job = job_store.create(file.filename)
    try:
        source_path = await _save_upload(file, job.job_id)
    except HTTPException as exc:
        job_store.update(
            job.job_id,
            status="failed",
            message="Upload failed.",
            error=exc.detail,
        )
        raise
    worker = Thread(target=_run_job, args=(job.job_id, source_path), daemon=True)
    worker.start()
    return JSONResponse(
        {
            "job_id": job.job_id,
            "status": job.status,
            "stage": job.stage,
            "progress": job.progress,
            "message": job.message,
            "live_state": job.live_state,
        },
        status_code=202,
    )


@app.get("/api/evaluations/{job_id}")
async def get_evaluation(job_id: str) -> JSONResponse:
    job = job_store.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Evaluation job not found.")
    return JSONResponse(
        {
            "job_id": job.job_id,
            "status": job.status,
            "stage": job.stage,
            "progress": job.progress,
            "created_at": job.created_at,
            "updated_at": job.updated_at,
            "message": job.message,
            "error": job.error,
            "live_state": job.live_state,
            "result": job.result,
        }
    )
