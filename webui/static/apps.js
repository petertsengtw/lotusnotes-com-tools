// 特約商店申請後台（sdd8.md 第二階段）。以「申請」為中心：清單 → 點一筆看明細，
// 只顯示這個狀態能做的動作。共用 app.js 的 api()、toast()、attachJob()、$()。

let apps = [];
let appsFilter = "open";
let appsLoaded = false;
let currentApp = null;

const NEXT_STEP = {
  pending: "核對下方資料與統編查證結果，決定核准或婉拒。核准後同意日自動填今天。",
  approved: "按「產生同意書 PDF」套版（會開 Word、上傳伺服器，約 1 分鐘），完成後用 Email 把同意書寄給店家。",
  contract_ready: "同意書已產生。用 Email 寄給店家（附件：按「開啟同意書 PDF」，或從下方「同意書下載網址」下載），等店家蓋好商店印鑑與代表人簽章回信，核對無誤後按「收到回信，標記完成」。",
  merchant_signed: "店家已在網頁或 LINE 回傳用印檔（2026-10-28 前的舊件）。開啟檔案核對，無誤後標記完成。",
  completed: "已完成。記得到 Notes 新增這家店，再到「工具」執行「同步特約商店 + 福利公告」。",
  rejected: "已婉拒，不需要處理。",
  abandoned: "已結案（放棄），不需要處理。",
};

const FIELD_ROWS = [
  ["applicationId", "申請編號"],
  ["storeName", "店名"],
  ["businessCategory", "營業類別"],
  ["taxId", "統一編號"],
  ["ownerName", "負責人"],
  ["contactPerson", "聯絡人"],
  ["phone", "電話"],
  ["email", "Email"],
  ["address", "地址"],
  ["discountContent", "優惠內容"],
  ["validityLabel", "適用期間"],
  ["contractStartDate", "同意日"],
  ["contractEndDate", "到期日"],
  ["note", "店家備註"],
  ["reviewNote", "審核備註"],
  ["contractUrl", "同意書下載網址"],
  ["queryCode", "查詢碼"],
];

// ---------- 切換頁面 ----------

function showView() {
  const view = location.hash === "#apps" ? "apps" : "tools";
  $("menu").hidden = view !== "tools";
  $("search").hidden = view !== "tools";
  $("apps-view").hidden = view !== "apps";
  document.querySelectorAll(".tabs a").forEach((a) => a.classList.toggle("active", a.dataset.view === view));
  document.title = view === "apps" ? "特約商店申請｜自動化工具" : "自動化工具";
  if (view === "apps" && !appsLoaded) loadApps();
}
window.addEventListener("hashchange", showView);

// ---------- 清單 ----------

async function loadApps() {
  appsLoaded = true;
  const list = $("apps-list");
  list.innerHTML = '<p class="loading">從雲端讀取申請中…</p>';
  try {
    apps = (await api("/api/apps")).applications;
    renderApps();
  } catch (err) {
    appsLoaded = false;
    list.innerHTML = "";
    const p = document.createElement("p");
    p.className = "error";
    p.textContent = `讀取失敗：${err.message}`;
    list.appendChild(p);
  }
}

function appMatches(app, keyword) {
  if (!keyword) return true;
  const digits = keyword.replace(/\D/g, "");
  return ["applicationId", "storeName", "ownerName", "contactPerson", "taxId", "phone", "email"].some((k) => {
    const v = String(app[k] || "").toLowerCase();
    return v.includes(keyword) || (digits.length >= 3 && /^[\d\s()+\/-]+$/.test(keyword) && v.replace(/\D/g, "").includes(digits));
  });
}

function renderApps() {
  const keyword = $("apps-search").value.trim().toLowerCase();
  const shown = apps.filter((a) => (appsFilter === "all" || keyword || a.isOpen) && appMatches(a, keyword));
  const openCount = apps.filter((a) => a.isOpen).length;
  document.querySelector('[data-filter="open"]').textContent = `需要處理（${openCount}）`;
  document.querySelector('[data-filter="all"]').textContent = `全部（${apps.length}）`;

  const list = $("apps-list");
  list.innerHTML = "";
  if (!shown.length) {
    const p = document.createElement("p");
    p.className = "empty";
    p.textContent = keyword ? `找不到符合「${keyword}」的申請` : "目前沒有需要處理的申請 🎉";
    list.appendChild(p);
    return;
  }

  const table = document.createElement("table");
  table.className = "apps-table";
  table.innerHTML = "<thead><tr><th>申請編號</th><th>店名</th><th>類別</th><th>狀態</th><th>送出時間</th></tr></thead>";
  const tbody = document.createElement("tbody");
  for (const app of shown) {
    const tr = document.createElement("tr");
    tr.tabIndex = 0;
    const cells = [app.applicationId, app.storeName, app.businessCategory, null, app.submittedLabel];
    cells.forEach((text, i) => {
      const td = document.createElement("td");
      if (i === 3) td.appendChild(statusPill(app));
      else td.textContent = text || "";
      tr.appendChild(td);
    });
    tr.addEventListener("click", () => openApp(app.applicationId));
    tr.addEventListener("keydown", (e) => { if (e.key === "Enter") openApp(app.applicationId); });
    tbody.appendChild(tr);
  }
  table.appendChild(tbody);
  list.appendChild(table);
}

function statusPill(app) {
  const span = document.createElement("span");
  span.className = `status-pill s-${app.status}`;
  span.textContent = app.statusLabel;
  return span;
}

document.querySelectorAll(".segmented button").forEach((b) => b.addEventListener("click", () => {
  appsFilter = b.dataset.filter;
  document.querySelectorAll(".segmented button").forEach((x) => x.classList.toggle("active", x === b));
  renderApps();
}));
$("apps-search").addEventListener("input", renderApps);
$("apps-refresh").addEventListener("click", loadApps);
$("apps-folder").addEventListener("click", () => api("/api/apps/open-folder", {}).catch((e) => toast(e.message)));

// ---------- 明細 ----------

function openApp(id) {
  currentApp = apps.find((a) => a.applicationId === id);
  if (!currentApp) return;
  renderAppDetail();
  $("app-dialog").showModal();
}

function renderAppDetail() {
  const app = currentApp;
  const pill = $("app-status");
  pill.className = `status-pill s-${app.status}`;
  pill.textContent = app.statusLabel;
  $("app-title").textContent = app.storeName;
  $("app-sub").textContent = `申請編號 ${app.applicationId}・送出 ${app.submittedLabel}`;
  $("app-next").textContent = NEXT_STEP[app.status] || "";
  $("app-error").hidden = true;

  const dl = $("app-fields");
  dl.innerHTML = "";
  for (const [key, label] of FIELD_ROWS) {
    let value = app[key];
    if (key === "contactPerson" && !value) value = "（同負責人）";
    if (key === "contractEndDate" && app.contractStartDate && !value) value = "長期有效";
    if (!value) continue;
    const dt = document.createElement("dt");
    dt.textContent = label;
    const dd = document.createElement("dd");
    if (key === "queryCode") {
      // 查詢碼是店家下載同意書的憑證，預設遮住
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "link";
      btn.textContent = "顯示（告知店家前先核對身分）";
      btn.addEventListener("click", () => { dd.textContent = value; });
      dd.appendChild(btn);
    } else if (key === "email") {
      const a = document.createElement("a");
      a.href = `mailto:${value}?subject=${encodeURIComponent(`花蓮慈濟醫院特約商店同意書（${app.storeName}）`)}`;
      a.textContent = value;
      dd.appendChild(a);
    } else if (key === "contractUrl") {
      const a = document.createElement("a");
      a.href = value;
      a.target = "_blank";
      a.rel = "noopener";
      a.textContent = "開啟";
      dd.appendChild(a);
    } else {
      dd.textContent = value;
    }
    dl.append(dt, dd);
  }

  const progress = $("app-progress");
  progress.innerHTML = "";
  for (const step of app.progress) {
    const li = document.createElement("li");
    li.textContent = `${step.at}　${step.label}`;
    progress.appendChild(li);
  }

  // 統編查證只在待審核時自動查（要連經濟部開放資料，稍慢）
  $("app-taxid-section").hidden = app.status !== "pending";
  if (app.status === "pending") loadTaxId(app.applicationId);

  renderActions();
}

async function loadTaxId(id) {
  $("app-taxid").textContent = "查詢中…";
  try {
    const report = (await api(`/api/apps/${id}/taxid`)).report;
    if (currentApp && currentApp.applicationId === id) $("app-taxid").textContent = report;
  } catch (err) {
    $("app-taxid").textContent = `查證失敗：${err.message}（不影響審核，可自行到經濟部商工登記查詢）`;
  }
}

function actionButton(label, cls, handler) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = cls;
  b.textContent = label;
  b.addEventListener("click", async () => {
    $("app-error").hidden = true;
    const all = $("app-actions").querySelectorAll("button");
    all.forEach((x) => { x.disabled = true; });
    try {
      await handler();
    } catch (err) {
      $("app-error").textContent = err.message;
      $("app-error").hidden = false;
    } finally {
      all.forEach((x) => { x.disabled = false; });
    }
  });
  return b;
}

function renderActions() {
  const app = currentApp;
  const id = app.applicationId;
  const box = $("app-actions");
  box.innerHTML = "";

  if (app.status === "pending") {
    if (app.contractSource === "own_template") {
      box.appendChild(actionButton("開啟店家上傳的合約書", "ghost", () => api(`/api/apps/${id}/open`, { what: "own_template" })));
    }
    const note = document.createElement("textarea");
    note.id = "review-note";
    note.rows = 2;
    note.placeholder = "審核備註（核准可不填；婉拒必填，會顯示給店家看）";
    box.appendChild(note);
    const row = document.createElement("div");
    row.className = "row";
    row.appendChild(actionButton("婉拒", "danger", async () => {
      if (!note.value.trim()) throw new Error("婉拒請在上面填寫理由");
      if (!confirm(`確定婉拒「${app.storeName}」？`)) return;
      await api(`/api/apps/${id}/review`, { decision: "rejected", note: note.value });
      await afterChange(`已婉拒「${app.storeName}」`);
    }));
    row.appendChild(actionButton("核准", "primary", async () => {
      if (!confirm(`確定核准「${app.storeName}」？同意日會填今天。`)) return;
      await api(`/api/apps/${id}/review`, { decision: "approved", note: note.value });
      await afterChange(`已核准「${app.storeName}」，下一步：產生同意書 PDF`);
    }));
    box.appendChild(row);
  }

  if (app.status === "approved") {
    const count = apps.filter((a) => a.status === "approved").length;
    box.appendChild(actionButton(count > 1 ? `產生同意書 PDF（會一起處理已核准的 ${count} 筆）` : "產生同意書 PDF", "primary", async () => {
      const data = await api("/api/apps/generate", {});
      $("app-dialog").close();
      attachJob(data.job);
    }));
  }

  if (app.status === "contract_ready") {
    if (app.hasLocalCopy) {
      box.appendChild(actionButton("開啟同意書 PDF", "ghost", () => api(`/api/apps/${id}/open`, { what: "local" })));
    }
    if (app.email) {
      const mail = document.createElement("a");
      mail.className = "button ghost";
      mail.href = `mailto:${app.email}?subject=${encodeURIComponent(`花蓮慈濟醫院特約商店同意書（${app.storeName}）`)}`;
      mail.textContent = "寫信給店家";
      box.appendChild(mail);
    }
  }

  if (app.status === "merchant_signed") {
    box.appendChild(actionButton("開啟店家回傳的檔案", "ghost", () => api(`/api/apps/${id}/open`, { what: "merchant_signed" })));
  }

  if (app.status === "contract_ready" || app.status === "merchant_signed") {
    box.appendChild(actionButton("收到回信，標記完成", "primary", async () => {
      if (!confirm(`「${app.storeName}」的同意書：商店印鑑、代表人簽章都已蓋好？\n確定後標記完成。`)) return;
      await api(`/api/apps/${id}/complete`, {});
      await afterChange(`「${app.storeName}」已完成。記得存檔店家回信的同意書，並到 Notes 新增店家後同步。`);
    }));
  }

  if (app.isOpen) {
    box.appendChild(actionButton("結案（放棄）", "ghost subtle", async () => {
      if (!confirm(`確定把「${app.storeName}」標記為放棄、不予受理？之後不能再處理這筆申請。`)) return;
      await api(`/api/apps/${id}/abandon`, {});
      await afterChange(`「${app.storeName}」已結案（放棄）`);
    }));
  }
}

async function afterChange(message) {
  const id = currentApp.applicationId;
  await loadApps();
  toast(message);
  currentApp = apps.find((a) => a.applicationId === id);
  if (currentApp) renderAppDetail();
  else $("app-dialog").close();
}

$("app-close").addEventListener("click", () => $("app-dialog").close());

// 產生同意書等工具跑完後，自動更新清單
window.onJobEnd = () => { if (appsLoaded) loadApps(); };

showView();
