function showToast(message, durationMs = 3500) {
  const el = document.getElementById("toast");
  if (!el) return;
  el.textContent = message;
  el.hidden = false;
  clearTimeout(window.__toastTimer);
  window.__toastTimer = setTimeout(() => { el.hidden = true; }, durationMs);
}

// Tabs switching
document.addEventListener("click", (e) => {
  const btn = e.target.closest(".tab");
  if (!btn) return;
  const container = btn.closest(".card");
  const targetId = btn.getAttribute("data-tab");
  if (!container || !targetId) return;
  container.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
  container.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
  btn.classList.add("active");
  const panel = container.querySelector(`#${targetId}`);
  if (panel) panel.classList.add("active");
});

// Sortable ranking table (extracts leading numeric token cleanly)
function extractLeadingNumber(text) {
  const m = text.trim().match(/^[+\-]?\d+(?:,\d+)*(?:\.\d+)?/);
  if (!m) return Number.NaN;
  return parseFloat(m[0].replaceAll(",", ""));
}

document.querySelectorAll(".sortable-table th").forEach((th) => {
  th.addEventListener("click", () => {
    const table = th.closest("table");
    const tbody = table.querySelector("tbody");
    const colIdx = Number(th.getAttribute("data-col"));
    const asc = th.getAttribute("data-dir") !== "asc";
    th.setAttribute("data-dir", asc ? "asc" : "desc");
    const rows = Array.from(tbody.querySelectorAll("tr"));
    rows.sort((a, b) => {
      const aTxt = (a.children[colIdx]?.textContent || "").trim();
      const bTxt = (b.children[colIdx]?.textContent || "").trim();
      const aNum = extractLeadingNumber(aTxt);
      const bNum = extractLeadingNumber(bTxt);
      if (!Number.isNaN(aNum) && !Number.isNaN(bNum)) {
        return asc ? aNum - bNum : bNum - aNum;
      }
      return asc ? aTxt.localeCompare(bTxt, "zh-Hant") : bTxt.localeCompare(aTxt, "zh-Hant");
    });
    rows.forEach((r) => tbody.appendChild(r));
  });
});

// Delegated watchlist row actions (XSS-safe data-* attributes)
document.addEventListener("click", (e) => {
  const toggleBtn = e.target.closest("[data-toggle-stock]");
  if (toggleBtn) {
    toggleStock(
      toggleBtn.dataset.code || "",
      toggleBtn.dataset.name || "",
      parseInt(toggleBtn.dataset.lots || "0", 10),
      toggleBtn.dataset.nextEnabled === "true",
    );
    return;
  }
  const moveBtn = e.target.closest("[data-move-code]");
  if (moveBtn) {
    moveStock(moveBtn.dataset.moveCode || "", parseInt(moveBtn.dataset.moveDelta || "0", 10));
    return;
  }
  const delBtn = e.target.closest("[data-delete-code]");
  if (delBtn) {
    deleteStock(delBtn.dataset.deleteCode || "");
  }
});

function filterRankingTable() {
  const src = document.getElementById("filter-source")?.value || "";
  const grade = document.getElementById("filter-grade")?.value || "";
  document.querySelectorAll("#ranking-table tbody tr").forEach((tr) => {
    const rSrc = tr.getAttribute("data-source") || "";
    const rGrade = tr.getAttribute("data-grade") || "";
    const matchSrc = !src || rSrc.includes(src);
    const matchGrade = !grade || rGrade.toUpperCase().startsWith(grade);
    tr.style.display = matchSrc && matchGrade ? "" : "none";
  });
}

async function pollUntilDone(prevLatestId = 0, navigateToReport = false) {
  for (let i = 0; i < 120; i++) {
    await new Promise((r) => setTimeout(r, 3000));
    const res = await fetch("/api/runs?limit=3");
    if (!res.ok) continue;
    const runs = await res.json();
    const newest = runs.find((r) => Number(r.id) > prevLatestId);
    if (newest && newest.status !== "running") {
      showToast(`執行結束（#${newest.id} 狀態：${newest.status}），即將更新頁面...`);
      setTimeout(() => {
        if (navigateToReport) {
          window.location.href = `/reports/${newest.id}`;
        } else {
          window.location.reload();
        }
      }, 800);
      return;
    }
  }
  showToast("背景執行時間較長，請稍後手動重新整理檢視結果。", 6000);
}

async function triggerRunToday() {
  showToast("已送出今日盤後分析請求，背景執行中...");
  const res = await fetch("/api/pipeline/run", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ target_date: null, force: true, notify: true }),
  });
  const data = await res.json();
  if (res.ok) {
    pollUntilDone(data.prev_latest_id || 0, false);
  } else {
    showToast(`無法啟動：${data.detail || "請檢查執行日誌"}`, 5000);
  }
}

function openBackfillModal() {
  const dlg = document.getElementById("backfill-dialog");
  if (dlg) dlg.showModal();
}

async function submitBackfill(event) {
  event.preventDefault();
  const dateVal = document.getElementById("backfill-date").value;
  const notifyVal = document.getElementById("backfill-notify").checked;
  if (!dateVal) return;
  document.getElementById("backfill-dialog").close();
  showToast(`已排入補跑 ${dateVal}，背景執行中...`);
  const res = await fetch("/api/pipeline/run", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ target_date: dateVal.replaceAll("-", ""), force: true, notify: notifyVal }),
  });
  const data = await res.json();
  if (res.ok) {
    pollUntilDone(data.prev_latest_id || 0, false);
  } else {
    showToast(`無法補跑：${data.detail || "請檢查輸入日期"}`, 5000);
  }
}

async function retryAi(runId) {
  showToast(`正在使用已存數據重跑 AI 報告 (#${runId})...`);
  const res = await fetch(`/api/pipeline/retry-ai/${runId}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ notify: false }),
  });
  const data = await res.json();
  if (res.ok) {
    const onDetailPage = window.location.pathname.startsWith("/reports/");
    pollUntilDone(data.prev_latest_id || 0, onDetailPage);
  } else {
    showToast(`無法重跑 AI：${data.detail || "請檢查紀錄"}`, 5000);
  }
}

async function retryNotify(runId) {
  showToast(`正在重送 Gmail / LINE 通知 (#${runId})...`);
  const res = await fetch(`/api/pipeline/retry-notify/${runId}`, { method: "POST" });
  const data = await res.json();
  if (res.ok) {
    showToast(`通知完成：Gmail=${data.gmail_status} | LINE=${data.line_status}`);
    setTimeout(() => window.location.reload(), 1200);
  } else {
    showToast(`通知失敗：${data.detail || "未知錯誤"}`);
  }
}

async function triggerMarginBackfill() {
  showToast("正在補齊當日大盤融資餘額...");
  const res = await fetch("/api/pipeline/margin-backfill", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ target_date: null }),
  });
  const data = await res.json();
  showToast(`融資補齊結果：${data.status}${data.error_message ? " - " + data.error_message : ""}`);
  if (data.status === "completed") setTimeout(() => window.location.reload(), 1000);
}

// Market Chips Charts & Forms
async function initMarketCharts() {
  if (typeof Chart === "undefined") return;
  const res = await fetch("/api/market-chips?limit=40");
  if (!res.ok) return;
  const rows = (await res.json()).reverse();
  if (!rows.length) return;

  const labels = rows.map((r) => r.trade_date);
  const ctx1 = document.getElementById("chart-taiex-margin");
  if (ctx1) {
    new Chart(ctx1, {
      type: "line",
      data: {
        labels,
        datasets: [
          { label: "加權指數", data: rows.map((r) => r.taiex_close), borderColor: "#1e3a8a", yAxisID: "y", tension: 0.2 },
          { label: "預估融資維持率(%)", data: rows.map((r) => r.est_margin_ratio_pct), borderColor: "#dc2626", borderDash: [5, 4], yAxisID: "y1", tension: 0.2 },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        scales: { y: { position: "left" }, y1: { position: "right", grid: { drawOnChartArea: false } } },
      },
    });
  }

  const ctx2 = document.getElementById("chart-inst");
  if (ctx2) {
    new Chart(ctx2, {
      type: "bar",
      data: {
        labels,
        datasets: [
          { label: "上市外資(億)", data: rows.map((r) => r.twse_foreign_yi), backgroundColor: "rgba(37, 99, 235, 0.7)" },
          { label: "上市投信(億)", data: rows.map((r) => r.twse_itc_yi), backgroundColor: "rgba(220, 38, 38, 0.75)" },
        ],
      },
      options: { responsive: true, maintainAspectRatio: false },
    });
  }
}

async function submitCalibrateMargin(event) {
  event.preventDefault();
  const trade_date = document.getElementById("cal-date").value;
  const est_margin_ratio_pct = parseFloat(document.getElementById("cal-ratio").value);
  const res = await fetch("/api/market-chips/calibrate-margin", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ trade_date, est_margin_ratio_pct }),
  });
  const data = await res.json();
  if (res.ok) {
    showToast(`已校正 ${trade_date} 維持率為 ${est_margin_ratio_pct}%`);
    setTimeout(() => window.location.reload(), 800);
  } else {
    showToast(`校正失敗：${data.detail}`);
  }
}

async function submitImportCsv(event) {
  event.preventDefault();
  const fileInput = document.getElementById("csv-file");
  if (!fileInput.files.length) return;
  const fd = new FormData();
  fd.append("file", fileInput.files[0]);
  const res = await fetch("/api/market-chips/import-csv", { method: "POST", body: fd });
  const data = await res.json();
  if (res.ok) {
    showToast(`成功匯入 ${data.imported} 筆大盤籌碼歷史紀錄！`);
    setTimeout(() => window.location.reload(), 900);
  } else {
    showToast(`匯入失敗：${data.detail || "格式錯誤"}`);
  }
}

// Watchlist & Settings
async function addCoreStock(event) {
  event.preventDefault();
  const code = document.getElementById("wl-code").value.trim();
  const name = document.getElementById("wl-name").value.trim();
  const manual_issued_lots = parseInt(document.getElementById("wl-lots").value || "0", 10);
  const res = await fetch("/api/watchlist", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ code, name, manual_issued_lots, enabled: true }),
  });
  if (res.ok) {
    showToast(`已儲存核心股 ${code}`);
    window.location.reload();
  } else {
    const data = await res.json();
    showToast(`儲存失敗：${data.detail}`);
  }
}

async function toggleStock(code, name, lots, enabled) {
  await fetch("/api/watchlist", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ code, name, manual_issued_lots: lots, enabled }),
  });
  window.location.reload();
}

async function deleteStock(code) {
  if (!confirm(`確定刪除核心觀察股 ${code}？`)) return;
  await fetch(`/api/watchlist/${code}`, { method: "DELETE" });
  window.location.reload();
}

async function moveStock(code, delta) {
  const rows = Array.from(document.querySelectorAll("#watchlist-table tbody tr[data-code]"));
  const codes = rows.map((r) => r.getAttribute("data-code"));
  const idx = codes.indexOf(code);
  const target = idx + delta;
  if (idx < 0 || target < 0 || target >= codes.length) return;
  [codes[idx], codes[target]] = [codes[target], codes[idx]];
  await fetch("/api/watchlist/reorder", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ codes }),
  });
  window.location.reload();
}

async function saveSettings(event) {
  event.preventDefault();
  const payload = {
    screener: {
      min_volume_lots: parseInt(document.getElementById("set-min-vol").value, 10),
      min_itc_volume_ratio_pct: parseFloat(document.getElementById("set-min-ratio").value),
      screener_limit: parseInt(document.getElementById("set-limit").value, 10),
    },
    notifications: {
      enable_gmail: document.getElementById("set-gmail").checked,
      enable_line: document.getElementById("set-line").checked,
    },
    cache: {
      chip_lookback_trading_days: parseInt(document.getElementById("set-lookback").value, 10),
    },
  };
  const res = await fetch("/api/settings", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (res.ok) showToast("設定已儲存！");
}

async function testNotifyChannels() {
  const box = document.getElementById("notify-test-result");
  if (box) box.textContent = "測試連線中...";
  const res = await fetch("/api/notify/test", { method: "POST" });
  const data = await res.json();
  if (box) box.textContent = `Gmail: ${data.gmail} ｜ LINE: ${data.line}`;
  showToast("通道測試完成");
}
