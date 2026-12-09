"""Persistent Windows video indexing and semantic search."""
import argparse
import base64
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import hashlib
import heapq
import json
import math
import msvcrt
import os
from pathlib import Path
import queue
import sqlite3
import struct
import subprocess
import sys
import threading
import time
from uuid import uuid4

from validate import TrialQuotaExhausted
from validate import DIMENSION, MODEL, SUFFIXES, embed, extract_frame, probe, scan
from storage import available_volumes, mounted_roots, original_file, source_identity, source_root

DEFAULT_DB = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "VideoFinder" / "index.sqlite3"
MODEL_REVISION = "dashscope-beijing:qwen3-vl-embedding:alias:v1"
VECTOR = struct.Struct(f"<{DIMENSION}f")
MEDIA_ERRORS = (OSError, RuntimeError, ValueError, LookupError, subprocess.TimeoutExpired)

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY, identity TEXT NOT NULL UNIQUE, volume TEXT,
    directory TEXT NOT NULL, scanned_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS videos (
    id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id),
    relative_path TEXT NOT NULL COLLATE NOCASE, name TEXT NOT NULL,
    size INTEGER NOT NULL, modified_ns INTEGER NOT NULL, duration REAL,
    format TEXT, width INTEGER, height INTEGER, fingerprint TEXT NOT NULL, present INTEGER NOT NULL,
    scan_id TEXT NOT NULL, scan_error TEXT, active_task INTEGER REFERENCES tasks(id),
    UNIQUE(source_id, relative_path)
);
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY, video_id INTEGER NOT NULL REFERENCES videos(id),
    fingerprint TEXT NOT NULL, model TEXT NOT NULL, revision TEXT NOT NULL,
    dimension INTEGER NOT NULL, interval REAL NOT NULL, total INTEGER NOT NULL,
    completed INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending', error TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, finished_at TEXT
);
CREATE TABLE IF NOT EXISTS frames (
    task_id INTEGER NOT NULL REFERENCES tasks(id), number INTEGER NOT NULL,
    timestamp REAL NOT NULL, embedding BLOB NOT NULL,
    PRIMARY KEY(task_id, number)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS tasks_video ON tasks(video_id, id DESC);
CREATE TABLE IF NOT EXISTS settings (
    id INTEGER PRIMARY KEY CHECK(id=1), paused INTEGER NOT NULL DEFAULT 0
);
INSERT OR IGNORE INTO settings(id) VALUES(1);
"""


def report(**fields):
    print(json.dumps(fields, ensure_ascii=False), flush=True)


def peak_working_set():
    class Counters(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in (
                "peak", "current", "peak_paged_pool", "paged_pool",
                "peak_nonpaged_pool", "nonpaged_pool", "pagefile", "peak_pagefile",
            )
        ]

    counters = Counters()
    counters.size = ctypes.sizeof(counters)
    api = ctypes.windll.psapi.GetProcessMemoryInfo
    api.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    if api(wintypes.HANDLE(-1), ctypes.byref(counters), counters.size):
        return counters.peak
    return None


def connect(path, *, readonly=False):
    if readonly:
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path, timeout=2)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


@contextmanager
def writer_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(path.suffix + ".lock").open("a+b") as lock:
        if lock.tell() == 0:
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise RuntimeError("另一个扫描或分析进程正在使用此索引。") from None
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def initialize(db):
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    columns = {column["name"] for column in db.execute("PRAGMA table_info(videos)")}
    with db:
        for name in ("width", "height"):
            if name not in columns:
                db.execute(f"ALTER TABLE videos ADD COLUMN {name} INTEGER")


def library_filter(library_id):
    if library_id is None:
        return "", ()
    return (" AND EXISTS (SELECT 1 FROM library_sources ls "
            "WHERE ls.source_id=v.source_id AND ls.library_id=?)", (library_id,))


class SourceOffline(OSError):
    pass


def require_source(directory, identity):
    if not directory.is_dir() or source_identity(directory)[0] != identity:
        raise SourceOffline("原存储卷已断开或盘符已对应其他设备。")


def signature(path):
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns


def fingerprint(path, *, guard=None):
    before = signature(path)
    with path.open("rb") as file:
        if guard is None:
            digest = hashlib.file_digest(file, "sha256").hexdigest()
        else:
            hasher = hashlib.sha256()
            check_at = 0
            while True:
                if time.monotonic() >= check_at:
                    guard()
                    check_at = time.monotonic() + 0.4
                chunk = file.read(1024 * 1024)
                if not chunk:
                    break
                hasher.update(chunk)
            guard()
            digest = hasher.hexdigest()
    if before != signature(path):
        raise RuntimeError("计算 SHA-256 时视频已变化。")
    return before, digest


def synchronize(db, directory, interval, *, files=None, expected_identity=None):
    directory = directory.resolve(strict=True)
    if not directory.is_dir():
        raise RuntimeError("请选择已连接的视频文件夹。")
    identity, volume = source_identity(directory)
    if expected_identity is not None and identity != expected_identity:
        raise SourceOffline("所选卷已断开或盘符已对应其他设备，扫描未启动。")

    def guard():
        require_source(directory, identity)

    with db:
        source_id = db.execute("""
            INSERT INTO sources(identity, volume, directory) VALUES(?, ?, ?)
            ON CONFLICT(identity) DO UPDATE SET directory=excluded.directory,
                scanned_at=CURRENT_TIMESTAMP RETURNING id
        """, (identity, volume, str(directory))).fetchone()[0]
    scan_id = uuid4().hex
    counts = dict(new=0, modified=0, unchanged=0, queued=0, errors=0)

    def walk_error(error):
        guard()
        if not error.filename or Path(error.filename) == directory:
            raise error
        counts["errors"] += 1
        report(event="scan_error", file=str(error.filename), error="无法访问此子目录。")

    paths = scan(directory, onerror=walk_error) if files is None else files
    for path in paths:
        relative = str(path.relative_to(directory))
        old = db.execute("SELECT * FROM videos WHERE source_id=? AND relative_path=?",
                         (source_id, relative)).fetchone()
        try:
            guard()
            if not original_file(directory, relative):
                raise OSError("视频不在所选目录或原盘中。")
            (size, modified), digest = fingerprint(path, guard=guard)
            if (old and old["fingerprint"] == digest and old["duration"] is not None
                    and old["width"] is not None and old["height"] is not None):
                duration, media_format = old["duration"], old["format"]
                width, height = old["width"], old["height"]
            else:
                info = probe(path, guard=guard)
                duration, media_format = info["duration"], info["format"]
                width, height = info["resolution"]
                if signature(path) != (size, modified):
                    raise RuntimeError("读取元数据时视频已变化。")
        except MEDIA_ERRORS as error:
            if not directory.is_dir() or source_identity(directory)[0] != identity:
                raise RuntimeError("扫描中断，原索引已保留。") from None
            counts["errors"] += 1
            with db:
                if old:
                    db.execute("UPDATE videos SET scan_id=?, scan_error=? WHERE id=?",
                               (scan_id, str(error), old["id"]))
            report(event="scan_error", file=relative, error=str(error))
            continue
        state = "new" if old is None else "modified" if old["fingerprint"] != digest else "unchanged"
        counts[state] += 1
        with db:
            video_id = db.execute("""
                INSERT INTO videos(source_id, relative_path, name, size, modified_ns,
                    duration, format, width, height, fingerprint, present, scan_id)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(source_id, relative_path) DO UPDATE SET name=excluded.name,
                    size=excluded.size, modified_ns=excluded.modified_ns, duration=excluded.duration,
                    format=excluded.format, width=excluded.width, height=excluded.height,
                    fingerprint=excluded.fingerprint, present=1,
                    scan_id=excluded.scan_id, scan_error=NULL RETURNING id
            """, (source_id, relative, path.name, size, modified, duration, media_format,
                  width, height, digest, scan_id)).fetchone()[0]
            latest = db.execute("SELECT * FROM tasks WHERE video_id=? ORDER BY id DESC LIMIT 1",
                                (video_id,)).fetchone()
            if (latest is None or
                    (latest["fingerprint"], latest["revision"]) != (digest, MODEL_REVISION)):
                if latest and latest["status"] != "complete":
                    db.execute("UPDATE tasks SET status='superseded' WHERE id=?", (latest["id"],))
                    db.execute("DELETE FROM frames WHERE task_id=?", (latest["id"],))
                db.execute("""
                    INSERT INTO tasks(video_id,fingerprint,model,revision,dimension,interval,total)
                    VALUES(?,?,?,?,?,?,?)
                """, (video_id, digest, MODEL, MODEL_REVISION, DIMENSION,
                      interval, math.ceil(duration / interval)))
                counts["queued"] += 1
    if not directory.is_dir() or source_identity(directory)[0] != identity:
        raise RuntimeError("扫描中断，原索引已保留。")
    if files is None and not counts["errors"]:
        with db:
            db.execute("UPDATE videos SET present=0 WHERE source_id=? AND scan_id<>?",
                       (source_id, scan_id))
    report(event="scan", source_id=source_id, directory=str(directory), **counts)
    return counts["errors"]


def selected_files(paths):
    groups = {}
    seen = set()
    for path in paths:
        if path.is_symlink() or not path.is_file() or path.suffix.lower() not in SUFFIXES:
            raise RuntimeError(f"请选择有效的 MP4、MOV、MKV 或 AVI 原文件：{path}")
        path = path.resolve(strict=True)
        normalized = os.path.normcase(str(path))
        if normalized not in seen:
            seen.add(normalized)
            groups.setdefault(path.parent, []).append(path)
    return groups


def paused(db):
    return bool(db.execute("SELECT paused FROM settings WHERE id=1").fetchone()[0])


def online_path(task):
    root = source_root(task["identity"], task["directory"])
    path = original_file(root, task["relative_path"])
    if path is None:
        raise SourceOffline("原视频或原存储卷不可用；重新连接后可继续。")
    return path


def save_status(db, task_id, status, error=None):
    with db:
        db.execute("UPDATE tasks SET status=?,error=? WHERE id=?", (status, error, task_id))


def analyze(db, key, limit, retry, source_id=None, library_id=None):
    db.execute("UPDATE tasks SET status='paused' WHERE status='running'")
    db.commit()
    last_id = 0
    used = 0
    failures = 0
    scope, params = library_filter(library_id)
    quota_paused = False
    while (limit is None or used < limit) and not paused(db):
        task = db.execute("""
            SELECT t.*, v.relative_path, v.size, v.modified_ns, s.directory, s.identity
            FROM tasks t JOIN videos v ON v.id=t.video_id JOIN sources s ON s.id=v.source_id
            WHERE t.id>? AND (? IS NULL OR v.source_id=?) AND t.id=(SELECT MAX(id) FROM tasks WHERE video_id=v.id)
              AND v.present=1 AND v.scan_error IS NULL
              AND (t.status IN ('pending','paused','offline') OR (? AND t.status='failed'))
        """ + scope + " ORDER BY t.id LIMIT 1", (last_id, source_id, source_id, retry, *params)).fetchone()
        if task is None:
            break
        last_id = task_id = task["id"]
        start = time.perf_counter()
        try:
            path = online_path(task)
            bound_identity = source_identity(path.parent)[0]

            def guard():
                require_source(path.parent, bound_identity)

            initial, digest = fingerprint(path, guard=guard)
            if digest != task["fingerprint"]:
                raise RuntimeError("视频内容已变化，请先重新扫描。")
            with db:
                db.execute("UPDATE tasks SET status='running', attempts=attempts+1, error=NULL WHERE id=?",
                           (task_id,))
            for number in range(task["completed"], task["total"]):
                if paused(db) or (limit is not None and used >= limit):
                    save_status(db, task_id, "paused")
                    break
                guard()
                if signature(path) != initial:
                    raise RuntimeError("分析期间视频已变化，请先重新扫描。")
                frame, timestamp = extract_frame(path, number * task["interval"], guard=guard)
                if signature(path) != initial:
                    raise RuntimeError("抽帧期间视频已变化，请先重新扫描。")
                if paused(db):
                    save_status(db, task_id, "paused")
                    break
                used += 1
                values = embed(key, {"image": "data:image/jpeg;base64," +
                                     base64.b64encode(frame).decode("ascii")})
                with db:
                    db.execute("INSERT INTO frames VALUES(?,?,?,?)",
                               (task_id, number, timestamp, VECTOR.pack(*values)))
                    db.execute("UPDATE tasks SET completed=? WHERE id=?", (number + 1, task_id))
                del frame
                report(event="progress", task=task_id, video_id=task["video_id"],
                       completed=number + 1, total=task["total"])
            else:
                if fingerprint(path, guard=guard)[1] != task["fingerprint"]:
                    raise RuntimeError("索引发布前发现原视频变化，请重新扫描。")
                with db:
                    db.execute("""
                        UPDATE tasks SET status='complete',finished_at=CURRENT_TIMESTAMP WHERE id=?
                    """, (task_id,))
                    db.execute("UPDATE videos SET active_task=? WHERE id=?", (task_id, task["video_id"]))
                    db.execute("""
                        DELETE FROM frames WHERE task_id IN
                        (SELECT id FROM tasks WHERE video_id=? AND id<>?)
                    """, (task["video_id"], task_id))
                report(event="indexed", task=task_id, video_id=task["video_id"],
                       file=path.name, frames=task["total"],
                       sha256=digest, elapsed_seconds=round(time.perf_counter() - start, 3))
        except KeyboardInterrupt:
            save_status(db, task_id, "paused")
            raise
        except TrialQuotaExhausted as error:
            save_status(db, task_id, "paused", str(error))
            report(event="paused", task=task_id, video_id=task["video_id"], error=str(error))
            quota_paused = True
            break
        except MEDIA_ERRORS as error:
            if isinstance(error, SourceOffline):
                status = "offline"
            else:
                try:
                    online_path(task)
                except OSError:
                    status = "offline"
                else:
                    status = "failed"
            message = str(error).replace(key, "[已隐藏]")
            save_status(db, task_id, status, message)
            report(event=status, task=task_id, video_id=task["video_id"], error=message)
            failures += 1
    report(event="analysis_stopped", image_requests=used, errors=failures, paused=quota_paused or paused(db),
           python_peak_working_set_bytes=peak_working_set())
    return int(bool(failures))


def source_entries(db):
    mounts = mounted_roots()
    for row in db.execute("""
        SELECT s.id,s.identity,s.volume,s.directory,
               (SELECT COUNT(*) FROM videos v WHERE v.source_id=s.id AND v.present=1) AS videos
        FROM sources s ORDER BY s.id
    """):
        entry = dict(row)
        root = source_root(row["identity"], row["directory"], mounts)
        entry["connected"] = root is not None
        entry["current_directory"] = str(root) if root is not None else None
        yield entry


def video_entries(db, *, sources=None):
    if sources is None:
        sources = {source["id"]: source for source in source_entries(db)}
    columns = {column["name"] for column in db.execute("PRAGMA table_info(videos)")}
    resolution = "v.width,v.height" if {"width", "height"} <= columns else "NULL AS width,NULL AS height"
    for row in db.execute(f"""
        SELECT v.id, v.name, v.source_id, v.relative_path, v.size AS size_bytes,
               {resolution},
               v.duration, v.format, v.modified_ns, v.fingerprint AS sha256,
               v.present, v.active_task, v.scan_error, t.status, t.completed, t.total,
               t.attempts, t.error
        FROM videos v JOIN sources s ON s.id=v.source_id
        LEFT JOIN tasks t ON t.id=(SELECT MAX(id) FROM tasks WHERE video_id=v.id)
        ORDER BY v.id
    """):
        entry = dict(row)
        if entry["source_id"] not in sources:
            continue
        source = sources[entry["source_id"]]
        entry["connected"] = source["connected"]
        entry["path"] = str(Path(source["current_directory"] or source["directory"]) / entry["relative_path"])
        yield entry


def list_videos(db):
    for entry in video_entries(db):
        report(**entry)


def matches(db, query, threshold, deadline, stats=None, library_id=None):
    scope, params = library_filter(library_id)
    resources = db.execute("""
        SELECT t.id AS task_id, v.name, v.id, v.relative_path, v.present,
               t.fingerprint<>v.fingerprint AS stale, s.directory, s.identity
        FROM videos v JOIN tasks t ON t.id=v.active_task
        JOIN sources s ON s.id=v.source_id
        WHERE t.status='complete' AND t.model=? AND t.revision=? AND t.dimension=?
    """ + scope, (MODEL, MODEL_REVISION, DIMENSION, *params))
    for row in resources:
        best = None
        for frame in db.execute("""
            SELECT timestamp, embedding FROM frames WHERE task_id=? ORDER BY number
        """, (row["task_id"],)):
            if time.perf_counter() >= deadline:
                raise TimeoutError("本地检索达到 30 秒上限。")
            if len(frame["embedding"]) != VECTOR.size:
                raise RuntimeError(f"视频 ID {row['id']} 的向量长度无效。")
            score = max(-1.0, min(1.0, math.fsum(a * b for a, b in
                        zip(query, VECTOR.unpack(frame["embedding"]), strict=True))))
            if stats is not None:
                stats["scored_frames"] += 1
            if score >= threshold and (best is None or score > best["cosine_similarity"]):
                best = dict(video_id=row["id"], name=row["name"], timestamp=frame["timestamp"],
                            cosine_similarity=score, stale=bool(row["stale"]), present=row["present"],
                            directory=row["directory"], identity=row["identity"],
                            relative_path=row["relative_path"])
        if best is not None:
            yield best


def match_locations(hits):
    mounts = mounted_roots()
    for hit in hits:
        root = source_root(hit["identity"], hit["directory"], mounts)
        expected = (root or Path(hit["directory"])) / hit["relative_path"]
        path = original_file(root, hit["relative_path"]) if hit["present"] else None
        yield str(path or expected), path is not None


def search(db, key, text, threshold, *, check_only=False, library_id=None):
    start = time.perf_counter()
    deadline = start + 29
    scope, params = library_filter(library_id)
    summary = db.execute("""
        SELECT COUNT(DISTINCT v.id) AS videos, COUNT(f.number) AS frames,
            COALESCE(SUM(CASE WHEN length(f.embedding)<>? THEN 1 ELSE 0 END),0) AS invalid_frames
        FROM videos v JOIN tasks t ON t.id=v.active_task
        JOIN frames f ON f.task_id=t.id
        WHERE t.status='complete' AND t.model=? AND t.revision=? AND t.dimension=?
    """ + scope, (VECTOR.size, MODEL, MODEL_REVISION, DIMENSION, *params)).fetchone()
    report(event="search_index", model=MODEL, dimension=DIMENSION, **dict(summary))
    if summary["invalid_frames"]:
        raise RuntimeError("已发布索引中有长度异常的图片向量，请检查数据库。")
    if check_only:
        return
    if not summary["frames"]:
        report(results=[], message="没有兼容的已发布画面索引。")
        return
    if not key:
        raise RuntimeError("当前 PowerShell 进程未设置 DASHSCOPE_API_KEY，尚未发送查询。")
    response = queue.Queue(maxsize=1)

    def query_cloud():
        try:
            response.put(embed(key, {"text": text}))
        except Exception as error:
            response.put(error)

    report(event="query_embedding_started", model=MODEL)
    threading.Thread(target=query_cloud, daemon=True).start()
    try:
        vector = response.get(timeout=min(15, max(0, deadline - time.perf_counter())))
    except queue.Empty:
        raise TimeoutError("中文查询向量请求超时。") from None
    if isinstance(vector, Exception):
        if isinstance(vector, (RuntimeError, OSError)):
            raise RuntimeError(f"查询向量请求失败：{vector}") from None
        raise RuntimeError("查询向量请求失败：百炼响应格式异常。") from None
    report(event="query_embedding_ready", dimension=len(vector))
    ranking_started = time.perf_counter()
    stats = {"scored_frames": 0}
    db.set_progress_handler(lambda: int(time.perf_counter() >= deadline), 1000)
    try:
        results = heapq.nlargest(10, matches(db, vector, threshold, deadline, stats, library_id),
                                 key=lambda hit: (hit["cosine_similarity"], -hit["video_id"]))
    finally:
        db.set_progress_handler(None, 0)
    ranking_seconds = time.perf_counter() - ranking_started
    report(event="search_ranked", **stats, matched_videos=len(results), min_score=threshold)
    locations = queue.Queue(maxsize=1)
    def check_locations():
        try:
            locations.put(list(match_locations(results)))
        except OSError:
            locations.put([(str(Path(hit["directory"]) / hit["relative_path"]), None)
                           for hit in results])

    if results:
        threading.Thread(target=check_locations, daemon=True).start()
        try:
            resolved = locations.get(timeout=min(0.75, max(0, deadline - time.perf_counter())))
        except queue.Empty:
            resolved = [(str(Path(hit["directory"]) / hit["relative_path"]), None) for hit in results]
        for hit, (path, available) in zip(results, resolved, strict=True):
            hit["path"] = path
            hit["available"] = available
            for field in ("directory", "identity", "relative_path", "present"):
                del hit[field]
    report(results=results, local_ranking_seconds=round(ranking_seconds, 6),
           search_seconds=round(time.perf_counter() - start, 3),
           python_peak_working_set_bytes=peak_working_set(),
           message=None if results else "没有达到当前相似度阈值的画面。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    commands = parser.add_subparsers(dest="mode", required=True)
    commands.add_parser("volumes", help="列出 Windows 本地存储卷，不读取视频")
    scan_command = commands.add_parser("scan")
    scan_command.add_argument("directory", type=Path)
    scan_command.add_argument("--interval", type=float, default=3)
    scan_command.add_argument("--expect-source", help=argparse.SUPPRESS)
    files_command = commands.add_parser("scan-files", help="仅导入显式指定的视频文件")
    files_command.add_argument("files", type=Path, nargs="+")
    files_command.add_argument("--interval", type=float, default=15)
    commands.add_parser("list")
    for mode in ("analyze", "resume"):
        worker = commands.add_parser(mode)
        worker.add_argument("--consent", action="store_true")
        budget = worker.add_mutually_exclusive_group()
        budget.add_argument("--max-images", type=int, default=12)
        budget.add_argument("--all-images", action="store_true")
        worker.add_argument("--source-id", type=int)
        worker.add_argument("--library-id", type=int)
        worker.add_argument("--retry-failed", action="store_true")
    commands.add_parser("pause")
    query = commands.add_parser("search")
    query.add_argument("text", nargs="?")
    query.add_argument("--min-score", type=float, default=0.25)
    query.add_argument("--library-id", type=int)
    query.add_argument("--check-index", action="store_true", help="只检查已发布向量，不调用百炼")
    args = parser.parse_args()
    if args.mode == "volumes":
        for volume in available_volumes():
            report(**volume)
        return 0
    key = os.environ.get("DASHSCOPE_API_KEY", "").strip()
    if args.mode in {"analyze", "resume"}:
        if not args.consent or not key or args.max_images < 1:
            parser.error("分析需要 --consent、DASHSCOPE_API_KEY 和正数 --max-images。")
    if args.mode == "search":
        if args.check_index and args.text is not None:
            parser.error("--check-index 无需查询文本。")
        if not args.check_index and (not args.text or not 1 <= len(args.text.strip()) <= 500):
            parser.error("搜索需要 1～500 字符的查询，请确认 PowerShell 的查询变量已赋值。")
        if not -1 <= args.min_score <= 1:
            parser.error("搜索相似度阈值须介于 -1 和 1。")
    if args.mode in {"scan", "scan-files"} and (
            not math.isfinite(args.interval) or args.interval < 0.1):
        parser.error("抽帧间隔必须至少为 0.1 秒。")
    path = args.db.resolve()
    groups = selected_files(args.files) if args.mode == "scan-files" else None
    if args.mode in {"scan", "scan-files", "analyze", "resume"}:
        with writer_lock(path):
            db = connect(path)
            try:
                initialize(db)
                if args.mode == "scan":
                    synchronize(db, args.directory, args.interval,
                                expected_identity=args.expect_source)
                    return 0
                if groups is not None:
                    failures = sum(synchronize(db, directory, args.interval, files=files)
                                   for directory, files in groups.items())
                    return int(bool(failures))
                if args.mode == "resume":
                    with db:
                        db.execute("UPDATE settings SET paused=0 WHERE id=1")
                return analyze(db, key, None if args.all_images else args.max_images,
                               args.retry_failed, args.source_id, args.library_id)
            finally:
                db.close()
    if not path.is_file():
        raise RuntimeError("没有找到索引数据库，请先扫描视频目录。")
    if args.mode == "search":
        report(event="search_started", database=str(path), check_only=args.check_index)
    db = connect(path, readonly=args.mode in {"list", "search"})
    try:
        if args.mode == "pause":
            with db:
                db.execute("UPDATE settings SET paused=1 WHERE id=1")
            report(event="pause_requested")
        elif args.mode == "list":
            list_videos(db)
        else:
            search(db, key, (args.text or "").strip(), args.min_score, check_only=args.check_index,
                   library_id=args.library_id)
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (*MEDIA_ERRORS, sqlite3.Error) as error:
        message = str(error)
        secret = os.environ.get("DASHSCOPE_API_KEY", "").strip()
        sys.exit(f"操作失败：{message.replace(secret, '[已隐藏]') if secret else message}")
