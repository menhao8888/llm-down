(() => {
  const $ = (s) => document.querySelector(s);
  const $$ = (s) => Array.from(document.querySelectorAll(s));

  const state = {
    polling: null,
    only: "all",
    sort: "name_asc",
    offset: 0,
    limit: 200,
    lastTotalFiltered: 0,
    lastJob: null,
    currentItems: [],
    modalModel: "",
    lastJobKey: "",
    lastPageKey: "",
    lastPagerKey: "",
    sparkRange: "7d",
    sparkKey: "",
    sparkFetchedAt: 0,
    sparkBins: 0,
    sparkMap: {},
  };

  const els = {
    healthBadge: $("#healthBadge"),
    nextProbeBadge: $("#nextProbeBadge"),
    jobMeta: $("#jobMeta"),
    kTotal: $("#kTotal"),
    kDone: $("#kDone"),
    kOk: $("#kOk"),
    kFail: $("#kFail"),
    progressBar: $("#progressBar"),
    progressText: $("#progressText"),
    tbody: $("#tbody"),
    search: $("#search"),
    sort: $("#sort"),
    filteredHint: $("#filteredHint"),
    prevPage: $("#prevPage"),
    nextPage: $("#nextPage"),
    pageInfo: $("#pageInfo"),
    modal: $("#modal"),
    modalTitle: $("#modalTitle"),
    modalSummary: $("#modalSummary"),
    modalAttempts: $("#modalAttempts"),
    availChart: $("#availChart"),
    chartHint: $("#chartHint"),
  };

  const fmtTime = (ts) => {
    if (!ts) return "-";
    try {
      const d = new Date(ts * 1000);
      return d.toLocaleString();
    } catch {
      return "-";
    }
  };

  const escapeHtml = (s) =>
    String(s ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");

  const hash32 = (s) => {
    let h = 2166136261;
    for (let i = 0; i < s.length; i++) {
      h ^= s.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return (h >>> 0).toString(16);
  };

  const pill = (ok) => {
    if (ok === true) return `<span class="pill pill-ok"><span class="dot"></span>可用</span>`;
    if (ok === false) return `<span class="pill pill-fail"><span class="dot"></span>不可用</span>`;
    return `<span class="pill"><span class="dot"></span>未知</span>`;
  };

  const setHealth = (ok, text) => {
    els.healthBadge.className = "badge " + (ok ? "badge-ok" : "badge-fail");
    els.healthBadge.textContent = text;
  };

  const setJobMeta = (job) => {
    if (!job) {
      els.jobMeta.textContent = "未开始";
      return;
    }
    const s = job.status || "-";
    const t0 = fmtTime(job.started_at);
    const t1 = fmtTime(job.finished_at);
    const p = job.params || {};
    els.jobMeta.textContent = `状态=${s} · 开始=${t0} · 结束=${t1} · 并发=${p.concurrency ?? "-"} · 超时=${p.timeout_s ?? "-"}s`;
  };

  const setKpi = (job) => {
    const total = job?.total ?? "-";
    const done = job?.completed ?? "-";
    const ok = job?.ok ?? "-";
    const fail = job?.fail ?? "-";
    els.kTotal.textContent = total;
    els.kDone.textContent = done;
    els.kOk.textContent = ok;
    els.kFail.textContent = fail;
    const pct = total && total !== "-" ? Math.min(100, Math.floor((Number(done || 0) / Math.max(1, Number(total || 0))) * 100)) : 0;
    els.progressBar.style.width = pct + "%";
    els.progressText.textContent = pct + "%";
  };

  const api = async (method, url, body) => {
    const opt = { method, headers: { "Content-Type": "application/json" }, cache: "no-store" };
    if (body !== undefined) opt.body = JSON.stringify(body);
    const res = await fetch(url, opt);
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.ok === false) {
      const msg = data?.error ? String(data.error) : `HTTP ${res.status}`;
      throw new Error(msg);
    }
    return data;
  };

  const copyText = async (text) => {
    const s = String(text ?? "");
    if (!s) return false;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(s);
        return true;
      }
    } catch {}
    try {
      const ta = document.createElement("textarea");
      ta.value = s;
      ta.setAttribute("readonly", "true");
      ta.style.position = "fixed";
      ta.style.left = "-9999px";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      document.body.removeChild(ta);
      return Boolean(ok);
    } catch {
      return false;
    }
  };

  const sparkSvg = (pat) => {
    const s = String(pat || "");
    if (!s) return `<span class="hint">-</span>`;
    const n = s.length;
    const w = n;
    const h = 10;
    let out = `<svg class="spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">`;
    for (let i = 0; i < n; i++) {
      const ch = s[i];
      const fill = ch === "g" ? "rgba(18,185,129,0.88)" : ch === "r" ? "rgba(239,71,111,0.88)" : "rgba(17,24,39,0.12)";
      out += `<rect x="${i}" y="0" width="1" height="${h}" rx="0.2" fill="${fill}"></rect>`;
    }
    out += `</svg>`;
    return out;
  };

  const applySparks = () => {
    const map = state.sparkMap || {};
    const boxes = els.tbody ? Array.from(els.tbody.querySelectorAll(".spark-box[data-model]")) : [];
    for (const box of boxes) {
      const model = decodeURIComponent(box.dataset.model || "");
      const pat = map[model] || "";
      if ((box.dataset.pat || "") === pat) continue;
      box.dataset.pat = pat;
      box.innerHTML = sparkSvg(pat);
    }
  };

  const refreshSparks = (items) => {
    const models = (items || []).map((x) => String(x?.model || "").trim()).filter(Boolean);
    if (!models.length) return;
    const key = state.sparkRange + "|" + hash32(models.join("\n"));
    const now = Date.now();
    if (state.sparkKey === key && now - (state.sparkFetchedAt || 0) < 8000) {
      applySparks();
      return;
    }
    state.sparkKey = key;
    state.sparkFetchedAt = now;
    const qs = new URLSearchParams({ range: state.sparkRange, models: models.join(",") });
    api("GET", "/api/models/history_bulk?" + qs.toString())
      .then((d) => {
        state.sparkBins = Number(d?.meta?.bins || 0);
        state.sparkMap = d?.series || {};
        applySparks();
      })
      .catch(() => {});
  };

  const renderTable = (items) => {
    state.currentItems = items || [];
    if (!items || items.length === 0) {
      els.tbody.innerHTML = `<tr><td colspan="7" class="empty">暂无数据</td></tr>`;
      return;
    }
    const rows = items
      .map((r, idx) => {
        const modelRaw = String(r.model || "");
        const model = escapeHtml(modelRaw);
        const modelEnc = encodeURIComponent(String(r.model || ""));
        const copyBtn = `<button class="copy-btn" type="button" data-copy-model="${escapeHtml(modelRaw)}" title="复制模型名称" aria-label="复制模型名称">
          <svg viewBox="0 0 24 24" width="16" height="16" fill="none">
            <path d="M9 9h10v10H9V9Z" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"></path>
            <path d="M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"></path>
          </svg>
        </button>`;
        const modelCell = `<div class="model-cell"><span class="mono">${model}</span>${copyBtn}</div>`;
        const histCell = `<div class="spark-box" data-model="${modelEnc}"><span class="hint">-</span></div>`;
        const ok = pill(Boolean(r.ok));
        const method = escapeHtml(r.method || "-");
        const code = escapeHtml(r.status ?? "-");
        const lat = escapeHtml((r.latency_ms ?? "-") + "ms");
        let err = "";
        const at = Array.isArray(r.attempts) ? r.attempts : [];
        for (let i = at.length - 1; i >= 0; i--) {
          if (at[i] && at[i].error) {
            err = String(at[i].error || "");
            break;
          }
        }
        const errCell = err ? `<span class="mono err-text" title="${escapeHtml(err)}">${escapeHtml(err)}</span>` : `<span class="hint">-</span>`;
        return `<tr data-idx="${idx}"><td>${modelCell}</td><td>${histCell}</td><td>${ok}</td><td class="mono">${method}</td><td class="mono">${code}</td><td class="mono">${lat}</td><td>${errCell}</td></tr>`;
      })
      .join("");
    els.tbody.innerHTML = rows;
    applySparks();
  };

  const setPager = (totalFiltered) => {
    const off = state.offset;
    const lim = state.limit;
    const total = totalFiltered ?? 0;
    const a = total === 0 ? 0 : off + 1;
    const b = Math.min(total, off + lim);
    els.pageInfo.textContent = total === 0 ? "-" : `${a}-${b} / ${total}`;
    els.prevPage.disabled = off <= 0;
    els.nextPage.disabled = off + lim >= total;
  };

  const tick = async () => {
    const q = String(els.search.value || "").trim();
    const sort = String(els.sort.value || "name_asc");
    const qs = new URLSearchParams({
      q,
      only: state.only,
      sort,
      offset: String(state.offset),
      limit: String(state.limit),
    });
    const data = await api("GET", `/api/jobs/latest/snapshot?` + qs.toString());
    const job = data.job;
    if (!job) {
      if (!state.lastJob) {
        setJobMeta(null);
        setKpi(null);
        renderTable([]);
        els.filteredHint.textContent = "-";
        setPager(0);
      }
      return;
    }
    state.lastJob = job;
    state.lastTotalFiltered = Number(data.total_filtered || 0);

    const p = job.params || {};
    const jobKey = [
      job.id,
      job.status,
      job.started_at,
      job.finished_at,
      job.total,
      job.completed,
      job.ok,
      job.fail,
      p.concurrency,
      p.timeout_s,
    ].join("|");
    if (jobKey !== state.lastJobKey) {
      state.lastJobKey = jobKey;
      setJobMeta(job);
      setKpi(job);
    }

    const items = data.items || [];
    const pageKey = hash32(
      items
        .map((r) => {
          const at = Array.isArray(r.attempts) ? r.attempts : [];
          const lastErr = at.length ? String(at[at.length - 1]?.error || "") : "";
          return [r.model, r.ok, r.status, r.method, r.latency_ms, lastErr].join("\t");
        })
        .join("\n"),
    );
    if (pageKey !== state.lastPageKey) {
      state.lastPageKey = pageKey;
      renderTable(items);
    } else {
      state.currentItems = items;
      applySparks();
    }

    const pagerKey = [state.offset, state.limit, state.lastTotalFiltered].join("|");
    if (pagerKey !== state.lastPagerKey) {
      state.lastPagerKey = pagerKey;
      els.filteredHint.textContent = state.lastTotalFiltered ? `匹配 ${state.lastTotalFiltered}` : "-";
      setPager(state.lastTotalFiltered);
    }

    refreshSparks(items);

    if (job.status === "error" && job.error) setHealth(false, "任务错误");
    return data;
  };

  const startPolling = () => {
    stopPolling();
    state.polling = setInterval(() => {
      tick().catch(() => {});
    }, 900);
  };

  const stopPolling = () => {
    if (state.polling) clearInterval(state.polling);
    state.polling = null;
  };

  const updateCountdown = async () => {
    const s = await api("GET", "/api/scheduler");
    if (!s.enabled) {
      els.nextProbeBadge.textContent = "下次探测：已关闭";
      els.nextProbeBadge.className = "badge badge-muted";
      return;
    }
    const now = Date.now() / 1000;
    const next = Number(s.next_run_at || 0);
    const left = Math.max(0, Math.floor(next - now));
    const mm = String(Math.floor(left / 60)).padStart(2, "0");
    const ss = String(left % 60).padStart(2, "0");
    els.nextProbeBadge.textContent = `下次探测：${mm}:${ss}`;
    els.nextProbeBadge.className = "badge badge-warn";
  };

  const getSelectedRange = () => {
    const b = $$(".chip[data-range]").find((x) => x.classList.contains("chip-on"));
    return b?.dataset?.range || "1h";
  };

  const setSelectedRange = (range) => {
    $$(".chip[data-range]").forEach((x) => x.classList.remove("chip-on"));
    const b = $(`.chip[data-range="${CSS.escape(range)}"]`);
    if (b) b.classList.add("chip-on");
  };

  const fetchHistory = async (model, range) => {
    if (!model) return null;
    const qs = new URLSearchParams({ model: String(model), range: String(range || "1h") });
    return await api("GET", "/api/models/history?" + qs.toString());
  };

  const svgEl = (name, attrs) => {
    const el = document.createElementNS("http://www.w3.org/2000/svg", name);
    Object.entries(attrs || {}).forEach(([k, v]) => el.setAttribute(k, String(v)));
    return el;
  };

  const renderAvailabilityChart = (data) => {
    const svg = els.availChart;
    if (!svg) return;
    while (svg.firstChild) svg.removeChild(svg.firstChild);

    const W = 1000;
    const H = 140;
    svg.appendChild(svgEl("rect", { x: 0, y: 0, width: W, height: H, rx: 12, fill: "rgba(17,24,39,0.03)" }));

    const buckets = data?.buckets || [];
    const meta = data?.meta || {};
    const total = Number(meta.samples || 0);
    const ok = Number(meta.ok || 0);
    const fail = Number(meta.fail || 0);
    const range = String(meta.range || "-");
    const rangeLabel =
      range === "1m" ? "1月" : range === "6m" ? "6个月" : range === "1y" ? "1年" : range;
    const t0 = meta.from_ts ? new Date(meta.from_ts * 1000).toLocaleString() : "-";
    const t1 = meta.to_ts ? new Date(meta.to_ts * 1000).toLocaleString() : "-";
    els.chartHint.textContent = total
      ? `范围 ${rangeLabel} · 样本 ${total}（OK ${ok} / FAIL ${fail}）· ${t0} → ${t1}`
      : `范围 ${rangeLabel} · 暂无历史数据`;

    if (!buckets.length) return;
    const pad = 10;
    const x0 = pad;
    const y0 = 26;
    const cw = W - pad * 2;
    const ch = H - y0 - 14;
    const n = buckets.length;
    const gap = 2;
    const bw = Math.max(2, Math.floor((cw - gap * (n - 1)) / n));

    for (let i = 0; i < n; i++) {
      const b = buckets[i];
      const bt = Number(b.total || 0);
      const bok = Number(b.ok || 0);
      const bfail = Number(b.fail || 0);
      const has = bt > 0;
      const isOk = has ? bok >= bfail : false;
      const fill = has ? (isOk ? "rgba(18,185,129,0.78)" : "rgba(239,71,111,0.78)") : "rgba(17,24,39,0.12)";
      const x = x0 + i * (bw + gap);
      svg.appendChild(svgEl("rect", { x, y: y0, width: bw, height: ch, rx: 4, fill }));
    }

    svg.appendChild(svgEl("text", { x: x0, y: 18, fill: "rgba(17,24,39,0.62)", "font-size": 12, "font-family": "ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, 'Liberation Mono', 'Courier New', monospace" }))
      .appendChild(document.createTextNode(t0));
    svg.appendChild(svgEl("text", { x: x0 + cw, y: 18, fill: "rgba(17,24,39,0.62)", "font-size": 12, "text-anchor": "end", "font-family": "ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, 'Liberation Mono', 'Courier New', monospace" }))
      .appendChild(document.createTextNode(t1));
  };

  const refreshChart = async () => {
    const model = state.modalModel;
    const range = getSelectedRange();
    const data = await fetchHistory(model, range).catch(() => null);
    renderAvailabilityChart(data);
  };

  const openModal = (r) => {
    if (!r) return;
    state.modalModel = r.model || "";
    els.modalTitle.textContent = r.model || "模型详情";
    const s = [
      `model=${r.model ?? "-"}`,
      `ok=${r.ok ? "true" : "false"}`,
      `method=${r.method ?? "-"}`,
      `status=${r.status ?? "-"}`,
      `latency_ms=${r.latency_ms ?? "-"}`,
    ].join(" · ");
    els.modalSummary.textContent = s;
    const at = Array.isArray(r.attempts) ? r.attempts : [];
    els.modalAttempts.innerHTML = at
      .map((a) => {
        const ok = a.ok ? `<span class="pill pill-ok"><span class="dot"></span>OK</span>` : `<span class="pill pill-fail"><span class="dot"></span>FAIL</span>`;
        const meta = `${a.method ?? "-"} · status=${a.status ?? "-"} · ${a.latency_ms ?? "-"}ms`;
        const err = a.error ? `<div class="attempt-e">${escapeHtml(a.error)}</div>` : `<div class="attempt-e hint">-</div>`;
        return `<div class="attempt"><div class="attempt-h"><div class="attempt-m">${escapeHtml(meta)}</div><div>${ok}</div></div>${err}</div>`;
      })
      .join("");
    els.modal.classList.remove("modal-off");
    refreshChart().catch(() => {});
  };

  const closeModal = () => els.modal.classList.add("modal-off");

  const wire = () => {
    $$(".chip[data-range]").forEach((b) =>
      b.addEventListener("click", () => {
        $$(".chip[data-range]").forEach((x) => x.classList.remove("chip-on"));
        b.classList.add("chip-on");
        refreshChart().catch(() => {});
      }),
    );

    $$(".seg-btn").forEach((b) =>
      b.addEventListener("click", () => {
        $$(".seg-btn").forEach((x) => x.classList.remove("seg-on"));
        b.classList.add("seg-on");
        state.only = b.dataset.only || "all";
        state.offset = 0;
        tick().catch(() => {});
      }),
    );

    els.search.addEventListener("input", () => {
      state.offset = 0;
      tick().catch(() => {});
    });
    els.sort.addEventListener("change", () => {
      state.offset = 0;
      tick().catch(() => {});
    });

    els.prevPage.addEventListener("click", () => {
      state.offset = Math.max(0, state.offset - state.limit);
      tick().catch(() => {});
    });
    els.nextPage.addEventListener("click", () => {
      state.offset = state.offset + state.limit;
      tick().catch(() => {});
    });

    els.tbody.addEventListener("click", (ev) => {
      const copyBtn = ev.target?.closest?.("[data-copy-model]");
      if (copyBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        const model = copyBtn.dataset.copyModel || "";
        copyText(model).then((ok) => {
          if (!ok) return;
          copyBtn.classList.add("copy-done");
          setTimeout(() => copyBtn.classList.remove("copy-done"), 900);
        });
        return;
      }
      const tr = ev.target?.closest?.("tr");
      if (!tr) return;
      const idx = Number(tr.dataset.idx || "NaN");
      if (!Number.isFinite(idx)) return;
      const r = state.currentItems[idx];
      openModal(r);
    });

    els.modal.addEventListener("click", (ev) => {
      const t = ev.target;
      if (t && t.dataset && t.dataset.close) closeModal();
    });
    window.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") closeModal();
    });
  };

  const init = async () => {
    wire();
    try {
      await api("GET", "/api/health");
      setHealth(true, "服务正常");
    } catch {
      setHealth(false, "服务不可用");
    }
    setSelectedRange("1h");
    startPolling();
    setInterval(() => {
      updateCountdown().catch(() => {});
    }, 1000);
    updateCountdown().catch(() => {});
  };

  init();
})();
