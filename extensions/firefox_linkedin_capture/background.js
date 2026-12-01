/* Background script for Seek and Employ Firefox Capture.
 * Performs all localhost HTTP requests from the extension's privileged context
 * so LinkedIn's Content-Security-Policy and HTTPS mixed-content rules never
 * block requests to http://127.0.0.1:8000.
 */
(() => {
  const api = typeof browser !== "undefined" ? browser : chrome;
  const BASES = ["http://127.0.0.1:8000", "http://localhost:8000"];

  async function postCapture(payload) {
    let lastErr = "Server unreachable";
    for (const base of BASES) {
      try {
        const resp = await fetch(`${base}/api/capture`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload)
        });
        const text = await resp.text();
        let data = {};
        try { data = JSON.parse(text); } catch (_) {}
        if (!resp.ok) {
          return { ok: false, error: data.detail || `HTTP ${resp.status}` };
        }
        return { ok: true, data };
      } catch (err) {
        lastErr = String(err && err.message ? err.message : err);
      }
    }
    return { ok: false, error: `Local server offline (${lastErr})` };
  }

  async function checkHealth() {
    for (const base of BASES) {
      try {
        const resp = await fetch(`${base}/api/capture/health`);
        if (resp.ok) return { ok: true, base };
      } catch (_) {}
    }
    return { ok: false };
  }

  api.runtime.onMessage.addListener((msg) => {
    if (!msg || !msg.type) return undefined;
    if (msg.type === "SAVE_JOB") {
      return postCapture(msg.payload);
    }
    if (msg.type === "HEALTH") {
      return checkHealth();
    }
    return undefined;
  });
})();
