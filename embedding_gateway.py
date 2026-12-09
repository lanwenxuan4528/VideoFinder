"""Run behind an HTTPS reverse proxy. The upstream credential is server-only."""
import base64
import binascii
import hmac
import json
import os

from fastapi import FastAPI, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from validate import embed

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
MAX_BODY = 4 * 1024 * 1024


@app.get("/health")
def health():
    return {"service": "videofinder-embedding"}


@app.post("/embed")
async def embedding(request: Request):
    token = os.environ.get("VIDEOFINDER_INVITE", "")
    key = os.environ.get("DASHSCOPE_API_KEY", "")
    if len(token) < 32 or not key:
        raise HTTPException(503, "试用服务尚未配置。")
    actual = request.headers.get("authorization", "").encode()
    if not hmac.compare_digest(actual, f"Bearer {token}".encode()):
        raise HTTPException(401, "试用凭据无效。")
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > MAX_BODY:
            raise HTTPException(413, "采样帧过大。")
    try:
        content = json.loads(raw)["content"]
        if not isinstance(content, dict) or len(content) != 1:
            raise ValueError
        kind, value = next(iter(content.items()))
        if not isinstance(value, str):
            raise ValueError
        if kind == "image":
            prefix = "data:image/jpeg;base64,"
            if not value.startswith(prefix):
                raise ValueError
            jpeg = base64.b64decode(value[len(prefix):], validate=True)
            if not jpeg.startswith(b"\xff\xd8\xff"):
                raise ValueError
        elif kind != "text" or not value.strip() or len(value) > 2000:
            raise ValueError
    except (ValueError, TypeError, KeyError, binascii.Error):
        raise HTTPException(400, "只接受一段查询文字或一张JPEG采样帧。") from None
    try:
        vector = await run_in_threadpool(embed, key, content, proxy=False)
    except (OSError, RuntimeError, ValueError, KeyError):
        raise HTTPException(502, "百炼调用失败，请联系试用服务管理员。") from None
    return {"output": {"embeddings": [{"embedding": vector}]}}
