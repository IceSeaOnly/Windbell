// Inspect short JSON responses locally. The page receives the original response and promise.
(() => {
  const limit = 4096;
  let readers = 0;
  function shape(value, depth = 0, budget = { left: 24 }) {
    if (
      --budget.left <= 0 ||
      depth >= 4 ||
      value === null ||
      typeof value !== "object"
    )
      return "*";
    if (Array.isArray(value))
      return value.length ? [shape(value[0], depth + 1, budget)] : [];
    const result = Object.create(null);
    for (const key of Object.keys(value).slice(0, 12)) {
      if (budget.left <= 0) break;
      if (
        /^[A-Za-z_][A-Za-z0-9_-]{0,31}$/.test(key) &&
        !/\d{4}|[a-f\d]{10}/i.test(key) &&
        !["__proto__", "prototype", "constructor"].includes(key)
      )
        result[key] = shape(value[key], depth + 1, budget);
    }
    return result;
  }
  function emit(url, method, large, data) {
    const target = new URL(url);
    document.dispatchEvent(
      new CustomEvent("windbell-response-v1", {
        detail: JSON.stringify({
          url: target.origin + target.pathname,
          method,
          large,
          shape: large ? null : shape(data),
        }),
      }),
    );
  }
  const jsonType = (mime) =>
    /^(?:application|text)\/(?:[\w.+-]+\+)?json(?:\s*;|$)/i.test(mime || "");
  async function examine(response, method) {
    if (
      !response.ok ||
      !response.url ||
      !response.body ||
      readers >= 3 ||
      !jsonType(response.headers.get("content-type")) ||
      Number(response.headers.get("content-length")) > limit
    )
      return;
    const reader = response.clone().body.getReader();
    readers++;
    const timeout = setTimeout(() => {
      void reader.cancel().catch(() => {});
    }, 1200);
    try {
      let size = 0;
      const parts = [];
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        size += value.length;
        if (size > limit) {
          emit(response.url, method, true);
          return;
        }
        parts.push(value);
      }
      const bytes = new Uint8Array(size);
      let offset = 0;
      for (const part of parts) {
        bytes.set(part, offset);
        offset += part.length;
      }
      emit(
        response.url,
        method,
        false,
        JSON.parse(new TextDecoder().decode(bytes)),
      );
    } finally {
      clearTimeout(timeout);
      readers--;
      void reader.cancel().catch(() => {});
    }
  }
  const fetchOriginal = window.fetch;
  window.fetch = function (input, init) {
    const promise = Reflect.apply(fetchOriginal, this, arguments);
    const method = String(
      init?.method || (input instanceof Request && input.method) || "GET",
    ).toUpperCase();
    promise.then((response) => examine(response, method)).catch(() => {});
    return promise;
  };
  const methods = new WeakMap();
  const open = XMLHttpRequest.prototype.open,
    send = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (method) {
    const result = Reflect.apply(open, this, arguments);
    methods.set(this, String(method).toUpperCase());
    return result;
  };
  XMLHttpRequest.prototype.send = function () {
    const method = methods.get(this);
    this.addEventListener(
      "loadend",
      function (event) {
        try {
          if (
            this.status < 200 ||
            this.status >= 300 ||
            !this.responseURL ||
            !jsonType(this.getResponseHeader("Content-Type"))
          )
            return;
          if (
            event.loaded > limit ||
            Number(this.getResponseHeader("Content-Length")) > limit
          ) {
            emit(this.responseURL, method, true);
            return;
          }
          if (this.responseType === "json" && event.loaded > 0)
            emit(this.responseURL, method, false, this.response);
          else if (
            ["", "text"].includes(this.responseType) &&
            this.responseText.length <= limit
          )
            emit(
              this.responseURL,
              method,
              false,
              JSON.parse(this.responseText),
            );
        } catch {
          /* Non-readable responses have network metadata only. */
        }
      },
      { once: true },
    );
    return Reflect.apply(send, this, arguments);
  };
})();
