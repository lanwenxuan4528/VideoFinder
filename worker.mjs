const upstream = "https://dashscope.aliyuncs.com/api/v1/services/embeddings/multimodal-embedding/multimodal-embedding";
const maxBody = 4 * 1024 * 1024;
const reply = (detail, status) => Response.json({ detail }, { status });

export default {
  async fetch(request, env) {
    const path = new URL(request.url).pathname;
    if (path === "/health" && request.method === "GET") {
      return Response.json({ service: "videofinder-embedding", revision: "manual-redirect" });
    }
    if (path !== "/embed" || request.method !== "POST") {
      return reply("接口不存在。", 404);
    }
    if (!env.DASHSCOPE_API_KEY || (env.VIDEOFINDER_INVITE || "").length < 32) {
      return reply("试用服务尚未配置。", 503);
    }
    const encoder = new TextEncoder();
    const expected = encoder.encode("Bearer " + env.VIDEOFINDER_INVITE);
    const supplied = encoder.encode(request.headers.get("Authorization") || "");
    if (expected.length !== supplied.length || !crypto.subtle.timingSafeEqual(expected, supplied)) {
      return reply("试用凭据无效。", 401);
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
