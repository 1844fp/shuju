/** Server-side bridge. Only trusted host code supplies the user session and scope. */
export function writingMemory({origin, token, project, session}) {
  const url = new URL(origin)
  if (url.protocol !== "http:" || url.hostname !== "127.0.0.1" ||
      url.username || url.password || url.pathname !== "/" || url.search || url.hash) {
    throw new Error("Memory endpoint must be a local origin")
  }
  if (!token || !project || !session) throw new Error("Missing memory scope")
  const base = url.origin + "/api/v1/analysis/memory/"
  async function call(path, body) {
    const response = await fetch(base + path, {
      method: body ? "POST" : "GET", redirect: "error",
      headers: {authorization: "Bearer " + token, "content-type": "application/json"},
      signal: AbortSignal.timeout(10000),
      body: body && JSON.stringify(body),
    })
    if (!response.ok) throw new Error("Memory HTTP " + response.status)
    return response.json()
  }
  const read = new Set(["auto", "search", "select", "original", "context", "recall", "lessons"])
  const write = new Set(["save", "preference", "forget", "feedback"])
  function submit(allowed, input) {
    if (!allowed.has(input.tool ?? "auto") || !input.request_id ||
        "project" in input || "session" in input) throw new Error("Invalid memory operation")
    // Accept only plain JSON and bind the scope after copying untrusted fields.
    const payload = JSON.parse(JSON.stringify(input))
    if (!allowed.has(payload.tool ?? "auto") || !payload.request_id) throw new Error("Invalid memory operation")
    return call("turn", {...payload, project, session})
  }
  return Object.freeze({
    tools: () => call("tools"),
    query: input => submit(read, input),
    // Keep this capability in host UI handlers. Never register it as an autonomous tool.
    confirm: input => submit(write, input),
  })
}
