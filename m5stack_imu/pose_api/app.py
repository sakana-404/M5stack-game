from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, File, HTTPException, UploadFile
from pydantic import BaseModel, Field
from fastapi.staticfiles import StaticFiles

from .camera import CameraManager
from .recognizer import InferenceError, PoseRecognizer

MAX_IMAGE_BYTES = 10 * 1024 * 1024
recognizer = PoseRecognizer()
camera = CameraManager(recognizer)


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    try:
        await asyncio.to_thread(camera.stop)
    except TimeoutError:
        raise RuntimeError("伺服器關閉時攝影機執行緒未能停止")


app = FastAPI(title="M5Stack Game Pose API", version="1.0.0", lifespan=lifespan)
GAME_FRONTEND_DIR = Path(__file__).resolve().parents[1] / "game_frontend"
app.mount(
    "/game",
    StaticFiles(directory=str(GAME_FRONTEND_DIR), html=True),
    name="game",
)


class CameraStartRequest(BaseModel):
    device: int = Field(default=0, ge=0)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/pose/predict")
async def predict_pose(file: Annotated[UploadFile, File()]) -> dict:
    content = await file.read(MAX_IMAGE_BYTES + 1)
    if len(content) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="影像檔案不可大於 10 MB")
    try:
        return await asyncio.to_thread(recognizer.predict_image_bytes, content)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except InferenceError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/camera/start")
def start_camera(request: CameraStartRequest | None = None) -> dict:
    try:
        return camera.start(request.device if request is not None else 0)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/camera/stop")
def stop_camera() -> dict:
    try:
        return camera.stop()
    except TimeoutError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/camera/status")
def camera_status() -> dict:
    return camera.status()


@app.get("/api/pose/latest")
def latest_pose() -> dict:
    result = camera.latest()
    if result is None:
        status = camera.status()
        if status["error"]:
            raise HTTPException(status_code=503, detail=status["error"])
        raise HTTPException(status_code=409, detail="尚無攝影機辨識結果，請先啟動攝影機")
    return result
