"""Local speech recognition and independent lexical/semantic dialogue index."""
from contextlib import closing
from functools import lru_cache
import heapq
import json
import math
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile

import index
from subtitles import normalize
from validate import ROOT, VIDEO_DEMUXERS

CHUNK = 60
VERSION = "whisper-turbo-q5-zh-bge-small-zh-v1.5-v1"
ASR = ROOT / ".tools" / "lyrics-asr"
ENCODER = ROOT / ".tools" / "speech-embedding"
VECTOR = struct.Struct("<512f")
SCHEMA = """
CREATE TABLE IF NOT EXISTS speech_tasks(
    video_id INTEGER PRIMARY KEY REFERENCES videos(id), fingerprint TEXT NOT NULL,
    version TEXT NOT NULL, status TEXT NOT NULL, next_chunk INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL, error TEXT
);
CREATE TABLE IF NOT EXISTS speech_segments(
    id INTEGER PRIMARY KEY, video_id INTEGER NOT NULL REFERENCES speech_tasks(video_id),
    start REAL NOT NULL, end REAL NOT NULL, text TEXT NOT NULL, normalized TEXT NOT NULL,
    embedding BLOB
);
CREATE INDEX IF NOT EXISTS speech_segments_video ON speech_segments(video_id);
"""


@lru_cache(maxsize=1)
def encoder():
    import onnxruntime as ort
    from tokenizers import Tokenizer

    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    model = ort.InferenceSession(str(ENCODER / "model.onnx"), options,
                                 providers=["CPUExecutionProvider"])
    tokenizer = Tokenizer.from_file(str(ENCODER / "tokenizer.json"))
    tokenizer.enable_truncation(max_length=512)
    return model, tokenizer


def embed(text, *, query=False):
    import numpy as np

    model, tokenizer = encoder()
    if query:
        text = "为这个句子生成表示以用于检索相关文章：" + text
    tokens = tokenizer.encode(text)
    values = {"input_ids": tokens.ids, "attention_mask": tokens.attention_mask,
              "token_type_ids": tokens.type_ids}
    inputs = {item.name: np.array([values[item.name]], dtype=np.int64) for item in model.get_inputs()}
    vector = model.run(None, inputs)[0][0, 0]
    vector = vector / np.linalg.norm(vector)
    return vector


def readiness():
    if not (ASR / "whisper-cli.exe").is_file() or not (ASR / "model.bin").is_file():
        return "未找到本地 Whisper 引擎或模型。"
    if any(not (ENCODER / name).is_file() for name in ("model.onnx", "tokenizer.json")):
        return "未找到本地中文语义模型文件。"
    try:
        encoder()
    except Exception:
        return "本地中文语义模型无法加载，请检查语音依赖和模型文件。"
    return None


def transcribe(path, offset, duration, folder):
    ffmpeg = ROOT / ".tools" / "ffmpeg.exe"
    tool = str(ffmpeg) if ffmpeg.is_file() else shutil.which("ffmpeg")
    if not tool:
        raise RuntimeError("找不到 FFmpeg。")
    wav = folder / "chunk.wav"
    out = folder / "speech"
    result = subprocess.run([tool, "-v", "error", "-nostdin", "-y", "-protocol_whitelist",
                            "file,pipe", "-format_whitelist", VIDEO_DEMUXERS, "-ss", str(offset),
                            "-i", str(path), "-map", "0:a:0", "-t", str(duration), "-vn", "-ac", "1",
                            "-ar", "16000", "-c:a", "pcm_s16le", str(wav)], capture_output=True,
                            timeout=90, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        if b"matches no streams" in result.stderr:
            return []
        raise RuntimeError("FFmpeg 无法读取原视频音轨。")
    if wav.stat().st_size <= 80:
        return []
    out.with_suffix(".json").unlink(missing_ok=True)
    result = subprocess.run([str(ASR / "whisper-cli.exe"), "-m", "model.bin",
                             "-f", str(wav), "-l", "zh", "-t", "4", "-ng", "-mc", "0",
                             "-oj", "-of", str(out), "-np"], stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, timeout=600, cwd=ASR,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        if b"failed to load model" in result.stderr or b"failed to open" in result.stderr:
            raise RuntimeError("本地 Whisper 无法打开模型或音频。")
        raise RuntimeError("本地 Whisper 转写失败。")
    segments = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))["transcription"]
    rows = []
    for s in segments:
        text = s["text"].strip()
        normal = normalize(text)
        start = offset + s["offsets"]["from"] / 1000
        end = min(offset + duration, offset + s["offsets"]["to"] / 1000)
        if len(normal) >= 2 and end > start:
            rows.append((start, end, text, normal))
    # Keep the original short segments and additionally index adjacent context.
    for current, following in zip(rows[:], rows[1:]):
        if following[0] - current[1] <= 2 and following[1] - current[0] <= 22:
            text = current[2] + " " + following[2]
            rows.append((current[0], following[1], text, normalize(text)))
    return rows


def tasks(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='speech_tasks'").fetchone():
        return {}
    return {row["video_id"]: dict(row) for row in db.execute("SELECT * FROM speech_tasks")}


def process(db_path, ids, pause):
    with index.writer_lock(db_path.with_suffix(".speech")), closing(index.connect(db_path)) as db:
        db.executescript(SCHEMA)
        failure = readiness()
        if failure:
            raise RuntimeError(failure)
        for video_id in ids:
            if pause.is_set():
                break
            video = db.execute("""
                SELECT v.*,s.identity,s.directory FROM videos v JOIN sources s ON s.id=v.source_id
                WHERE v.id=? AND v.present=1 AND v.duration>0 AND v.scan_error IS NULL
            """, (video_id,)).fetchone()
            if not video:
                continue
            previous = db.execute("SELECT * FROM speech_tasks WHERE video_id=?", (video_id,)).fetchone()
            current = previous and (previous["fingerprint"], previous["version"]) == (video["fingerprint"], VERSION)
            if current and previous["status"] == "complete":
                continue
            total = math.ceil(video["duration"] / CHUNK)
            first = previous["next_chunk"] if current else 0
            with db:
                if not current:
                    db.execute("DELETE FROM speech_segments WHERE video_id=?", (video_id,))
                    db.execute("DELETE FROM speech_tasks WHERE video_id=?", (video_id,))
                    db.execute("INSERT INTO speech_tasks(video_id,fingerprint,version,status,total) VALUES(?,?,?,?,?)",
                               (video_id, video["fingerprint"], VERSION, "running", total))
                else:
                    db.execute("UPDATE speech_tasks SET status='running',error=NULL WHERE video_id=?", (video_id,))
            try:
                path = index.online_path(video)
                baseline = (video["size"], video["modified_ns"])
                with tempfile.TemporaryDirectory(prefix="vf-speech-") as tmp:
                    for number in range(first, total):
                        if pause.is_set():
                            break
                        if index.online_path(video) != path or index.signature(path) != baseline:
                            raise RuntimeError("原视频已变化或断开，请重新扫描。")
                        offset = number * CHUNK
                        rows = transcribe(path, offset, min(CHUNK, video["duration"]-offset), Path(tmp))
                        vectors = [(video_id, *row, VECTOR.pack(*embed(row[2]))) for row in rows]
                        if index.online_path(video) != path or index.signature(path) != baseline:
                            raise RuntimeError("原视频已变化或断开，请重新扫描。")
                        with db:
                            db.executemany("""
                                INSERT INTO speech_segments(video_id,start,end,text,normalized,embedding)
                                VALUES(?,?,?,?,?,?)
                            """, vectors)
                            db.execute("UPDATE speech_tasks SET next_chunk=? WHERE video_id=?",
                                       (number + 1, video_id))
                with db:
                    db.execute("UPDATE speech_tasks SET status=? WHERE video_id=?",
                               ("paused" if pause.is_set() else "complete", video_id))
            except (OSError, RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
                with db:
                    db.execute("UPDATE speech_tasks SET status='failed',error=? WHERE video_id=?",
                               (str(error), video_id))


def search(db, text, library_id=None):
    q = normalize(text)
    if not q or not tasks(db):
        return []
    import numpy as np
    query = embed(text, query=True) if len(q) >= 4 else None
    scope, params = index.library_filter(library_id)

    def matches():
        for row in db.execute("""
            SELECT f.video_id,f.start,f.end,f.text,f.normalized,f.embedding,
                   v.name,v.relative_path,v.present,s.identity,s.directory
            FROM speech_segments f JOIN speech_tasks t ON t.video_id=f.video_id
            JOIN videos v ON v.id=f.video_id JOIN sources s ON s.id=v.source_id
            WHERE t.fingerprint=v.fingerprint AND t.version=?
        """ + scope, (VERSION, *params)):
            exact = q in row["normalized"]
            semantic = (float(np.dot(query, np.frombuffer(row["embedding"], dtype="<f4")))
                        if query is not None and row["embedding"] else 0)
            if exact or semantic >= 0.55:
                item = dict(row)
                del item["embedding"], item["normalized"]
                item.update(exact=exact, score=round(semantic, 4))
                yield item

    selected = []
    for hit in heapq.nlargest(100, matches(), key=lambda x: (
            x["exact"], -len(normalize(x["text"])) if x["exact"] else x["score"],
            x["score"], -x["start"])):
        if any(x["video_id"] == hit["video_id"] and
               x["end"] > hit["start"] and hit["end"] > x["start"] for x in selected):
            continue
        selected.append(hit)
        if len(selected) == 20:
            break
    for hit, (path, available) in zip(selected, index.match_locations(selected), strict=True):
        hit.update(path=path, available=available)
        for field in ("identity","directory","relative_path","present"):
            del hit[field]
    return selected
