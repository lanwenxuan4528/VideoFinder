"""Loopback-only web adapter for the existing Video Finder CLI."""
from contextlib import asynccontextmanager, closing
from functools import lru_cache
import hmac
import json
import logging
import math
import mimetypes
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import index
import subtitles
import speech
import lyrics
from api_config import load_key
from storage import available_volumes, original_file, source_identity, source_root
from validate import SUFFIXES, VIDEO_DEMUXERS, extract_frame

ROOT = Path(__file__).resolve().parent
DEMO_DB = ROOT / ".tools" / "desktop-three-f6ba8265943b41eea158fc509b52d17b.sqlite3"
DB = Path(os.environ.get("VIDEOFINDER_DB") or
          (DEMO_DB if DEMO_DB.is_file() else index.DEFAULT_DB)).resolve()
PORTABLE_FFMPEG = ROOT / ".tools" / "ffmpeg.exe"
TOKEN = secrets.token_urlsafe(32)
key_config = load_key(ROOT / ".env")
key_verified = threading.Event()


@asynccontextmanager
async def lifespan(app):
    logging.getLogger("uvicorn.error").info("百炼配置：%s", key_config.message)
    initialize_libraries()
    yield


app = FastAPI(title="Video Finder", docs_url=None, redoc_url=None, openapi_url=None,
              lifespan=lifespan)
app.mount("/assets", StaticFiles(directory=ROOT / "web"), name="assets")

lock = threading.Lock()
dialog_lock = threading.Lock()
state = {
    "work": {"running": False, "kind": None, "event": None, "error": None},
    "export": {"running": False, "error": None, "saved": None},
    "subtitles": {"running": False, "error": None},
    "speech": {"running": False, "error": None},
}
subtitle_pause = threading.Event()
speech_pause = threading.Event()


def initialize_libraries():
    fresh = not DB.is_file()
    with closing(index.connect(DB)) as db:
        if fresh:
            index.initialize(db)
        db.executescript("""
        CREATE TABLE IF NOT EXISTS media_libraries(
            id INTEGER PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE UNIQUE
        );
        CREATE TABLE IF NOT EXISTS library_sources(
            library_id INTEGER NOT NULL REFERENCES media_libraries(id) ON DELETE CASCADE,
            source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
            PRIMARY KEY(library_id,source_id)
        );
        """)
        with db:
            if db.execute("INSERT OR IGNORE INTO media_libraries(id,name) VALUES(1,'默认素材库')").rowcount:
                db.execute("INSERT INTO library_sources SELECT 1,id FROM sources")


def require_library(db, library_id):
    if not db.execute("SELECT 1 FROM media_libraries WHERE id=?", (library_id,)).fetchone():
        raise HTTPException(404, "素材库不存在。")


class LibraryName(BaseModel):
    name: str = Field(min_length=1, max_length=60)


@app.post("/api/libraries")
def create_library(body: LibraryName):
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "请输入素材库名称。")
    with closing(index.connect(DB)) as db:
        try:
            with db:
                library_id = db.execute("INSERT INTO media_libraries(name) VALUES(?)", (name,)).lastrowid
        except sqlite3.IntegrityError:
            raise HTTPException(409, "已有同名素材库。") from None
    return {"id": library_id, "name": name}


@app.middleware("http")
async def local_requests(request: Request, call_next):
    if request.url.hostname not in {"localhost", "127.0.0.1"}:
        return JSONResponse({"detail": "仅支持本机访问。"}, status_code=403)
    origin = request.headers.get("origin")
    if origin and origin != f"{request.url.scheme}://{request.url.netloc}":
        return JSONResponse({"detail": "仅接受同源访问。"}, status_code=403)
    if request.method == "POST" and not hmac.compare_digest(
            request.headers.get("x-videofinder-token", ""), TOKEN):
        return JSONResponse({"detail": "会话已变化，请刷新页面。"}, status_code=403)
    response = await call_next(request)
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self'; media-src 'self'; "
        "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    )
    return response


@app.exception_handler(sqlite3.Error)
async def sqlite_error(request, error):
    return JSONResponse({"detail": "无法读取本地索引，请稍后重试并检查数据库。"},
                        status_code=503)


@app.get("/")
def home():
    return FileResponse(ROOT / "web" / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/api/health")
def health():
    return {"app": "VideoFinder"}


def background_state():
    with lock:
        snapshot = {name: value.copy() for name, value in state.items()}
    work = snapshot["work"]
    started = work.pop("started_at", None)
    work["elapsed"] = time.monotonic() - started if started and work["running"] else None
    return snapshot


@app.get("/api/library")
def library(library_id: int = 1):
    videos, sources, libraries, frames = [], [], [], 0
    if DB.is_file():
        with closing(index.connect(DB, readonly=True)) as db:
            require_library(db, library_id)
            libraries = [dict(row) for row in db.execute("SELECT id,name FROM media_libraries ORDER BY id")]
            assigned = {row[0] for row in db.execute("SELECT source_id FROM library_sources WHERE library_id=?", (library_id,))}
            sources = [source for source in index.source_entries(db) if source["id"] in assigned]
            for item in index.video_entries(db, sources={entry["id"]: entry for entry in sources}):
                item.pop("sha256", None)
                item.pop("modified_ns", None)
                videos.append(item)
            for video in videos:
                if video["active_task"] is not None:
                    summary = db.execute("""
                        SELECT COUNT(*) AS frames, MIN(timestamp) AS thumbnail_at
                        FROM frames WHERE task_id=?
                    """, (video["active_task"],)).fetchone()
                    video["thumbnail_at"] = summary["thumbnail_at"]
                    frames += summary["frames"]
    current = [entry for entry in videos if entry["present"]]
    return {
        "token": TOKEN, "key_configured": bool(key_config.secret),
        "key_status": "verified" if key_verified.is_set() else key_config.status,
        "key_message": "北京百炼文本向量请求已验证。" if key_verified.is_set() else key_config.message,
        "sources": sources, "videos": videos, "frames": frames,
        "libraries": libraries, "library_id": library_id,
        "totals": {
            "videos": len(current),
            "complete": sum(v["status"] == "complete" for v in current),
            "failed": sum(v["status"] in {"failed", "offline"} or bool(v["scan_error"]) for v in current),
            "pending": sum(v["status"] in {"pending", "running", "paused"} and not v["scan_error"]
                           for v in current),
        },
        **background_state(),
    }


@app.get("/api/volumes")
def volumes():
    return {"volumes": sorted(available_volumes(), key=lambda item: (not item["external"], item["root"]))}


def cli(*args):
    return [sys.executable, "-X", "utf8", "-u", str(ROOT / "index.py"), "--db", str(DB), *args]


def hide_secret(text):
    return key_config.redact(text)


def reserve(name, **fields):
    with lock:
        if state[name]["running"]:
            raise HTTPException(409, "已有任务运行，请等待当前任务完成。")
        state[name].update(running=True, error=None, **fields)


def update(name, **fields):
    with lock:
        state[name].update(fields)


def run_work(*args, after=None, library_id=None):
    error = None
    written = 0
    saved = {}
    try:
        # stderr is spooled so the child can emit errors while stdout is read line by line.
        with tempfile.TemporaryFile(mode="w+b") as errors:
            with subprocess.Popen(cli(*args), stdout=subprocess.PIPE, stderr=errors,
                                  text=True, encoding="utf8",
                                  env=key_config.environment(),
                                  creationflags=subprocess.CREATE_NO_WINDOW) as process:
                for line in process.stdout:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    saved = {field: event[field] for field in (
                        "event", "completed", "total", "video_id", "errors", "queued",
                        "new", "modified", "image_requests", "file", "error", "paused", "source_id",
                    ) if field in event}
                    if saved.get("event"):
                        if library_id is not None and saved["event"] == "scan":
                            with closing(index.connect(DB)) as db, db:
                                db.execute("INSERT OR IGNORE INTO library_sources VALUES(?,?)",
                                           (library_id, saved["source_id"]))
                        written += int(saved["event"] == "progress")
                        update("work", event=saved, written=written)
                if process.wait():
                    errors.seek(0)
                    error = hide_secret(errors.read(4096).decode("utf8", "replace").strip())
                    error = error or "存在失败或不可用的视频，详情见视频库。"
                if after and saved.get("event") == "analysis_stopped" and not saved.get("paused"):
                    after()
    except (OSError, RuntimeError, sqlite3.Error) as exc:
        error = hide_secret(str(exc))
    finally:
        update("work", running=False, error=error)


def choose_path(mode, initial_directory=None):
    if not dialog_lock.acquire(blocking=False):
        raise HTTPException(409, "请先关闭已打开的 Windows 文件对话框。")
    try:
        command = ["powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass",
                   "-File", str(ROOT / "web_picker.ps1"), mode]
        if initial_directory is not None:
            command.extend(["-InitialDirectory", str(initial_directory)])
        process = subprocess.run(
            command,
            capture_output=True, text=True, encoding="utf8", timeout=180,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if process.returncode:
            raise HTTPException(500, "无法打开 Windows 文件对话框。")
        selected = process.stdout.strip()
        return Path(selected).resolve() if selected else None
    except (OSError, subprocess.TimeoutExpired):
        raise HTTPException(503, "文件对话框不可用或已超时。") from None
    finally:
        dialog_lock.release()


class ScanOptions(BaseModel):
    interval: float = Field(default=15, ge=0.1, le=3600)
    library_id: int = 1


class VolumeScan(ScanOptions):
    volume_id: str = Field(min_length=1, max_length=150)


class FolderScan(ScanOptions):
    volume_id: str | None = Field(default=None, min_length=1, max_length=150)
    relative_path: str | None = Field(default=None, max_length=4096)


def selected_volume(volume_id):
    volume = next((item for item in available_volumes() if item["id"] == volume_id), None)
    if volume is None:
        raise HTTPException(404, "所选存储卷已断开，请刷新列表。")
    return volume


def volume_folder(volume_id, relative_path):
    volume = selected_volume(volume_id)
    root = Path(volume["root"])
    relative = Path(relative_path)
    if relative.anchor or ".." in relative.parts:
        raise HTTPException(400, "请选择磁盘内的目录。")
    candidate = root
    try:
        for part in relative.parts:
            candidate /= part
            if candidate.is_symlink() or candidate.is_junction():
                raise HTTPException(400, "请选择实际目录。")
        folder = candidate.resolve(strict=True)
        guid = source_identity(folder)[1]
        if (not folder.is_dir() or not folder.is_relative_to(root)
                or (volume["guid"] and (guid or "").casefold() != volume["id"])):
            raise HTTPException(400, "所选目录不在原磁盘上。")
        return root, folder
    except OSError:
        raise HTTPException(404, "该目录不可访问，请检查磁盘连接。") from None


class BrowseFolder(BaseModel):
    volume_id: str = Field(min_length=1, max_length=150)
    relative_path: str = Field(default="", max_length=4096)


@app.post("/api/folders/browse")
def browse_folder(body: BrowseFolder):
    root, folder = volume_folder(body.volume_id, body.relative_path)
    try:
        with os.scandir(folder) as entries:
            names = sorted((entry.name for entry in entries
                            if entry.is_dir(follow_symlinks=False)
                            and not Path(entry.path).is_junction()
                            and not entry.name.startswith(("$", "System Volume Information"))),
                           key=str.casefold)
    except OSError:
        raise HTTPException(403, "无法列出该目录，请选择其他文件夹。") from None
    rel = folder.relative_to(root)
    return {"path": str(folder), "relative_path": "" if rel == Path(".") else str(rel),
            "parent": None if folder == root else ("" if rel.parent == Path(".") else str(rel.parent)),
            "directories": [{"name": name, "relative_path": str(rel / name)} for name in names]}


def start_scan(folder, interval, *, identity=None, library_id=1):
    if not folder.is_dir():
        raise HTTPException(400, "所选文件夹不可用。")
    expected = identity or source_identity(folder)[0]
    with closing(index.connect(DB, readonly=True)) as db:
        require_library(db, library_id)
    threading.Thread(target=run_work, args=("scan", str(folder), "--interval", str(interval),
                                           "--expect-source", expected),
                     kwargs={"library_id": library_id}, daemon=True).start()
    return {"started": True, "folder": str(folder)}


@app.post("/api/folders")
def add_folder(body: FolderScan):
    reserve("work", kind="scan", event=None)
    try:
        if body.relative_path is not None:
            if not body.volume_id:
                raise HTTPException(400, "请先选择磁盘。")
            root, folder = volume_folder(body.volume_id, body.relative_path)
            if folder == root:
                raise HTTPException(400, "请选择磁盘内的具体文件夹。")
            return start_scan(folder, body.interval, identity=source_identity(folder)[0],
                              library_id=body.library_id)
        volume = selected_volume(body.volume_id) if body.volume_id else None
        root = Path(volume["root"]) if volume else None
        folder = choose_path("Folder", root)
        if folder is None:
            update("work", running=False)
            return {"cancelled": True}
        if folder == Path(folder.anchor) or folder == root:
            raise HTTPException(400, "请选择磁盘里的具体文件夹，不能选择盘符根目录。")
        identity, guid = source_identity(folder)
        if volume and (not folder.is_relative_to(root) or (
                volume["guid"] and (guid or "").casefold() != volume["id"])):
            raise HTTPException(400, "请选择该磁盘中的文件夹，并确认原磁盘仍连接。")
        return start_scan(folder, body.interval, identity=identity, library_id=body.library_id)
    except Exception:
        update("work", running=False)
        raise


@app.post("/api/volumes/scan")
def scan_volume(body: VolumeScan):
    reserve("work", kind="scan", event=None)
    try:
        volume = selected_volume(body.volume_id)
        identity = volume["id"] + "|." if volume["guid"] else volume["id"]
        return start_scan(Path(volume["root"]), body.interval, identity=identity, library_id=body.library_id)
    except Exception:
        update("work", running=False)
        raise


@app.post("/api/sources/{source_id}/scan")
def rescan_source(source_id: int, body: ScanOptions):
    reserve("work", kind="scan", event=None)
    try:
        if not DB.is_file():
            raise HTTPException(404, "未找到原目录记录。")
        with closing(index.connect(DB, readonly=True)) as db:
            row = db.execute("SELECT directory,identity FROM sources WHERE id=?", (source_id,)).fetchone()
        folder = source_root(row["identity"], row["directory"]) if row else None
        if folder is None:
            raise HTTPException(404, "原存储卷或目录尚未连接。")
        return start_scan(folder, body.interval, identity=row["identity"], library_id=body.library_id)
    except Exception:
        update("work", running=False)
        raise


class Analysis(BaseModel):
    consent: Literal[True]
    action: Literal["analyze", "resume"] = "analyze"
    source_id: int | None = None
    subtitles_after: bool = False
    speech_after: bool = False
    library_id: int = 1


@app.post("/api/analysis")
def analyze(body: Analysis):
    if not key_config.secret:
        raise HTTPException(503, key_config.message)
    if not DB.is_file():
        raise HTTPException(400, "请先添加视频文件夹。")
    ids = source_video_ids(body.source_id) if body.source_id is not None else []
    if body.subtitles_after and not ids:
        raise HTTPException(400, "请选择要分析的目录。")
    if body.speech_after:
        if not body.subtitles_after:
            raise HTTPException(400, "请先选择全部分析。")
        if problem := speech.readiness():
            raise HTTPException(503, problem)
    reserve("work", kind="analysis", event=None, written=0, started_at=time.monotonic())
    args = ["resume", "--consent", "--all-images", "--retry-failed", "--library-id", str(body.library_id)]
    if body.source_id is not None:
        args.extend(["--source-id", str(body.source_id)])
    def after():
        try:
            start_subtitles(SubtitleSelection(video_ids=ids, speech_after=body.speech_after))
        except HTTPException as exc:
            update("subtitles", error=exc.detail)
    threading.Thread(target=run_work, args=args,
                     kwargs={"after":after} if body.subtitles_after else {}, daemon=True).start()
    return {"started": True}


@app.post("/api/pause")
def pause():
    work = background_state()["work"]
    if not work["running"] or work["kind"] != "analysis":
        raise HTTPException(409, "当前没有运行中的分析。")
    result = subprocess.run(cli("pause"), capture_output=True, text=True, encoding="utf8",
                            timeout=6, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise HTTPException(409, hide_secret(result.stderr.strip()) or "无法暂停。")
    return {"requested": True}


class Query(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    library_id: int = 1


class SubtitleSelection(BaseModel):
    video_ids: list[int] = Field(default_factory=list)
    source_id: int | None = None
    speech_after: bool = False


def source_video_ids(source_id):
    with closing(index.connect(DB, readonly=True)) as db:
        ids = [row[0] for row in db.execute("SELECT id FROM videos WHERE source_id=? AND present=1 AND scan_error IS NULL", (source_id,))]
    if not ids:
        raise HTTPException(400, "该目录没有可分析的视频。")
    return ids


@app.get("/api/subtitles/status")
def subtitle_status():
    videos = []
    if DB.is_file():
        with closing(index.connect(DB, readonly=True)) as db:
            progress = subtitles.rows(db)
            for video in index.video_entries(db):
                job = progress.get(video["id"])
                if job and (job["fingerprint"] != video["sha256"] or job["version"] != subtitles.VERSION):
                    job = None
                if video["present"] and video["duration"]:
                    videos.append({
                        "id": video["id"], "name": video["name"],
                        "connected": video["connected"], "status": job["status"] if job else "pending",
                        "completed": job["next_frame"] if job else 0,
                        "total": job["total"] if job else math.ceil(video["duration"] / subtitles.STEP),
                        "skipped": job["skipped"] if job else 0, "error": job["error"] if job else None,
                    })
    return {"videos": videos, **background_state()["subtitles"]}


@app.post("/api/subtitles/start")
def start_subtitles(body: SubtitleSelection):
    ids = sorted(set(source_video_ids(body.source_id) if body.source_id is not None and DB.is_file()
                     else body.video_ids))
    if not ids or not DB.is_file():
        raise HTTPException(400, "请选择要识别字幕的视频。")
    if len(ids) > 10000 or any(video_id <= 0 for video_id in ids):
        raise HTTPException(400, "视频选择无效。")
    reserve("subtitles")
    subtitle_pause.clear()

    def run():
        error = None
        try:
            subtitles.process(DB, ids, subtitle_pause)
            if body.speech_after and not subtitle_pause.is_set():
                start_speech(SubtitleSelection(video_ids=ids))
        except HTTPException as exc:
            error = exc.detail
        except (OSError, RuntimeError, sqlite3.Error) as exc:
            error = hide_secret(str(exc))
        finally:
            update("subtitles", running=False, error=error)

    threading.Thread(target=run, daemon=True).start()
    return {"started": True}


@app.post("/api/subtitles/pause")
def pause_subtitles():
    if not background_state()["subtitles"]["running"]:
        raise HTTPException(409, "没有运行中的字幕识别。")
    subtitle_pause.set()
    return {"requested": True}


@app.post("/api/subtitles/search")
def search_subtitles(body: Query):
    if not subtitles.normalize(body.text):
        raise HTTPException(400, "请输入要查找的字幕文字。")
    if not DB.is_file():
        return {"results": []}
    with closing(index.connect(DB, readonly=True)) as db:
        require_library(db, body.library_id)
        return {"results": subtitles.search(db, body.text, body.library_id)}


@app.get("/api/speech/status")
def speech_status():
    videos = []
    if DB.is_file():
        with closing(index.connect(DB, readonly=True)) as db:
            progress = speech.tasks(db)
            for video in index.video_entries(db):
                job = progress.get(video["id"])
                if job and (job["fingerprint"], job["version"]) != (video["sha256"], speech.VERSION):
                    job = None
                if video["present"] and video["duration"]:
                    videos.append({"id": video["id"], "name": video["name"], "connected": video["connected"],
                                   "status": job["status"] if job else "pending",
                                   "completed": job["next_chunk"] if job else 0,
                                   "total": job["total"] if job else math.ceil(video["duration"] / speech.CHUNK),
                                   "error": job["error"] if job else None})
    return {"videos": videos, **background_state()["speech"]}


@app.post("/api/speech/start")
def start_speech(body: SubtitleSelection):
    if not DB.is_file():
        raise HTTPException(400, "请先选择视频目录。")
    ids = sorted(set(source_video_ids(body.source_id) if body.source_id is not None else body.video_ids))
    if not ids or len(ids) > 10000 or any(i <= 0 for i in ids):
        raise HTTPException(400, "请选择要分析的视频。")
    if problem := speech.readiness():
        raise HTTPException(503, problem)
    reserve("speech")
    speech_pause.clear()

    def run():
        error = None
        try:
            speech.process(DB, ids, speech_pause)
        except Exception as exc:
            error = hide_secret(str(exc))
        finally:
            update("speech", running=False, error=error)

    threading.Thread(target=run, daemon=True).start()
    return {"started": True}


@app.post("/api/speech/pause")
def pause_speech():
    if not background_state()["speech"]["running"]:
        raise HTTPException(409, "没有运行中的台词识别。")
    speech_pause.set()
    return {"requested": True}


@app.post("/api/lyrics/search")
def search_lyrics(body: Query):
    with closing(index.connect(DB, readonly=True)) as db:
        require_library(db, body.library_id)
        try:
            results = lyrics.search(db, body.text, body.library_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        except ImportError:
            raise HTTPException(503, "本地歌词搜索依赖未安装。") from None
    return {"results":results,
            "message": None if results else "没有找到足够接近的歌词发音。请确认当前素材库已完成台词分析。"}


@app.post("/api/speech/search")
def search_speech(body: Query):
    if not subtitles.normalize(body.text):
        raise HTTPException(400, "请输入要查找的台词。")
    if not DB.is_file():
        return {"results": []}
    with closing(index.connect(DB, readonly=True)) as db:
        require_library(db, body.library_id)
        try:
            return {"results": speech.search(db, body.text, body.library_id)}
        except ImportError:
            raise HTTPException(503, "本地台词语义依赖不可用。") from None


@app.post("/api/search")
def search(body: Query):
    text = body.text.strip()
    if not text:
        raise HTTPException(400, "请输入中文画面描述。")
    if not DB.is_file():
        return {"results": [], "message": "请先添加视频目录并完成分析。"}
    if not key_config.secret:
        raise HTTPException(503, key_config.message)
    try:
        with closing(index.connect(DB, readonly=True)) as db:
            require_library(db, body.library_id)
        process = subprocess.run(cli("search", "--library-id", str(body.library_id), "--", text), capture_output=True,
                                 encoding="utf8", timeout=34, env=key_config.environment(),
                                 creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise HTTPException(504, "搜索超时，请重试。") from None
    if process.returncode:
        raise HTTPException(503, hide_secret(process.stderr.strip()) or "搜索失败。")
    response = None
    for line in process.stdout.splitlines():
        try:
            result = json.loads(line)
        except ValueError:
            continue
        if isinstance(result, dict):
            if result.get("event") == "query_embedding_ready":
                key_verified.set()
            if "results" in result:
                response = result
    if response is not None:
        return response
    raise HTTPException(502, "搜索进程未返回结果。")


def original(video_id):
    if not DB.is_file():
        raise HTTPException(404, "未找到视频。")
    with closing(index.connect(DB, readonly=True)) as db:
        row = db.execute("""
            SELECT v.relative_path, v.present, v.duration, s.identity, s.directory
            FROM videos v JOIN sources s ON s.id=v.source_id WHERE v.id=?
        """, (video_id,)).fetchone()
    if not row or not row["present"]:
        raise HTTPException(404, "原视频不可用，请重新连接设备并扫描。")
    root = source_root(row["identity"], row["directory"])
    path = original_file(root, row["relative_path"])
    if path is None or path.suffix.lower() not in SUFFIXES:
        raise HTTPException(404, "原视频不可用，请重新连接设备并扫描。")
    return path, row["duration"]


def valid_time(at, duration):
    if not math.isfinite(at) or at < 0 or (duration is not None and at >= duration):
        raise HTTPException(400, "时间点超出视频范围。")


@lru_cache(maxsize=36)
def cached_thumbnail(path, modified_ns, size, at):
    return extract_frame(path, at)[0]


@app.get("/api/videos/{video_id}/thumbnail")
def thumbnail(video_id: int, at: float = 0):
    path, duration = original(video_id)
    valid_time(at, duration)
    try:
        stat = path.stat()
        return Response(cached_thumbnail(path, stat.st_mtime_ns, stat.st_size, at),
                        media_type="image/jpeg", headers={"Cache-Control": "private, max-age=60"})
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        raise HTTPException(422, "无法解码此时间点的缩略图。") from None


@app.get("/api/videos/{video_id}/original")
def file_video(video_id: int, request: Request):
    if "," in request.headers.get("range", ""):
        raise HTTPException(416, "原视频只支持单段字节范围。")
    path, _ = original(video_id)
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(path, media_type=mime, headers={"Cache-Control": "no-store"})


def ffmpeg_input(path, at):
    tool = str(PORTABLE_FFMPEG) if PORTABLE_FFMPEG.is_file() else shutil.which("ffmpeg")
    if not tool:
        raise RuntimeError("找不到 FFmpeg。")
    return [tool, "-hide_banner", "-nostdin", "-loglevel", "error", "-threads", "2",
            "-protocol_whitelist", "file,pipe", "-format_whitelist", VIDEO_DEMUXERS,
            "-ss", f"{at:.6f}", "-i", str(path), "-map", "0:V:0", "-map", "0:a:0?"]


@app.get("/api/videos/{video_id}/preview")
def preview(video_id: int, at: float = 0):
    path, duration = original(video_id)
    valid_time(at, duration)
    try:
        command = ffmpeg_input(path, at) + [
            "-vf", "scale=960:540:force_original_aspect_ratio=decrease,pad=ceil(iw/2)*2:ceil(ih/2)*2",
            "-filter_threads", "1", "-c:v", "libx264", "-threads", "2", "-preset", "ultrafast",
            "-pix_fmt", "yuv420p", "-g", "24", "-c:a", "aac", "-b:a", "128k",
            "-movflags", "frag_keyframe+empty_moov+default_base_moof", "-f", "mp4", "pipe:1",
        ]
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from None

    async def stream():
        import asyncio

        process = await asyncio.create_subprocess_exec(
            *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        try:
            while chunk := await process.stdout.read(64 * 1024):
                yield chunk
        finally:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            await process.wait()

    return StreamingResponse(stream(), media_type="video/mp4",
                             headers={"Cache-Control": "no-store"})


class Clip(BaseModel):
    start: float = Field(ge=0)
    end: float = Field(gt=0)


def export_clip(path, start, end, target):
    if target.suffix.lower() != ".mp4" or target.exists() or target == path:
        raise RuntimeError("请选择一个尚不存在的 MP4 文件名。")
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".videofinder-", suffix=".mp4",
                                     delete=False) as pending:
        temp = Path(pending.name)
    try:
        command = ffmpeg_input(path, start) + [
            "-t", f"{end-start:.6f}", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-threads", "2", "-preset", "veryfast", "-c:a", "aac", "-movflags", "+faststart",
            "-y", str(temp),
        ]
        result = subprocess.run(command, capture_output=True, timeout=1800,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode or temp.stat().st_size == 0:
            raise RuntimeError("FFmpeg 导出失败，请检查源视频和保存目录。")
        # Windows rename refuses to overwrite if a target appeared during export.
        temp.rename(target)
    finally:
        temp.unlink(missing_ok=True)


@app.post("/api/videos/{video_id}/export")
def export(video_id: int, body: Clip):
    path, duration = original(video_id)
    valid_time(body.start, duration)
    if not math.isfinite(body.end) or body.end <= body.start or (
            duration is not None and body.end > duration + 0.001):
        raise HTTPException(400, "结束时间必须大于开始时间且在视频时长内。")
    reserve("export", saved=None)
    try:
        destination = choose_path("Save")
        if destination is None:
            update("export", running=False)
            return {"cancelled": True}
        if destination.suffix.lower() != ".mp4" or destination.exists() or destination == path:
            raise HTTPException(400, "请选择一个尚不存在的 MP4 文件名。")

        def run_export():
            try:
                export_clip(path, body.start, body.end, destination)
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
                update("export", running=False, error=hide_secret(str(error)))
            else:
                update("export", running=False, saved=str(destination))

        threading.Thread(target=run_export, daemon=True).start()
    except Exception:
        update("export", running=False)
        raise
    return {"started": True}
