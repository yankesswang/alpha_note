#!/usr/bin/env python3.10
"""
Podcast Note Viewer — FastAPI backend
資料來源：Obsidian 投資筆記（.md）+ data/episodes（音頻、逐字稿）
"""

import os
import threading

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from cache_store import init_cache_db
from library_index import start_index_worker
from library_routes import router as library_router
from library_store import init_library_db
from podcast_routes import router as podcast_router
from reading_routes import router as reading_router
from remote import _prefetch_all_remote, preload_yt_db_cache, start_yt_channel_refresh_worker
from settings import SERVER_HOST, SERVER_PORT, STATIC_DIR
from settings_routes import router as settings_router
from youtube_routes import (
    router as youtube_router,
    start_youtube_auto_transcript_worker,
    start_yt_nightly_note_worker,
)
from youtube_services import _backfill_avatars

app = FastAPI(title="Podcast Note Viewer")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def private_network_access(request: Request, call_next):
    # Chrome Private Network Access: extensions fetching localhost need this header
    if request.headers.get("access-control-request-private-network"):
        if request.method == "OPTIONS":
            return Response(
                status_code=204,
                headers={
                    "Access-Control-Allow-Origin": "*",
                    "Access-Control-Allow-Methods": "*",
                    "Access-Control-Allow-Headers": "*",
                    "Access-Control-Allow-Private-Network": "true",
                },
            )
    response = await call_next(request)
    if request.headers.get("access-control-request-private-network"):
        response.headers["Access-Control-Allow-Private-Network"] = "true"
    return response

app.include_router(podcast_router)
app.include_router(reading_router)
app.include_router(youtube_router)
app.include_router(settings_router)
app.include_router(library_router)


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.on_event("startup")
async def on_startup():
    init_cache_db()
    init_library_db()
    preload_yt_db_cache()  # 同步：把 DB 快取載入記憶體，第一個 request 不用等
    threading.Thread(target=_backfill_avatars, daemon=True).start()
    threading.Thread(target=_prefetch_all_remote, daemon=True).start()
    start_yt_channel_refresh_worker()
    start_youtube_auto_transcript_worker()
    start_yt_nightly_note_worker()
    start_index_worker()


if STATIC_DIR.exists():
    from fastapi.responses import FileResponse

    # 根目錄 = 統一版 UI。舊的兩個介面都保留，隨時可以退回去：
    #   ALPHANOTE_DEFAULT_UI=console → 原本的控制台
    #   ALPHANOTE_DEFAULT_UI=app     → 第一版消費者介面
    _DEFAULT_UI = os.environ.get("ALPHANOTE_DEFAULT_UI", "unified").strip().lower()
    _UI_FILES = {"unified": "alphanote.html", "console": "index.html", "app": "app.html"}

    def _file(name: str):
        return FileResponse(str(STATIC_DIR / name), headers={"Cache-Control": "no-store"})

    @app.get("/", include_in_schema=False)
    def serve_index():
        return _file(_UI_FILES.get(_DEFAULT_UI, "alphanote.html"))

    @app.get("/alphanote", include_in_schema=False)
    def serve_unified():
        """統一版：今天 / 書庫 / 搜尋 / 來源 / 狀態"""
        return _file("alphanote.html")

    @app.get("/app", include_in_schema=False)
    def serve_app():
        """第一版消費者介面（保留）"""
        return _file("app.html")

    @app.get("/console", include_in_schema=False)
    def serve_console():
        """原本的 power-user 控制台（保留）"""
        return _file("index.html")
    app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host=SERVER_HOST, port=SERVER_PORT, reload=True)
