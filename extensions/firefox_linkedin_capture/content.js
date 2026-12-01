/* Passive LinkedIn job reader for Seek and Employ (v1.1).
 * - Never clicks buttons or makes network requests to LinkedIn.
 * - Routes saves through background.js so LinkedIn CSP / HTTPS mixed-content
 *   never blocks requests to http://127.0.0.1:8000.
 * - Handles LinkedIn SPA navigation (e.g. Feed -> Jobs) automatically.
 */
(() => {
  const api = typeof browser !== "undefined" ? browser : chrome;
  const store = api.storage.local;
  const lastSavedDescLen = new Map();
  let autoCapture = true;
  let debounceTimer = null;
  let lastHref = "";

  store.get({ autoCapture: true, capturedCount: 0 }).then((res) => {
    autoCapture = res.autoCapture !== false;
    updateAutoToggleUI();
  });

  function isJobsPage() {
    return window.location.pathname.startsWith("/jobs");
  }

  function cleanText(el) {
    return el && el.innerText ? el.innerText.replace(/\s+\n/g, "\n").trim() : "";
  }

  function firstText(root, selectors) {
    for (const sel of selectors) {
      const el = root.querySelector(sel);
      const t = cleanText(el);
      if (t) return t;
    }
    return "";
  }

  function findDetailRoot() {
    const candidates = [
      ".jobs-search__job-details--wrapper",
      ".jobs-search__job-details",
      ".scaffold-layout__detail",
      ".job-view-layout",
      "[class*='job-details']",
      "main"
    ];
    for (const sel of candidates) {
      const el = document.querySelector(sel);
      if (el && cleanText(el).length > 100) return el;
    }
    return document.body;
  }

  function extractJobId(root) {
    const url = window.location.href;
    const m = url.match(/(?:currentJobId=|\/jobs\/view\/)(\d+)/);
    if (m) return m[1];
    const link = root.querySelector('a[href*="/jobs/view/"]');
    if (link) {
      const m2 = link.getAttribute("href").match(/\/jobs\/view\/(\d+)/);
      if (m2) return m2[1];
    }
    return null;
  }

  function extractDescription(root) {
    const direct = firstText(root, [
      "#job-details",
      ".jobs-description__content",
      ".jobs-description-content__text",
      ".jobs-description-content__text--stretch",
      ".jobs-box__html-content",
      "[class*='jobs-description'] article",
      "[class*='jobs-description']",
      "[data-testid='expandable-text-box']",
      "article"
    ]);
    if (direct && direct.length >= 60) return direct;

    // Fallback: locate the "About the job" heading and read its container.
    const headings = root.querySelectorAll("h2, h3, h4, strong, span");
    for (const h of headings) {
      const txt = cleanText(h).toLowerCase();
      if (txt === "about the job" || txt === "job description") {
        let box = h.parentElement;
        for (let depth = 0; depth < 4 && box; depth++) {
          const content = cleanText(box);
          if (content.length >= 120) return content;
          box = box.parentElement;
        }
      }
    }
    return "";
  }

  function extractLocation(root) {
    const metaLine = firstText(root, [
      ".job-details-jobs-unified-top-card__primary-description-container",
      ".job-details-jobs-unified-top-card__tertiary-description-container",
      ".jobs-unified-top-card__primary-description",
      "[class*='primary-description']",
      "[class*='tertiary-description']"
    ]);
    if (metaLine) {
      const firstPart = metaLine.split(/[·•\n]/)[0].trim();
      if (firstPart) return firstPart;
    }
    // Fallback: look for a short top-card line containing ON / Canada / Remote / Hybrid.
    const topLines = cleanText(root).split("\n").slice(0, 15);
    for (const line of topLines) {
      const l = line.trim();
      if (l.length >= 3 && l.length <= 80 && /(toronto|ontario|\bon\b|canada|remote|hybrid|mississauga|markham|oakville)/i.test(l)) {
        return l.split(/[·•]/)[0].trim();
      }
    }
    return "";
  }

  function extractVisibleJob() {
    if (!isJobsPage()) return null;
    const root = findDetailRoot();
    const jobId = extractJobId(root);

    const title = firstText(root, [
      ".job-details-jobs-unified-top-card__job-title h1",
      ".job-details-jobs-unified-top-card__job-title a",
      ".job-details-jobs-unified-top-card__job-title",
      ".jobs-unified-top-card__job-title",
      "h1[class*='title']",
      "h1",
      "a[href*='/jobs/view/'] h2",
      "a[href*='/jobs/view/']"
    ]);

    const company = firstText(root, [
      ".job-details-jobs-unified-top-card__company-name a",
      ".job-details-jobs-unified-top-card__company-name",
      ".jobs-unified-top-card__company-name a",
      ".jobs-unified-top-card__company-name",
      "a[href*='/company/']"
    ]);

    const location = extractLocation(root);
    const description = extractDescription(root);

    if (!title || !description || description.length < 60) {
      console.debug("[Seek&Employ] Skipping capture:", {
        jobId,
        hasTitle: Boolean(title),
        descLen: description.length
      });
      return null;
    }

    const canonicalUrl = jobId
      ? `https://www.linkedin.com/jobs/view/${jobId}/`
      : window.location.href;

    return {
      source: "LinkedIn (Manual)",
      industry: "LinkedIn",
      external_id: jobId,
      title: title.split("\n")[0].trim(),
      company: (company.split("\n")[0].trim()) || "LinkedIn Employer",
      location: location || null,
      url: canonicalUrl,
      description_text: description
    };
  }

  async function saveCurrentJob(force = false) {
    if (!isJobsPage()) return;
    const job = extractVisibleJob();
    if (!job) {
      if (force) setBadge("Click a job & wait for description", "#92400e");
      return;
    }
    const key = job.external_id || job.url;
    const prevLen = lastSavedDescLen.get(key) || 0;
    if (!force && prevLen >= job.description_text.length) {
      return;
    }

    setBadge("Saving...", "#1e3a5f");
    try {
      const resp = await api.runtime.sendMessage({ type: "SAVE_JOB", payload: job });
      if (!resp || !resp.ok) {
        const reason = (resp && resp.error) || "Start .\\serve.ps1";
        console.warn("[Seek&Employ] Save failed:", reason);
        setBadge(reason.slice(0, 38), "#b91c1c");
        return;
      }
      const data = resp.data;
      lastSavedDescLen.set(key, job.description_text.length);
      if (data.status === "saved") {
        const cur = await store.get({ capturedCount: 0 });
        await store.set({ capturedCount: (cur.capturedCount || 0) + 1 });
      }
      const tag = data.excluded_reason
        ? `Saved (excluded: ${data.excluded_reason})`
        : `${data.status === "updated" ? "Updated" : "Saved"} ✓ (${data.priority || "queued"})`;
      setBadge(tag, data.excluded_reason ? "#6b7280" : "#15803d");
    } catch (err) {
      console.error("[Seek&Employ] Extension messaging error:", err);
      setBadge("Reload add-on & serve.ps1", "#b91c1c");
    }
  }

  // --- Minimal floating UI pill in bottom-right corner ---
  const bar = document.createElement("div");
  bar.id = "sae-capture-bar";
  Object.assign(bar.style, {
    position: "fixed",
    bottom: "16px",
    right: "16px",
    zIndex: "2147483647",
    display: "none",
    alignItems: "center",
    gap: "8px",
    padding: "8px 12px",
    borderRadius: "999px",
    background: "#0f172a",
    color: "#ffffff",
    fontFamily: "system-ui, -apple-system, sans-serif",
    fontSize: "12px",
    boxShadow: "0 4px 14px rgba(0,0,0,0.32)"
  });

  const saveBtn = document.createElement("button");
  saveBtn.textContent = "Save to Seek & Employ";
  Object.assign(saveBtn.style, {
    background: "#2563eb",
    color: "#fff",
    border: "none",
    borderRadius: "999px",
    padding: "5px 10px",
    cursor: "pointer",
    fontWeight: "600",
    fontSize: "12px"
  });
  saveBtn.addEventListener("click", () => saveCurrentJob(true));

  const autoBtn = document.createElement("button");
  Object.assign(autoBtn.style, {
    background: "#1e293b",
    color: "#cbd5e1",
    border: "1px solid #334155",
    borderRadius: "999px",
    padding: "5px 8px",
    cursor: "pointer",
    fontSize: "11px"
  });
  autoBtn.addEventListener("click", async () => {
    autoCapture = !autoCapture;
    await store.set({ autoCapture });
    updateAutoToggleUI();
    if (autoCapture) saveCurrentJob(false);
  });

  const statusSpan = document.createElement("span");
  statusSpan.style.fontWeight = "500";
  statusSpan.textContent = "Ready";

  function setBadge(text, bg) {
    statusSpan.textContent = text;
    statusSpan.style.padding = "2px 8px";
    statusSpan.style.borderRadius = "999px";
    statusSpan.style.background = bg;
  }

  function updateAutoToggleUI() {
    autoBtn.textContent = autoCapture ? "Auto: ON" : "Auto: OFF";
    autoBtn.style.color = autoCapture ? "#4ade80" : "#94a3b8";
  }

  function syncVisibility() {
    const show = isJobsPage();
    bar.style.display = show ? "flex" : "none";
    if (show && window.location.href !== lastHref) {
      lastHref = window.location.href;
      setBadge("Ready", "#334155");
      if (autoCapture) {
        clearTimeout(debounceTimer);
        debounceTimer = setTimeout(() => saveCurrentJob(false), 1200);
      }
    }
  }

  bar.append(saveBtn, autoBtn, statusSpan);
  document.body.appendChild(bar);
  updateAutoToggleUI();
  syncVisibility();

  // Handle LinkedIn SPA route transitions & DOM updates passively.
  setInterval(syncVisibility, 500);

  const observer = new MutationObserver(() => {
    if (!isJobsPage() || !autoCapture) return;
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(() => saveCurrentJob(false), 1200);
  });
  observer.observe(document.body, { childList: true, subtree: true });

  api.storage.onChanged.addListener((changes) => {
    if (changes.autoCapture) {
      autoCapture = Boolean(changes.autoCapture.newValue);
      updateAutoToggleUI();
    }
  });
})();
