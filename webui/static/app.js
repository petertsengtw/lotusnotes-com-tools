// 工具網頁前端（sdd8.md 第一階段）。選單資料來自 menu.py（/api/menu），
// 執行一項工具後用 Server-Sent Events 即時接收輸出，可在下方輸入框回答工具的提問。

const HEADERS = { "Content-Type": "application/json", "X-Requested-With": "autowork-webui" };

const $ = (id) => document.getElementById(id);
let groups = [];
let activeJob = null;      // 正在顯示的 job（info 物件）
let received = 0;          // 已收到幾段輸出，斷線重連時從這裡接續
let eventSource = null;
let showAdvanced = new Set();

async function api(path, body) {
  const res = await fetch(path, body === undefined ? {} : { method: "POST", headers: HEADERS, body: JSON.stringify(body) });
  let data = null;
  try { data = await res.json(); } catch (e) { /* 非 JSON 回應 */ }
  if (!res.ok || !data || data.ok === false) {
    throw new Error((data && data.error) || `HTTP ${res.status}`);
  }
  return data;
}

function toast(text) {
  const el = $("toast");
  el.textContent = text;
  el.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { el.hidden = true; }, 3500);
}

// ---------- 選單 ----------

function matches(item, keyword) {
  if (!keyword) return true;
  return (item.title + " " + item.desc).toLowerCase().includes(keyword);
}

function renderMenu() {
  const keyword = $("search").value.trim().toLowerCase();
  const main = $("menu");
  main.innerHTML = "";
  let shown = 0;

  // 個人工具放最後
  const ordered = [...groups.filter((g) => !g.personal), ...groups.filter((g) => g.personal)];
  for (const group of ordered) {
    const advancedCount = group.items.filter((i) => i.advanced).length;
    const expanded = keyword || showAdvanced.has(group.name);
    const items = group.items.filter((i) => matches(i, keyword) && (expanded || !i.advanced));
    if (!items.length && keyword) continue;

    const section = document.createElement("section");
    section.className = "group";
    const head = document.createElement("div");
    head.className = "group-head";
    const h = document.createElement("h2");
    h.textContent = group.name;
    head.appendChild(h);
    if (group.personal) {
      const tag = document.createElement("span");
      tag.className = "tag personal";
      tag.textContent = "個人工具・不移交";
      head.appendChild(tag);
    }
    if (advancedCount && !keyword) {
      const toggle = document.createElement("button");
      toggle.type = "button";
      toggle.className = "toggle-advanced";
      toggle.textContent = expanded ? "收合進階項目" : `顯示進階項目（${advancedCount}）`;
      toggle.addEventListener("click", () => {
        expanded ? showAdvanced.delete(group.name) : showAdvanced.add(group.name);
        renderMenu();
      });
      head.appendChild(toggle);
    }
    section.appendChild(head);
    if (group.page === "apps" && !keyword) {
      const link = document.createElement("a");
      link.className = "page-link";
      link.href = "#apps";
      link.innerHTML = "<b>開啟特約商店申請後台 →</b><span>審核、產生同意書、標記完成都在這裡：列出所有申請，點一筆就看到下一步要做什麼</span>";
      section.appendChild(link);
    }

    const cards = document.createElement("div");
    cards.className = "cards";
    for (const item of items) {
      cards.appendChild(renderCard(item));
      shown += 1;
    }
    section.appendChild(cards);
    main.appendChild(section);
  }

  if (!shown) {
    const p = document.createElement("p");
    p.className = "empty";
    p.textContent = keyword ? `找不到符合「${keyword}」的工具` : "選單是空的";
    main.appendChild(p);
  }
  updateBusyState();
}

function renderCard(item) {
  const card = document.createElement("button");
  card.type = "button";
  card.className = "card" + (item.advanced ? " advanced" : "");
  card.dataset.id = item.id;

  const title = document.createElement("span");
  title.className = "title";
  title.textContent = item.title;
  const desc = document.createElement("span");
  desc.className = "desc";
  desc.textContent = item.desc;
  card.append(title, desc);

  const badges = document.createElement("span");
  badges.className = "badges";
  if (item.prompts.length) badges.appendChild(badge("需要輸入資料"));
  if (item.confirm) badges.appendChild(badge("會變更資料", true));
  if (item.advanced) badges.appendChild(badge("進階"));
  if (badges.childElementCount) card.appendChild(badges);

  card.addEventListener("click", () => openRunDialog(item));
  return card;
}

function badge(text, warn) {
  const b = document.createElement("span");
  b.className = "badge" + (warn ? " warn" : "");
  b.textContent = text;
  return b;
}

function updateBusyState() {
  const busy = activeJob && !activeJob.done;
  document.querySelectorAll(".card").forEach((c) => { c.disabled = !!busy; });
}

// ---------- 執行前確認 ----------

let dialogItem = null;

function openRunDialog(item) {
  dialogItem = item;
  $("run-title").textContent = item.title;
  $("run-desc").textContent = item.desc;
  $("run-confirm").hidden = !item.confirm;
  $("run-confirm").textContent = item.confirm ? `注意：${item.confirm.replace(/\n\s+/g, "\n")}` : "";
  $("run-error").hidden = true;

  const fields = $("run-fields");
  fields.innerHTML = "";
  item.prompts.forEach((label, i) => {
    const wrap = document.createElement("div");
    wrap.className = "field";
    const l = document.createElement("label");
    l.htmlFor = `prompt-${i}`;
    l.textContent = label;
    const input = document.createElement("input");
    input.id = `prompt-${i}`;
    input.required = true;
    input.autocomplete = "off";
    wrap.append(l, input);
    fields.appendChild(wrap);
  });
  $("run-submit").textContent = item.confirm ? "確定執行" : "執行";
  $("run-dialog").showModal();
  const first = fields.querySelector("input");
  (first || $("run-submit")).focus();
}

$("run-cancel").addEventListener("click", () => $("run-dialog").close());

$("run-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const values = [...$("run-fields").querySelectorAll("input")].map((i) => i.value.trim());
  $("run-submit").disabled = true;
  try {
    const data = await api("/api/run", { id: dialogItem.id, values });
    $("run-dialog").close();
    attachJob(data.job);
  } catch (err) {
    $("run-error").textContent = err.message;
    $("run-error").hidden = false;
  } finally {
    $("run-submit").disabled = false;
  }
});

// ---------- 執行中 ----------

function attachJob(job) {
  activeJob = job;
  received = 0;
  $("job-output").textContent = "";
  $("job-title").textContent = job.title;
  $("job-command").textContent = job.command;
  setJobState(job);
  $("job-panel").hidden = false;
  document.body.classList.add("panel-open");
  updateBusyState();
  connectStream();
  $("job-input").focus();
}

function setJobState(job) {
  const state = $("job-state");
  state.className = "job-state";
  if (!job.done) {
    state.textContent = "執行中…";
  } else if (job.stopped) {
    state.textContent = "已中止";
    state.classList.add("fail");
  } else if (job.returncode === 0) {
    state.textContent = "完成";
    state.classList.add("ok");
  } else {
    state.textContent = `執行失敗（exit code ${job.returncode}）`;
    state.classList.add("fail");
  }
  $("job-stop").hidden = job.done;
  $("job-close").hidden = !job.done;
  $("job-input-form").hidden = job.done;
}

function appendOutput(text) {
  const out = $("job-output");
  const nearBottom = out.scrollHeight - out.scrollTop - out.clientHeight < 40;
  out.textContent += text.replace(/\r\n/g, "\n");
  if (nearBottom) out.scrollTop = out.scrollHeight;
}

function connectStream() {
  if (eventSource) eventSource.close();
  const job = activeJob;
  eventSource = new EventSource(`/api/jobs/${job.id}/stream?from=${received}`);
  eventSource.addEventListener("out", (e) => {
    received += 1;
    appendOutput(JSON.parse(e.data).text);
  });
  eventSource.addEventListener("end", (e) => {
    eventSource.close();
    eventSource = null;
    activeJob = JSON.parse(e.data);
    setJobState(activeJob);
    updateBusyState();
    if (typeof window.onJobEnd === "function") window.onJobEnd(activeJob);
  });
  // 連線中斷（例如電腦休眠）時，自己從 received 接續，避免 EventSource 自動重連從頭重送
  eventSource.onerror = () => {
    if (!eventSource) return;
    eventSource.close();
    eventSource = null;
    if (activeJob === job && !job.done) setTimeout(() => activeJob === job && connectStream(), 2000);
  };
}

$("job-input-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = $("job-input");
  try {
    await api(`/api/jobs/${activeJob.id}/input`, { text: input.value });
    input.value = "";
  } catch (err) {
    toast(`送出失敗：${err.message}`);
  }
});

$("job-stop").addEventListener("click", async () => {
  if (!confirm(`確定要中止「${activeJob.title}」嗎？`)) return;
  try {
    await api(`/api/jobs/${activeJob.id}/stop`, {});
  } catch (err) {
    toast(`中止失敗：${err.message}`);
  }
});

$("job-close").addEventListener("click", () => {
  $("job-panel").hidden = true;
  document.body.classList.remove("panel-open");
  activeJob = null;
  updateBusyState();
});

// ---------- 其他 ----------

$("search").addEventListener("input", renderMenu);

$("shutdown-btn").addEventListener("click", async () => {
  if (!confirm("關閉工具網頁？之後要用時再點一次桌面捷徑即可。")) return;
  try {
    await api("/api/shutdown", {});
    document.body.innerHTML = '<main><p class="empty">工具網頁已關閉，可以關掉這個分頁。要再使用時，點桌面的「自動化工具」捷徑。</p></main>';
  } catch (err) {
    toast(err.message);
  }
});

async function init() {
  try {
    groups = (await api("/api/menu")).groups;
    renderMenu();
    const status = await api("/api/status");
    if (status.job) attachJob(status.job);  // 重新整理頁面時接回執行中的工具
  } catch (err) {
    $("menu").innerHTML = "";
    const p = document.createElement("p");
    p.className = "empty";
    p.textContent = `無法連到工具網頁伺服器（${err.message}）。請重新點桌面捷徑。`;
    $("menu").appendChild(p);
  }
}

init();
