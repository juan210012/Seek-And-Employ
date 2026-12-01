(() => {
  const api = typeof browser !== "undefined" ? browser : chrome;
  const store = api.storage.local;
  const healthEl = document.getElementById("health");
  const autoEl = document.getElementById("auto");
  const countEl = document.getElementById("count");

  store.get({ autoCapture: true, capturedCount: 0 }).then((res) => {
    autoEl.checked = res.autoCapture !== false;
    countEl.textContent = String(res.capturedCount || 0);
  });

  autoEl.addEventListener("change", () => {
    store.set({ autoCapture: autoEl.checked });
  });

  api.runtime.sendMessage({ type: "HEALTH" })
    .then((res) => {
      if (res && res.ok) {
        healthEl.textContent = "Connected";
        healthEl.style.background = "#15803d";
      } else {
        throw new Error("offline");
      }
    })
    .catch(() => {
      healthEl.textContent = "Offline (start serve.ps1)";
      healthEl.style.background = "#b91c1c";
    });
})();
