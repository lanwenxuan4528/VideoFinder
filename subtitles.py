"""Local subtitle OCR. Separate tasks and text index in the existing database."""
import base64
from contextlib import closing, contextmanager
import json
import math
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import threading
import time
import unicodedata

import index
from storage import source_identity
from validate import ROOT, VIDEO_DEMUXERS, extract_frame

STEP = 2.0
VERSION = "windows-zh-hans-bottom45-2s-v1"
SCHEMA = """
CREATE TABLE IF NOT EXISTS subtitle_tasks(
    video_id INTEGER PRIMARY KEY REFERENCES videos(id), fingerprint TEXT NOT NULL,
    version TEXT NOT NULL, status TEXT NOT NULL, next_frame INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL, error TEXT, skipped INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS subtitles(
    id INTEGER PRIMARY KEY, video_id INTEGER NOT NULL REFERENCES subtitle_tasks(video_id),
    video_path TEXT NOT NULL, text TEXT NOT NULL, normalized TEXT NOT NULL,
    start REAL NOT NULL, end REAL NOT NULL, last_frame INTEGER NOT NULL,
    ocr_status TEXT NOT NULL DEFAULT 'recognized'
);
CREATE INDEX IF NOT EXISTS subtitles_video_frame ON subtitles(video_id,last_frame);
"""


def normalize(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


@contextmanager
def recognizer():
    script = Path(__file__).with_name("subtitle_ocr.ps1")
    env = os.environ.copy()
    env.pop("DASHSCOPE_API_KEY", None)
    with subprocess.Popen(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          env=env, creationflags=subprocess.CREATE_NO_WINDOW) as worker:
        lines = queue.Queue()
        def receive():
            for line in worker.stdout:
                lines.put(line)
            lines.put(None)
        threading.Thread(target=receive, daemon=True).start()
        def response():
            try:
                line = lines.get(timeout=15)
            except queue.Empty:
                raise RuntimeError("Windows OCR 响应超时。") from None
            if line is None:
                raise RuntimeError("Windows 简体中文 OCR 不可用。")
            return line
        try:
            if response().strip() != b"ready":
                raise RuntimeError("Windows OCR 初始化失败。")
            def recognize(jpeg):
                worker.stdin.write(base64.b64encode(jpeg) + b"\n")
                worker.stdin.flush()
                return json.loads(response())
            yield recognize
        finally:
            if worker.poll() is None:
                worker.kill()


def rows(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='subtitle_tasks'").fetchone():
        return {}
    return {v["video_id"]: dict(v) for v in db.execute("SELECT * FROM subtitle_tasks")}


def sample_frames(path, first, total, guard, paused):
    if first >= total:
        return
    portable = ROOT / ".tools" / "ffmpeg.exe"
    tool = str(portable) if portable.is_file() else shutil.which("ffmpeg")
    if not tool:
        raise RuntimeError("找不到 FFmpeg。")
    guard()
    command = [
        tool, "-v", "error", "-nostdin", "-threads", "2",
        "-protocol_whitelist", "file,pipe", "-format_whitelist", VIDEO_DEMUXERS,
        "-ss", str(first * STEP), "-i", str(path), "-map", "0:V:0", "-an", "-sn",
        "-vf", f"fps=1/{STEP:g}:start_time=0:round=up:eof_action=pass,"
        "crop=iw:trunc(ih*0.45/2)*2:0:ih-oh,scale=1280:480:force_original_aspect_ratio=decrease,"
        "pad=ceil(iw/2)*2:ceil(ih/2)*2",
        "-filter_threads", "1", "-frames:v", str(total-first), "-threads", "1",
        "-c:v", "mjpeg", "-q:v", "4", "-f", "image2pipe", "pipe:1",
    ]
    stop = threading.Event()
    frames = queue.Queue(maxsize=2)
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=subprocess.CREATE_NO_WINDOW) as process:
        def publish(value):
            while not stop.is_set():
                try:
                    frames.put(value, timeout=0.2)
                    return
                except queue.Full:
                    pass

        def read_frames():
            buffer = bytearray()
            try:
                while chunk := process.stdout.read1(65536):
                    if stop.is_set():
                        return
                    buffer.extend(chunk)
                    while (end := buffer.find(b"\xff\xd9")) >= 0:
                        frame = bytes(buffer[:end + 2])
                        del buffer[:end + 2]
                        if not frame.startswith(b"\xff\xd8"):
                            raise RuntimeError("FFmpeg 返回了不完整的 JPEG。")
                        publish(frame)
                    if len(buffer) > 8 * 1024 * 1024:
                        raise RuntimeError("FFmpeg 输出的帧超过大小限制。")
                publish(None)
            except (OSError, RuntimeError) as exc:
                publish(exc)

        reader = threading.Thread(target=read_frames, daemon=True)
        reader.start()
        try:
            for number in range(first, total):
                deadline = time.monotonic() + 45
                while not paused.is_set():
                    guard()
                    try:
                        frame = frames.get(timeout=0.4)
                    except queue.Empty:
                        if time.monotonic() >= deadline:
                            raise RuntimeError("FFmpeg 连续抽帧超时。") from None
                        continue
                    break
                if paused.is_set():
                    return
                if isinstance(frame, Exception):
                    raise frame
                if frame is None:
                    if process.wait(timeout=3) or number < total - 1:
                        raise RuntimeError("FFmpeg 提前结束字幕抽帧。")
                    yield number, None, number * STEP
                    return
                yield number, frame, number * STEP
        finally:
            stop.set()
            if process.poll() is None:
                process.kill()
            reader.join(timeout=2)


def seek_frames(path, first, total, guard, paused):
    for number in range(first, total):
        if paused.is_set():
            return
        try:
            jpeg, pts = extract_frame(path, number * STEP, guard=guard, subtitle_crop=True)
        except RuntimeError as error:
            if number != total - 1 or "没有可用画面" not in str(error):
                raise
            jpeg = None
            pts = number * STEP
        yield number, jpeg, pts


def process(db_path, ids, paused):
    with index.writer_lock(db_path.with_suffix(".ocr")), closing(index.connect(db_path)) as db:
        db.executescript(SCHEMA)
        with recognizer() as recognize:
            for video_id in ids:
                if paused.is_set():
                    break
                video = db.execute("""
                    SELECT v.*,s.directory,s.identity FROM videos v JOIN sources s ON s.id=v.source_id
                    WHERE v.id=? AND v.present=1 AND v.duration>0 AND v.scan_error IS NULL
                """, (video_id,)).fetchone()
                if not video:
                    continue
                old = db.execute("SELECT * FROM subtitle_tasks WHERE video_id=?", (video_id,)).fetchone()
                current = old and old["fingerprint"] == video["fingerprint"] and old["version"] == VERSION
                if current and old["status"] == "complete":
                    continue
                total = math.ceil(video["duration"] / STEP)
                with db:
                    if not current:
                        db.execute("DELETE FROM subtitles WHERE video_id=?", (video_id,))
                        db.execute("DELETE FROM subtitle_tasks WHERE video_id=?", (video_id,))
                        db.execute("INSERT INTO subtitle_tasks(video_id,fingerprint,version,status,total) VALUES(?,?,?,?,?)",
                                   (video_id, video["fingerprint"], VERSION, "running", total))
                    else:
                        db.execute("UPDATE subtitle_tasks SET status='running',error=NULL WHERE video_id=?", (video_id,))
                try:
                    path = index.online_path(video)
                    identity = source_identity(path.parent)[0]
                    def guard():
                        index.require_source(path.parent, identity)
                        if index.signature(path) != (video["size"], video["modified_ns"]):
                            raise RuntimeError("视频已变化，请先重新扫描视频目录。")
                    previous_jpeg = None
                    previous_result = None
                    first = old["next_frame"] if current else 0
                    pixels = (video["width"] or 0) * (video["height"] or 0)
                    sampler = sample_frames if 0 < pixels <= 1920 * 1080 else seek_frames
                    with closing(sampler(path, first, total, guard, paused)) as samples:
                        for number, jpeg, pts in samples:
                            if jpeg is None:
                                result = {"error": "结束位置无可用帧"}
                            else:
                                result = previous_result if jpeg == previous_jpeg else recognize(jpeg)
                                if "error" not in result:
                                    previous_jpeg, previous_result = jpeg, result
                            text = re.sub(r"\s+", " ", result.get("text", "")).strip()[:500]
                            text = re.sub(r"(?<=[\u3400-\u9fff]) (?=[\u3400-\u9fff])", "", text)
                            normalized = normalize(text)
                            with db:
                                if len(normalized) >= 2 and any(c.isalpha() for c in normalized):
                                    previous = db.execute("""
                                        SELECT id FROM subtitles WHERE video_id=? AND last_frame=? AND normalized=?
                                    """, (video_id, number - 1, normalized)).fetchone()
                                    if previous:
                                        db.execute("UPDATE subtitles SET end=?,last_frame=?,ocr_status='recognized' WHERE id=?",
                                                   (pts, number, previous["id"]))
                                    else:
                                        db.execute("""
                                            INSERT INTO subtitles(video_id,video_path,text,normalized,start,end,last_frame,ocr_status)
                                            VALUES(?,?,?,?,?,?,?,?)
                                        """, (video_id, str(path), text, normalized, pts, pts, number,
                                              "recognized" if len(normalized) >= 4 else "candidate"))
                                db.execute("""
                                    UPDATE subtitle_tasks SET next_frame=?,skipped=skipped+? WHERE video_id=?
                                """, (number + 1, int("error" in result), video_id))
                    with db:
                        task = db.execute("SELECT skipped FROM subtitle_tasks WHERE video_id=?", (video_id,)).fetchone()
                        if not paused.is_set() and task["skipped"] == total:
                            db.execute("""
                                UPDATE subtitle_tasks SET status='failed',next_frame=0,skipped=0,
                                    error='所有采样帧均无法识别。' WHERE video_id=?
                            """, (video_id,))
                        else:
                            db.execute("UPDATE subtitle_tasks SET status=? WHERE video_id=?",
                                       ("paused" if paused.is_set() else "complete", video_id))
                except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
                    with db:
                        db.execute("UPDATE subtitle_tasks SET status='failed',error=? WHERE video_id=?",
                                   (str(error), video_id))


def search(db, text, library_id=None):
    phrase = normalize(text)
    if not phrase or not db.execute("SELECT 1 FROM sqlite_master WHERE name='subtitles'").fetchone():
        return []
    scope, params = index.library_filter(library_id)
    hits = db.execute("""
        SELECT f.video_id,v.name,f.text,f.start,f.end,f.video_path,v.relative_path,
               s.directory,s.identity,v.present
        FROM subtitles f JOIN subtitle_tasks t ON t.video_id=f.video_id
        JOIN videos v ON v.id=f.video_id JOIN sources s ON s.id=v.source_id
        WHERE t.fingerprint=v.fingerprint AND t.version=? AND instr(f.normalized,?)>0
              AND (length(f.normalized)>=4 OR f.end>f.start)
    """ + scope + """
        ORDER BY CASE WHEN f.normalized=? THEN 0 ELSE 1 END,
                 length(f.normalized), f.start, f.id LIMIT 50
    """, (VERSION, phrase, *params, phrase))
    hits = [dict(hit) for hit in hits]
    for hit, (path, available) in zip(hits, index.match_locations(hits), strict=True):
        hit.update(path=path, available=available)
        for field in ("video_path", "relative_path", "directory", "identity", "present"):
            hit.pop(field)
    return hits
