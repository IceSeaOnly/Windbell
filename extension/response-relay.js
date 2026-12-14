// No request body, response value or query string crosses the isolated-world boundary.
(() => {
  let sent = 0,
    since = 0;
  // Decoded size comes from the browser and also covers compressed and chunked text.
  new PerformanceObserver((list) => {
    for (const e of list.getEntries()) {
      if (
        !["fetch", "xmlhttprequest"].includes(e.initiatorType) ||
        e.decodedBodySize <= 4096
      )
        continue;
      try {
        const url = new URL(e.name);
        if (url.protocol !== "http:" && url.protocol !== "https:") continue;
        void chrome.runtime
          .sendMessage({ op: "decodedLarge", url: url.origin + url.pathname })
          .catch(() => {});
      } catch {}
    }
  }).observe({ type: "resource", buffered: true });
  document.addEventListener("windbell-response-v1", (event) => {
    if (typeof event.detail !== "string" || event.detail.length > 2300) return;
    const now = Date.now();
    if (now - since >= 1000) {
      since = now;
      sent = 0;
    }
    if (++sent > 32) return;
    try {
      const m = JSON.parse(event.detail);
      if (
        typeof m.url !== "string" ||
        m.url.length > 410 ||
        /[?#@]/.test(m.url)
      )
        return;
      // Keep arbitrary page-supplied values out of extension messages as well.
      const sanitize = (v, depth = 0) => {
        if (depth >= 4 || !v || typeof v !== "object") return "*";
        if (Array.isArray(v))
          return v.length ? [sanitize(v[0], depth + 1)] : [];
        return Object.fromEntries(
          Object.keys(v)
            .slice(0, 12)
            .filter(
              (k) =>
                /^[A-Za-z_][A-Za-z0-9_-]{0,31}$/.test(k) &&
                !/\d{4}|[a-f\d]{10}/i.test(k),
            )
            .map((k) => [k, sanitize(v[k], depth + 1)]),
        );
      };
      if (!["GET", "POST", "PUT", "PATCH"].includes(m.method)) return;
      void chrome.runtime
        .sendMessage({
          op: "responseShape",
          url: m.url,
          method: m.method,
          large: m.large === true,
          shape: sanitize(m.shape),
        })
        .catch(() => {});
    } catch {
      /* Ignore malformed page events. */
    }
  });
})();
