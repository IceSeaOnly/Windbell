export const tracked = new Set(
  "event events event_type event_name click scroll pointer mousemove viewport replay snapshot screen impression analytics telemetry metrics beacon track collect log logs batch pageview duration timestamp coordinates client_x client_y session_id dom mutations error stack performance exposure page_view touch tap impression visibility duration_ms trace spans beacon_id pointermove interaction x y offset_x offset_y".split(
    " ",
  ),
);
export const business = new Set(
  "cart order orders checkout payment invoice password token auth login save draft document content message messages quantity product_id amount csrf graphql operation operationname method mutation address email permission upload file balance stock account".split(
    " ",
  ),
);
export const safeKey = (k) =>
  typeof k === "string" &&
  /^[A-Za-z_][A-Za-z0-9_-]{0,31}$/.test(k) &&
  !/\d{4}|[a-f\d]{10}/i.test(k) &&
  !["__proto__", "constructor", "prototype"].includes(k);

export function cleanShape(value, depth = 0, budget = { left: 24 }) {
  if (
    --budget.left <= 0 ||
    depth >= 4 ||
    value === null ||
    typeof value !== "object"
  )
    return "*";
  if (Array.isArray(value))
    return value.length ? [cleanShape(value[0], depth + 1, budget)] : [];
  const result = Object.create(null);
  for (const key of Object.keys(value).slice(0, 12)) {
    if (!budget.left) break;
    if (safeKey(key)) result[key] = cleanShape(value[key], depth + 1, budget);
  }
  return result;
}

export function safePath(raw) {
  const parts = raw.split("/");
  if (
    raw.length > 150 ||
    parts.some(
      (s) =>
        (s.length > 36 &&
          !/^[a-z][a-z0-9_]{0,19}(?:\.[a-z][a-z0-9_]{0,19}){2,}$/i.test(s)) ||
        !/^[a-zA-Z0-9._~-]*$/.test(s) ||
        /\d{5}|[a-f\d]{12,}/i.test(s),
    )
  )
    return null;
  return raw;
}
export function evidence(url, body, method) {
  const keys = new Set(),
    meta = [];
  function add(key) {
    if (keys.size < 48 && safeKey(key)) keys.add(key);
  }
  let charsLeft = 16384,
    nodesLeft = 96;
  function readKeys(record, depth = 0) {
    if (
      !record ||
      typeof record !== "object" ||
      depth > 4 ||
      keys.size >= 48 ||
      nodesLeft <= 0
    )
      return;
    if (Array.isArray(record)) {
      readKeys(record[0], depth + 1);
      return;
    }
    for (const k of Object.keys(record)) {
      if (--nodesLeft < 0 || keys.size >= 48) break;
      if (!safeKey(k)) continue;
      add(k);
      readKeys(record[k], depth + 1);
    }
  }
  function readEnvelope(name, value) {
    add(name);
    if (
      typeof value !== "string" ||
      value.length > charsLeft ||
      keys.size >= 48 ||
      nodesLeft <= 0 ||
      !/^\s{0,16}[{\[]/.test(value)
    )
      return;
    charsLeft -= value.length;
    try {
      readKeys(JSON.parse(value));
    } catch {
      /* Plain form strings are opaque. */
    }
  }
  for (const k of url.searchParams.keys()) add(k);
  if (body?.formData) {
    for (const [k, values] of Object.entries(body.formData).slice(0, 48))
      readEnvelope(k, values[0]);
  } else if (
    body?.raw?.length === 1 &&
    body.raw[0].bytes?.byteLength <= 16384
  ) {
    const raw = new TextDecoder().decode(body.raw[0].bytes);
    try {
      const obj = JSON.parse(raw);
      if (obj && typeof obj === "object") {
        meta.push(Array.isArray(obj) ? "body_array" : "body_object");
        readKeys(obj);
      }
    } catch {
      if (/^[\w%-]+=/.test(raw))
        for (const [k, value] of new URLSearchParams(raw))
          readEnvelope(k, value);
    }
  }
  return { keys: [...keys], meta };
}
export function learnRules(row) {
  // Two anchored plain filters cover exactly this path with and without a query.
  const exact = "|" + row.origin + row.path;
  return [exact + "|", exact + "?"].map((urlFilter, index) => ({
    id: 10000 + 2 * row.id + index,
    priority: 20,
    action: { type: "block" },
    condition: {
      urlFilter,
      isUrlFilterCaseSensitive: true,
      topDomains: [row.site],
      resourceTypes: [row.type],
      requestMethods: [row.method.toLowerCase()],
    },
  }));
}
export function displayPath(raw) {
  return safePath(raw) ?? "/〈动态路径〉";
}
export async function pageKey(raw) {
  const bytes = await crypto.subtle.digest(
    "SHA-256",
    new TextEncoder().encode(raw),
  );
  return Array.from(new Uint8Array(bytes), (v) =>
    v.toString(16).padStart(2, "0"),
  ).join("");
}
