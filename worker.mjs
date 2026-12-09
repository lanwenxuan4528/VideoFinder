const upstream = "https://dashscope.aliyuncs.com/api/v1/services/embeddings/multimodal-embedding/multimodal-embedding";
const maxBody = 4 * 1024 * 1024;
const reply = (detail, status) => Response.json({ detail }, { status });

export class PublicQuota {
  constructor(state) {
    this.sql = state.storage.sql;
    this.sql.exec("CREATE TABLE IF NOT EXISTS quota (id INTEGER PRIMARY KEY, day TEXT NOT NULL, used INTEGER NOT NULL)");
  }

  async fetch(request) {
    const { limit } = await request.json();
    const day = new Date(Date.now() + 8 * 60 * 60 * 1000).toISOString().slice(0, 10);
    const accepted = this.sql.exec(
      `INSERT INTO quota (id, day, used) VALUES (1, ?, 1)
       ON CONFLICT(id) DO UPDATE SET day = excluded.day,
         used = CASE WHEN quota.day = excluded.day THEN quota.used + 1 ELSE 1 END
       WHERE quota.day <> excluded.day OR quota.used < ?
       RETURNING used`, day, limit,
    ).toArray();
    return new Response(null, { status: accepted.length ? 204 : 429 });
  }
}

export default {
  async fetch(request, env) {
    const path = new URL(request.url).pathname;
    if (path === "/health" && request.method === "GET") {
      return Response.json({ service: "videofinder-embedding", revision: "public-quota-v1" });
    }
    if (path !== "/embed" || request.method !== "POST") {
      return reply("接口不存在。", 404);
    }
    const auth = request.headers.get("Authorization");
    const limit = Number(env.PUBLIC_DAILY_LIMIT);
    if (!env.DASHSCOPE_API_KEY) return reply("试用服务尚未配置。", 503);
    if (auth === null) {
      if (!Number.isSafeInteger(limit) || limit <= 0 || !env.PUBLIC_QUOTA) {
        return reply("公开试用暂未开放。", 503);
      }
    } else {
      if ((env.VIDEOFINDER_INVITE || "").length < 32) {
        return reply("试用服务尚未配置。", 503);
      }
      const encoder = new TextEncoder();
      const expected = encoder.encode("Bearer " + env.VIDEOFINDER_INVITE);
      const supplied = encoder.encode(auth);
      if (expected.length !== supplied.length || !crypto.subtle.timingSafeEqual(expected, supplied)) {
        return reply("试用凭据无效。", 401);
      }
    }

    let content;
    try {
      if (!request.body) return reply("缺少请求内容。", 400);
      const reader = request.body.getReader();
      const bytes = new Uint8Array(maxBody);
      let size = 0;
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        if (size + value.length > maxBody) {
          await reader.cancel();
          return reply("采样帧过大。", 413);
        }
        bytes.set(value, size);
        size += value.length;
      }
      const body = JSON.parse(new TextDecoder().decode(bytes.subarray(0, size)));
      const entries = Object.entries(body.content);
      if (entries.length !== 1) throw new Error();
      const [[kind, value]] = entries;
      if (typeof value !== "string") throw new Error();
      if (kind === "text" && value.trim() && value.length <= 2000) {
        content = { text: value };
      } else if (kind === "image" && value.startsWith("data:image/jpeg;base64,/9j/")) {
        atob(value.slice("data:image/jpeg;base64,".length));
        content = { image: value };
      } else {
        throw new Error();
      }
    } catch {
      return reply("只接受一段查询文字或一张JPEG采样帧。", 400);
    }
    if (auth === null) {
      try {
        const quota = env.PUBLIC_QUOTA.get(env.PUBLIC_QUOTA.idFromName("global"));
        const reserved = await quota.fetch("https://quota.internal/reserve", {
          method: "POST", body: JSON.stringify({ limit }),
        });
        if (reserved.status === 429) return reply("今日公开试用额度已用完，请明天再试。", 429);
        if (reserved.status !== 204) return reply("公开试用暂不可用。", 503);
      } catch {
        return reply("公开试用暂不可用。", 503);
      }
    }
    try {
      const response = await fetch(upstream, {
        method: "POST",
        redirect: "manual",
        signal: AbortSignal.timeout(12000),
        headers: { "Authorization": "Bearer " + env.DASHSCOPE_API_KEY, "Content-Type": "application/json" },
        body: JSON.stringify({
          model: "qwen3-vl-embedding",
          input: { contents: [content] },
          parameters: { dimension: 512, enable_fusion: false },
        }),
      });
      if (!response.ok) {
        const safeCodes = new Set([
          "InvalidApiKey", "AccessDenied", "AccessDenied.Unpurchased",
          "AllocationQuota.FreeTierOnly", "Throttling", "InvalidParameter",
          "ModelNotFound", "Arrearage",
        ]);
        const error = await response.json().catch(() => null);
        const code = safeCodes.has(error?.code) ? " " + error.code : "";
        return reply("百炼拒绝请求 HTTP " + response.status + code, 502);
      }
      const data = await response.json().catch(() => null);
      const embedding = data?.output?.embeddings?.[0]?.embedding;
      if (!Array.isArray(embedding) || embedding.length !== 512 ||
          !embedding.every(Number.isFinite) || !embedding.some((value) => value !== 0)) {
        return reply("百炼返回的向量无效。", 502);
      }
      return Response.json({ output: { embeddings: [{ embedding }] } });
    } catch (error) {
      return reply(error?.name === "TimeoutError" ? "百炼请求超时。" : "连接百炼或解析响应失败。", 502);
    }
  },
};
