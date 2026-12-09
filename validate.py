"""Small real-media validation harness for the Phase 1 cloud gate."""
import argparse
import base64
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
MODEL = "qwen3-vl-embedding"
DIMENSION = 512
ENDPOINT = "https://dashscope.aliyuncs.com/api/v1/services/embeddings/multimodal-embedding/multimodal-embedding"
SUFFIXES = {".mp4", ".mov", ".mkv", ".avi"}
VIDEO_DEMUXERS = "mov,matroska,avi"


def media_command(tool, *args, include_stderr=False, guard=None):
    portable = ROOT / ".tools" / f"{tool}.exe"
    executable = str(portable) if portable.is_file() else shutil.which(tool)
    if not executable:
        raise RuntimeError(f"找不到 {tool}，请查看 README。")
    command = [executable, *args]
    if guard is None:
        result = subprocess.run(command, capture_output=True, timeout=20,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        stdout, stderr, returncode = result.stdout, result.stderr, result.returncode
    else:
        guard()
        deadline = time.monotonic() + 20
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              creationflags=subprocess.CREATE_NO_WINDOW) as process:
            try:
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(tool, 20)
                    try:
                        stdout, stderr = process.communicate(timeout=min(0.4, remaining))
                        break
                    except subprocess.TimeoutExpired:
                        guard()
                returncode = process.returncode
            except BaseException:
                process.kill()
                process.communicate()
                raise
        guard()
    if returncode:
        raise RuntimeError(f"{tool} 读取失败。请检查文件是否损坏或设备是否已断开。")
    return (stdout, stderr) if include_stderr else stdout


def scan(root, *, onerror=None):
    for folder, directories, names in os.walk(root, followlinks=False, onerror=onerror):
        directories[:] = sorted(
            name for name in directories
            if not (Path(folder) / name).is_junction()
        )
        for name in sorted(names):
            path = Path(folder) / name
            if path.suffix.lower() in SUFFIXES and not path.is_symlink():
                yield path


def probe(video, *, guard=None):
    info = json.loads(media_command(
        "ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
        "-format_whitelist", VIDEO_DEMUXERS,
        "-select_streams", "V:0", "-show_entries",
        "format=duration,format_name:stream=width,height", "-of", "json", str(video), guard=guard,
    ))
    streams = info["streams"]
    if not streams:
        raise RuntimeError("视频没有可用画面轨道。")
    duration = float(info["format"]["duration"])
    if not math.isfinite(duration) or duration <= 0:
        raise RuntimeError("无法获取有效的视频时长。")
    return {
        "duration": duration, "size_bytes": video.stat().st_size,
        "resolution": [streams[0]["width"], streams[0]["height"]],
        "format": info["format"]["format_name"],
    }


def extract(video, second):
    return extract_frame(video, second)[0]


def extract_frame(video, second, *, guard=None, subtitle_crop=False):
    image_filter = ("showinfo,crop=iw:trunc(ih*0.45/2)*2:0:ih-oh,"
                    "scale=1280:480:force_original_aspect_ratio=decrease"
                    if subtitle_crop else
                    "showinfo,scale=768:768:force_original_aspect_ratio=decrease")
    jpeg, log = media_command(
        "ffmpeg", "-hide_banner", "-nostdin", "-v", "info", "-copyts", "-start_at_zero",
        "-threads", "2", "-protocol_whitelist", "file,pipe", "-ss", str(second),
        "-format_whitelist", VIDEO_DEMUXERS,
        "-i", str(video), "-map", "0:V:0", "-frames:v", "1", "-an", "-sn",
        "-vf", image_filter + ",pad=ceil(iw/2)*2:ceil(ih/2)*2",
        "-filter_threads", "1", "-threads", "1", "-c:v", "mjpeg", "-q:v", "4",
        "-f", "image2pipe", "pipe:1", include_stderr=True, guard=guard,
    )
    if not jpeg.startswith(b"\xff\xd8") or not jpeg.endswith(b"\xff\xd9"):
        raise RuntimeError("所选时间点没有可用画面。")
    match = re.search(rb"\[Parsed_showinfo_\d+[^\r\n]*?\bpts_time:\s*([-+\d.eE]+)", log)
    if not match:
        raise RuntimeError("无法确认采样帧的解码时间戳。")
    timestamp = float(match.group(1))
    if not math.isfinite(timestamp):
        raise RuntimeError("采样帧时间戳无效。")
    return jpeg, timestamp


def describe_http_error(error, key):
    known_codes = {
        "AccessDenied": "访问被拒绝，请检查 API Key 的模型授权。",
        "access_denied": "访问被拒绝，请检查 API Key 的模型授权。",
        "AccessDenied.Unpurchased": "请检查北京地域的百炼服务是否已开通。",
        "Model.AccessDenied": "当前凭据没有目标模型的调用权限。",
        "InvalidApiKey": "请检查 API Key 是否有效且属于北京地域。",
        "invalid_api_key": "请检查 API Key 是否有效且属于北京地域。",
        "InvalidParameter": "请求参数无效，请核对官方接口规范。",
        "Throttling.RateQuota": "请求超过服务限流。",
    }
    known_messages = {
        "Access denied.",
        "Access denied by API-Key restrictions.",
        "Access to model denied.",
        "Access to model denied. Please make sure you are eligible for using the model.",
        "Model access denied.",
        "Invalid API-key provided.",
        "Incorrect API key provided",
        "Model not exist.",
    }
    status = f"百炼返回 HTTP {error.code}"
    try:
        with error:
            raw = error.read(8193)
        body = json.loads(raw) if len(raw) <= 8192 else None
    except (OSError, ValueError):
        body = None
    if not isinstance(body, dict):
        return f"{status}：无可安全显示的错误详情。"
    fields = body.get("error", body)
    if not isinstance(fields, dict):
        return f"{status}：无可安全显示的错误详情。"
    code, message = fields.get("code"), fields.get("message")
    details = []
    if isinstance(code, str) and code in known_codes and (not key or key not in code):
        details.append(code)
    if isinstance(message, str) and message in known_messages and (not key or key not in message):
        details.append(message)
    elif details:
        details.append(known_codes[code])
    return f"{status}：{' · '.join(details) or '无可安全显示的错误详情。'}"


class TrialQuotaExhausted(RuntimeError):
    pass


def trial_request(endpoint, key, body):
    payload = json.dumps(body, ensure_ascii=False)
    from api_config import PUBLIC_TRIAL
    config = f'data = {json.dumps(payload, ensure_ascii=False)}\n'
    if key != PUBLIC_TRIAL:
        config = f'header = "Authorization: Bearer {key}"\n' + config
    result = subprocess.run(
        ["curl.exe", "--disable", "--silent", "--show-error", "--max-time", "20",
         "--config", "-", "--header", "Content-Type: application/json; charset=utf-8",
         "--write-out", "\n%{http_code}", endpoint],
        input=config.encode("utf-8"), capture_output=True, timeout=24,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode:
        raise RuntimeError("无法连接画面搜索试用服务。")
    response, status = result.stdout.rsplit(b"\n", 1)
    if status == b"429" and key == PUBLIC_TRIAL:
        raise TrialQuotaExhausted("今日公开试用额度已用完，请明天再试。")
    if status != b"200":
        raise RuntimeError(f"画面搜索试用服务请求失败（HTTP {int(status)}）。")
    return json.loads(response)


def embed(key, content, *, proxy=True):
    body = {
        "model": MODEL, "input": {"contents": [content]},
        "parameters": {"dimension": DIMENSION, "enable_fusion": False},
    }
    endpoint = ENDPOINT
    if proxy:
        from api_config import trial_settings
        settings = trial_settings()
        if settings and key == settings[1]:
            endpoint = settings[0]
            body = {"content": content}
    start = time.perf_counter()
    if endpoint != ENDPOINT:
        data = trial_request(endpoint, key, body)
    else:
        request = Request(
            ENDPOINT, data=json.dumps(body, ensure_ascii=False).encode(),
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=10) as response:
                data = json.load(response)
        except HTTPError as error:
            raise RuntimeError(describe_http_error(error, key)) from None
    elapsed = time.perf_counter() - start
    values = data["output"]["embeddings"][0]["embedding"]
    norm = math.sqrt(math.fsum(x * x for x in values))
    if len(values) != DIMENSION or not math.isfinite(norm) or norm <= 0:
        raise RuntimeError("百炼返回的向量无效或不兼容。")
    usage = data.get("usage", {})
    cost = (usage.get("input_tokens", 0) * 0.7 + usage.get("image_tokens", 0) * 1.8) / 1_000_000
    print(json.dumps({
        "modality": next(iter(content)), "model": MODEL, "dimension": DIMENSION,
        "network_seconds": round(elapsed, 3),
        "usage": usage, "estimated_cny": round(cost, 8) if usage else None,
    }, ensure_ascii=False))
    return [x / norm for x in values]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("connection")
    directory = modes.add_parser("scan")
    directory.add_argument("directory", type=Path)
    for mode in ("local", "cloud"):
        command = modes.add_parser(mode)
        command.add_argument("video", type=Path, nargs=1 if mode == "local" else "+")
        command.add_argument("--interval", type=float, default=3)
        command.add_argument("--frames", type=int, choices=range(1, 7), default=2)
        if mode == "cloud":
            command.add_argument("--query", required=True)
            command.add_argument("--consent", action="store_true")
    args = parser.parse_args()
    if args.mode == "scan":
        root = args.directory.resolve(strict=True)
        if not root.is_dir():
            parser.error("请选择视频文件夹。")
        failures = 0
        for video in scan(root):
            try:
                print(json.dumps({"file": str(video.relative_to(root)), **probe(video)}, ensure_ascii=False))
            except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
                failures += 1
                print(f"{video.name}: {error}", file=sys.stderr)
        if failures:
            sys.exit(1)
        return
    key = os.environ.get("DASHSCOPE_API_KEY", "").strip()
    if args.mode == "connection":
        if not key:
            parser.error("请设置北京地域 DASHSCOPE_API_KEY。")
        embed(key, {"text": "连接测试"})
        return
    if not math.isfinite(args.interval) or args.interval <= 0:
        parser.error("--interval 必须是有限正数。")
    if args.mode == "cloud" and (not args.consent or not key or not args.query.strip()
                                 or len(args.query) > 500 or len(args.video) * args.frames > 12):
        parser.error("需要本地配置密钥、阅读 README 后确认同意、1～500 字符查询，且最多上传 12 帧。")
    indexed = []
    for video in args.video:
        video = video.resolve(strict=True)
        if not video.is_file() or video.suffix.lower() not in SUFFIXES:
            parser.error("仅接受存在的 MP4、MOV、MKV 或 AVI 文件。")
        info = probe(video)
        before = video.stat()
        for n in range(args.frames):
            second = n * args.interval
            if second >= info["duration"]:
                break
            start = time.perf_counter()
            jpeg = extract(video, second)
            print(json.dumps({"file": video.name, **info, "sample_seconds": second,
                              "jpeg_bytes": len(jpeg), "extract_seconds": round(time.perf_counter()-start, 3)},
                             ensure_ascii=False))
            if args.mode == "cloud":
                image = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")
                indexed.append((video, second, embed(key, {"image": image})))
        after = video.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise RuntimeError("验证期间原始文件发生变化。")
    if args.mode == "cloud":
        start = time.perf_counter()
        query = embed(key, {"text": args.query.strip()})
        ranking_start = time.perf_counter()
        best = {}
        frame_matches = []
        for video, second, vector in indexed:
            score = math.fsum(a * b for a, b in zip(query, vector, strict=True))
            hit = {"video": str(video), "sample_seconds": second, "cosine_similarity": score}
            frame_matches.append(hit)
            if video not in best or score > best[video]["cosine_similarity"]:
                best[video] = hit
        ranking = sorted(best.values(), key=lambda hit: hit["cosine_similarity"], reverse=True)
        frame_matches.sort(key=lambda hit: hit["cosine_similarity"], reverse=True)
        finished = time.perf_counter()
        print(json.dumps({
            "results": ranking[:10], "frame_matches": frame_matches,
            "local_ranking_seconds": round(finished - ranking_start, 6),
            "search_seconds": round(finished - start, 3),
        }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, KeyError, IndexError, subprocess.TimeoutExpired) as error:
        sys.exit(f"验证失败：{error}")



