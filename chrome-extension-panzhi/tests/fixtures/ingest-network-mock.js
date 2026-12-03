// Only copied into the temporary extension used by browser-ingest-task.mjs.
globalThis.fetch = async (input, options) => {
  const url = new URL(input);
  if (url.origin !== "http://127.0.0.1:4175" || options.credentials !== "omit" || options.redirect !== "error") {
    throw new Error("Expected only the mocked local API without credentials or redirects.");
  }
  const key = "testIngestHttp";
  const databaseId = "a".repeat(64);
  const token = "fixture-private-token-for-local-api-only";
  const state = { mode: "mismatch", posts: [], stored: {}, ...(await chrome.storage.local.get(key))[key] };
  if (url.pathname === "/health" && options.method === undefined && options.headers === undefined) {
    const inspection = state.mode === "inspection";
    return Response.json({
      status: "healthy", mode: inspection ? "inspection" : "normal",
      database: {
        id: state.mode === "mismatch" ? "b".repeat(64) : databaseId,
        status: "ready", mode: inspection ? "read_only" : "read_write",
      },
    });
  }
  if (url.pathname === "/api/collectors/panzhi/connection" && options.method === undefined && options.body === undefined) {
    const valid = options.headers.Authorization === `Bearer ${token}` &&
      options.headers["X-Panzhi-Database-Id"] === databaseId;
    if (!valid) return new Response(null, { status: 401 });
    state.probes = (state.probes ?? 0) + 1;
    await chrome.storage.local.set({ [key]: state });
    return new Response(null, { status: 204 });
  }
  if (url.pathname !== "/api/collectors/panzhi/observations" || options.method !== "POST" ||
      options.headers.Authorization !== `Bearer ${token}` || options.headers["X-Panzhi-Database-Id"] !== databaseId ||
      options.headers["Content-Type"] !== "application/json") return new Response("invalid request", { status: 401 });

  const item = JSON.parse(options.body);
  const prior = state.stored[item.submission_id];
  state.posts.push(item);
  if (prior && JSON.stringify(prior) !== options.body) return new Response("duplicate ID with changed body", { status: 409 });
  state.stored[item.submission_id] = item;
  await chrome.storage.local.set({ [key]: state });
  if (state.mode === "lost_response") throw new TypeError("Fixture: connection failed after recording the first request.");
  return Response.json({ account_id: 1, observation_id: Object.keys(state.stored).length, duplicate: Boolean(prior) });
};
