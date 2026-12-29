(() => {
  "use strict";

  const DEFAULT_BASE_URL = "http://127.0.0.1:12345";
  const STORAGE_KEY = "cc_teacher_base_url";

  function sanitizeBaseUrl(raw) {
    const s = String(raw || "").trim().replace(/\/+$/, "");
    if (!s) return DEFAULT_BASE_URL;
    try {
      const u = new URL(s);
      if (u.protocol !== "http:" && u.protocol !== "https:") return DEFAULT_BASE_URL;
      return `${u.protocol}//${u.host}`;
    } catch {
      return DEFAULT_BASE_URL;
    }
  }

  function getBaseUrl() {
    return new Promise((resolve) => {
      try {
        chrome.storage.local.get([STORAGE_KEY], (res) => {
          resolve(sanitizeBaseUrl(res && res[STORAGE_KEY]));
        });
      } catch {
        resolve(DEFAULT_BASE_URL);
      }
    });
  }

  function setBaseUrl(raw) {
    const clean = sanitizeBaseUrl(raw);
    return new Promise((resolve) => {
      try {
        chrome.storage.local.set({ [STORAGE_KEY]: clean }, () => resolve(clean));
      } catch {
        resolve(clean);
      }
    });
  }

  async function bridgeFetch(path, method, bodyObj, timeoutMs) {
    const baseUrl = await getBaseUrl();
    const url = `${baseUrl}${String(path || "").startsWith("/") ? path : "/" + path}`;
    const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
    const timer = controller ? setTimeout(() => controller.abort(), Math.max(800, Number(timeoutMs) || 2600)) : null;
    try {
      const opts = {
        method: method || "GET",
        cache: "no-store",
        headers: { Accept: "application/json" },
      };
      if (controller) opts.signal = controller.signal;
      if (bodyObj !== undefined && bodyObj !== null && opts.method !== "GET") {
        opts.headers["Content-Type"] = "application/json";
        opts.body = JSON.stringify(bodyObj);
      }
      const resp = await fetch(url, opts);
      const text = await resp.text();
      let data = null;
      try {
        data = text ? JSON.parse(text) : null;
      } catch {
        data = { raw: text };
      }
      return { ok: resp.ok, status: resp.status, data, baseUrl };
    } catch (err) {
      return { ok: false, status: 0, error: String(err && err.message ? err.message : err), baseUrl };
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (!msg || typeof msg !== "object") return false;
    if (msg.type === "CC_GET_CONFIG") {
      getBaseUrl().then((baseUrl) => sendResponse({ ok: true, baseUrl }));
      return true;
    }
    if (msg.type === "CC_SET_CONFIG") {
      setBaseUrl(msg.baseUrl).then((baseUrl) => sendResponse({ ok: true, baseUrl }));
      return true;
    }
    if (msg.type === "CC_BRIDGE_FETCH") {
      bridgeFetch(msg.path, msg.method, msg.body, msg.timeoutMs).then((result) => sendResponse(result));
      return true;
    }
    return false;
  });
})();
