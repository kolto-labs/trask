// trask-search: authenticated semantic search over the consolidated Trask collection.
// Query text is embedded with Workers AI bge-small-en-v1.5 (CLS pooling, same model as the
// local generation) and matched against the Vectorize index. Chunk text is hydrated from
// vector metadata. Every route except /health requires the bearer token.

const MODEL = "@cf/baai/bge-small-en-v1.5";
const QUERY_PREFIX = "Represent this sentence for searching relevant passages: ";
const MAX_K = 50;

const json = (status, body) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" },
  });

function authorized(request, env) {
  const expected = env.SEARCH_TOKEN || "";
  const header = request.headers.get("authorization") || "";
  const given = header.startsWith("Bearer ") ? header.slice(7) : "";
  if (!expected || given.length !== expected.length) return false;
  let diff = 0;
  for (let i = 0; i < expected.length; i++) diff |= expected.charCodeAt(i) ^ given.charCodeAt(i);
  return diff === 0;
}

async function embed(env, texts) {
  const out = await env.AI.run(MODEL, { text: texts, pooling: "cls" });
  if (!out || !Array.isArray(out.data) || out.data.length !== texts.length) {
    throw new Error("embedding_failed");
  }
  return out.data;
}

function clampK(value, fallback) {
  const n = Number.parseInt(value ?? "", 10);
  return Number.isFinite(n) && n > 0 ? Math.min(n, MAX_K) : fallback;
}

async function search(env, { query, k, lane, source }) {
  const [vector] = await embed(env, [QUERY_PREFIX + query]);
  const filter = {};
  if (lane) filter.lane = lane;
  if (source) filter.source = source;
  const res = await env.VECTORIZE.query(vector, {
    topK: k,
    returnMetadata: "all",
    ...(Object.keys(filter).length ? { filter } : {}),
  });
  return (res.matches || []).map((m) => ({
    id: m.id,
    score: m.score,
    lane: m.metadata?.lane,
    source: m.metadata?.source,
    title: m.metadata?.title,
    url: m.metadata?.url || null,
    date: m.metadata?.date || null,
    doc_id: m.metadata?.doc_id,
    text: m.metadata?.text || "",
    text_truncated: Boolean(m.metadata?.truncated),
  }));
}

async function readJson(request) {
  try {
    return await request.json();
  } catch {
    return null;
  }
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (request.method === "GET" && (url.pathname === "/" || url.pathname === "/health")) {
      let vectors = null;
      try {
        const info = await env.VECTORIZE.describe();
        vectors = info.vectorCount ?? info.vectorsCount ?? null;
      } catch {}
      return json(200, { ok: true, service: "trask-search", index: env.INDEX_NAME, vectors, auth: "bearer" });
    }

    if (!authorized(request, env)) return json(401, { error: "unauthorized" });

    if (url.pathname === "/search" && (request.method === "POST" || request.method === "GET")) {
      const body = request.method === "POST" ? (await readJson(request)) || {} : Object.fromEntries(url.searchParams);
      const query = String(body.query || body.q || "").trim();
      if (!query) return json(422, { error: "query_required" });
      const k = clampK(body.k ?? body.limit, 8);
      const results = await search(env, { query, k, lane: body.lane, source: body.source });
      return json(200, { query, k, results });
    }

    // Same request shape as the existing trask-retrieve boundary ({query, limit}).
    if (url.pathname === "/retrieve" && request.method === "POST") {
      const body = (await readJson(request)) || {};
      const query = String(body.query || "").trim();
      if (!query) return json(422, { error: "query_required" });
      const results = await search(env, { query, k: clampK(body.limit, 8) });
      return json(200, {
        query,
        evidence: results.map((r) => ({ title: r.title, url: r.url, source: r.source, lane: r.lane, score: r.score, snippet: r.text })),
      });
    }

    // Loader route: embeds a batch of chunks and upserts them. Used by pipeline/upload.py.
    if (url.pathname === "/admin/upsert" && request.method === "POST") {
      const body = await readJson(request);
      const items = Array.isArray(body?.items) ? body.items : [];
      if (!items.length || items.length > 100) return json(422, { error: "1-100 items required" });
      let vectors;
      try {
        vectors = await embed(env, items.map((it) => it.text));
      } catch (err) {
        return json(502, { error: String(err?.message || err) });
      }
      const records = items.map((it, i) => ({ id: it.id, values: vectors[i], metadata: it.metadata }));
      const res = await env.VECTORIZE.upsert(records);
      return json(200, { ok: true, count: records.length, mutationId: res?.mutationId ?? null });
    }

    if (url.pathname === "/admin/get" && request.method === "POST") {
      const body = (await readJson(request)) || {};
      const ids = Array.isArray(body.ids) ? body.ids.slice(0, 20) : [];
      const got = await env.VECTORIZE.getByIds(ids);
      return json(200, { found: got.map((v) => ({ id: v.id, dims: v.values?.length, metadata: v.metadata })) });
    }

    return json(404, { error: "not_found" });
  },
};
