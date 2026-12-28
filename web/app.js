"use strict";

// ---- helpers ---------------------------------------------------------------

const $ = (id) => document.getElementById(id);
const CHAT_STATES = {
  idle: "Ожидание",
  searching: "Ищем собеседника",
  connected: "В чате",
  ended: "Собеседник ушёл",
};
const ACCOUNT_STATES = {
  no_credentials: "Не подключён",
  idle: "Не подключён",
  code_sent: "Ждём код из Telegram",
  need_password: "Нужен пароль 2FA",
  authorized: "Подключён",
};

let token = localStorage.getItem("ui_pw") || "";
let status = null;
let accountState = null;
let lastSeq = 0;
let polling = null;
let convKey = "";
let approvalShown = null;
let settingsDirty = new Set();
const logItems = [];

function toast(text, isError = false) {
  const el = $("toast");
  el.textContent = text;
  el.classList.toggle("err", isError);
  el.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => (el.hidden = true), 3500);
}

function detailText(data, fallback) {
  const d = data && data.detail;
  if (typeof d === "string") return d;
  if (Array.isArray(d)) return d.map((x) => x.msg || JSON.stringify(x)).join("; ");
  return fallback;
}

async function api(path, opts = {}) {
  const headers = {};
  let body;
  if (opts.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(opts.body);
  }
  if (token) headers["Authorization"] = "Bearer " + token;
  const res = await fetch("api/" + path, { method: opts.method || "GET", headers, body });
  let data = null;
  try { data = await res.json(); } catch (_) { /* empty body */ }
  if (res.status === 401) {
    showLogin("Неверный пароль или пароль не задан.");
    throw new Error("Нужен пароль");
  }
  if (!res.ok) throw new Error(detailText(data, "Ошибка " + res.status));
  return data;
}

function timeOf(ts) {
  const d = ts ? new Date(ts * 1000) : new Date();
  return d.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
}

// ---- login ------------------------------------------------------------------

function showLogin(msg) {
  stopPolling();
  $("login").hidden = false;
  $("login-pw").focus();
  if (msg) {
    $("login-err").textContent = msg;
    $("login-err").hidden = false;
  }
}

$("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  token = $("login-pw").value;
  try {
    await api("state");
    localStorage.setItem("ui_pw", token);
    $("login").hidden = true;
    $("login-err").hidden = true;
    startPolling();
  } catch (_) {
    token = "";
    localStorage.removeItem("ui_pw");
    $("login-err").textContent = "Неверный пароль.";
    $("login-err").hidden = false;
  }
});

// ---- tabs -------------------------------------------------------------------

document.querySelectorAll(".tabs button").forEach((btn) => {
  btn.addEventListener("click", () => openTab(btn.dataset.tab));
});

function openTab(name) {
  document.querySelectorAll(".tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  document.querySelectorAll(".tab").forEach((s) => s.classList.toggle("active", s.id === "tab-" + name));
  if (name === "account") refreshAccount(true);
  if (name === "settings") loadSettings();
  if (name === "chat") loadConversation(true);
}

// ---- status & polling ---------------------------------------------------------

function startPolling() {
  stopPolling();
  pollOnce();
  polling = setInterval(pollOnce, 1500);
}

function stopPolling() {
  if (polling) clearInterval(polling);
  polling = null;
}

async function pollOnce() {
  try {
    const data = await api("state?since=" + lastSeq);
    lastSeq = data.status.last_seq || lastSeq;
    renderStatus(data.status);
    let refreshChat = false;
    for (const ev of data.events) {
      if (ev.kind === "log") {
        logItems.unshift({ ts: ev.ts, level: ev.level, text: ev.text });
        if (logItems.length > 150) logItems.pop();
        renderLog();
      } else if (ev.kind === "chat" || ev.kind === "state") {
        refreshChat = true;
      }
    }
    if (refreshChat) loadConversation();
  } catch (_) {
    /* 401 handled in api(); other errors are retried on next tick */
  }
}

function renderStatus(s) {
  status = s;
  accountState = s.account;
  renderAccountHeader();
  renderAccountTab();

  $("target").textContent = s.target || "anonrubot";
  $("kv-model").textContent = s.model || "—";

  const a = s.agent;
  const missing = s.missing || [];
  $("missing").hidden = missing.length === 0;
  $("missing").textContent = missing.length ? "Не хватает: " + missing.join(", ") + ". Заполни во вкладке «Аккаунт» или «Настройки»." : "";

  const toggle = $("btn-toggle");
  toggle.textContent = a.running ? "Остановить" : "Запустить";
  toggle.classList.toggle("primary", !a.running);
  toggle.classList.toggle("danger", a.running);

  if (!a.running) {
    $("chat-title").textContent = "Агент выключен";
    $("chat-sub").textContent = missing.length ? "Сначала заполни недостающие данные." : "Нажми «Запустить», и агент найдёт собеседника.";
  } else {
    $("chat-title").textContent = CHAT_STATES[a.chat_state] || "Работает";
    $("chat-sub").textContent = a.busy ? a.busy : "Агент работает.";
  }

  $("kv-state").textContent = CHAT_STATES[a.chat_state] || "—";
  $("kv-interests").textContent = a.interests || "—";
  $("kv-replies").textContent = `${a.my_replies} из ${a.max_replies}`;

  renderApproval(a.approval || "");
}

function renderAccountHeader() {
  const acc = accountState || {};
  const dot = $("acc-dot");
  dot.className = "dot";
  let text = ACCOUNT_STATES[acc.state] || "Не подключён";
  if (acc.state === "authorized") {
    dot.classList.add("ok");
    const name = acc.me ? (acc.me.name || acc.me.username || acc.me.phone) : "";
    text = name ? "Подключён · " + name : "Подключён";
  } else if (acc.state === "code_sent" || acc.state === "need_password") {
    dot.classList.add("warn");
  }
  $("acc-text").textContent = text;
}

function renderApproval(text) {
  const box = $("approval");
  if (!text) {
    box.hidden = true;
    approvalShown = null;
    return;
  }
  box.hidden = false;
  if (approvalShown !== text) {
    $("approval-text").value = text;
    approvalShown = text;
  }
}

function renderLog() {
  const ul = $("log");
  ul.innerHTML = "";
  for (const it of logItems) {
    const li = document.createElement("li");
    const t = document.createElement("span");
    t.className = "lt";
    t.textContent = timeOf(it.ts);
    const txt = document.createElement("span");
    txt.className = it.level === "warn" || it.level === "error" ? it.level : "";
    txt.textContent = it.text;
    li.append(t, txt);
    ul.append(li);
  }
}

// ---- conversation ---------------------------------------------------------------

async function loadConversation(force = false) {
  let data;
  try {
    data = await api("conversation");
  } catch (_) {
    return;
  }
  const msgs = data.messages || [];
  const key = msgs.length + ":" + (msgs.length ? msgs[msgs.length - 1].seq : 0);
  if (!force && key === convKey) return;
  convKey = key;

  const box = $("messages");
  const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
  box.innerHTML = "";
  if (!msgs.length) {
    const p = document.createElement("p");
    p.className = "empty";
    p.textContent = "Пока нет сообщений.";
    box.append(p);
  }
  for (const m of msgs) {
    const div = document.createElement("div");
    div.className = "msg " + (m.role === "me" ? "me" : "partner");
    div.textContent = m.text;
    const t = document.createElement("span");
    t.className = "t";
    t.textContent = timeOf(m.ts);
    div.append(t);
    box.append(div);
  }
  if (nearBottom || force) box.scrollTop = box.scrollHeight;
}

$("btn-toggle").addEventListener("click", () => {
  const running = status && status.agent.running;
  runAction(running ? "agent/stop" : "agent/start", {}, running ? "Агент остановлен." : "Агент запущен.");
});
$("btn-new").addEventListener("click", () => runAction("agent/new-partner", {}, "Ищем нового собеседника."));
$("btn-reply").addEventListener("click", () => runAction("agent/reply", {}, "Готовлю ответ…"));
$("btn-reset").addEventListener("click", () => {
  if (confirm("Очистить историю диалога в панели и памяти агента?")) {
    runAction("agent/reset", {}, "История очищена.");
  }
});
$("ap-ok").addEventListener("click", () =>
  runAction("agent/approval", { action: "approve", text: $("approval-text").value }, "Отправлено.")
);
$("ap-cancel").addEventListener("click", () =>
  runAction("agent/approval", { action: "cancel" }, "Ответ отменён.")
);
$("send-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const input = $("send-text");
  const text = input.value.trim();
  if (!text) return;
  runAction("agent/send", { text }, "Отправлено.").then((ok) => {
    if (ok) input.value = "";
  });
});

async function runAction(path, body, okText) {
  try {
    const method = "POST";
    const data = await api(path, { method, body: Object.keys(body).length ? body : undefined });
    if (data && data.agent) renderStatus(data);
    await pollOnce();
    loadConversation(true);
    if (okText) toast(okText);
    return true;
  } catch (e) {
    if (e.message !== "Нужен пароль") toast(e.message, true);
    return false;
  }
}

// ---- account ------------------------------------------------------------------

function renderAccountTab() {
  const acc = accountState || {};
  const st = acc.state || "no_credentials";
  const connected = st === "authorized";
  $("acc-connected").hidden = !connected;
  $("acc-step-creds").hidden = connected || st === "code_sent" || st === "need_password";
  $("acc-step-code").hidden = st !== "code_sent";
  $("acc-step-2fa").hidden = st !== "need_password";

  if (connected && acc.me) {
    const parts = [acc.me.name, acc.me.username ? "@" + acc.me.username : "", acc.me.phone ? "+" + acc.me.phone.replace(/^\+/, "") : ""];
    $("acc-me").textContent = parts.filter(Boolean).join(" · ");
  }
  if (!$("acc-phone").value && acc.phone) $("acc-phone").value = acc.phone;
}

async function refreshAccount(force) {
  if (!force) return;
  try {
    const acc = await api("account?refresh=1");
    accountState = acc;
    renderAccountHeader();
    renderAccountTab();
    if (acc.error) toast(acc.error, true);
  } catch (_) { /* shown on next poll */ }
}

async function saveAccountFields() {
  const patch = {
    telegram_api_id: $("acc-api-id").value.trim(),
    telegram_phone: $("acc-phone").value.trim(),
  };
  const hash = $("acc-api-hash").value.trim();
  if (hash) patch.telegram_api_hash = hash;
  await api("settings", { method: "PUT", body: patch });
}

$("btn-request-code").addEventListener("click", async () => {
  try {
    await saveAccountFields();
    $("acc-api-hash").value = "";
    accountState = await api("account/request-code", { method: "POST" });
    renderAccountHeader();
    renderAccountTab();
    toast("Код отправлен в Telegram.");
  } catch (e) {
    if (e.message !== "Нужен пароль") toast(e.message, true);
  }
});

$("btn-resend").addEventListener("click", async () => {
  try {
    accountState = await api("account/request-code", { method: "POST" });
    renderAccountTab();
    toast("Код отправлен ещё раз.");
  } catch (e) {
    if (e.message !== "Нужен пароль") toast(e.message, true);
  }
});

$("btn-sign-in").addEventListener("click", async () => {
  try {
    accountState = await api("account/sign-in", { method: "POST", body: { code: $("acc-code").value.trim() } });
    $("acc-code").value = "";
    renderAccountHeader();
    renderAccountTab();
    toast("Готово.");
  } catch (e) {
    if (e.message !== "Нужен пароль") toast(e.message, true);
  }
});

$("btn-password").addEventListener("click", async () => {
  try {
    accountState = await api("account/password", { method: "POST", body: { password: $("acc-password").value } });
    $("acc-password").value = "";
    renderAccountHeader();
    renderAccountTab();
    toast("Аккаунт подключён.");
  } catch (e) {
    if (e.message !== "Нужен пароль") toast(e.message, true);
  }
});

$("btn-logout").addEventListener("click", async () => {
  if (!confirm("Отключить аккаунт и удалить сессию? Агент остановится.")) return;
  try {
    accountState = await api("account/logout", { method: "POST" });
    renderAccountHeader();
    renderAccountTab();
    toast("Аккаунт отключён.");
  } catch (e) {
    if (e.message !== "Нужен пароль") toast(e.message, true);
  }
});

// ---- settings -----------------------------------------------------------------

async function loadSettings() {
  let s;
  try {
    s = await api("settings");
  } catch (_) {
    return;
  }
  settingsDirty = new Set();
  $("settings-msg").textContent = "";
  document.querySelectorAll("#settings-form [name]").forEach((el) => {
    const v = s[el.name];
    if (el.type === "checkbox") el.checked = !!v;
    else el.value = v === undefined || v === null ? "" : String(v);
    if (el.dataset.secret) el.value = "";
    if (el.dataset.secret && v) el.placeholder = "сохранён: " + v;
  });
}

$("settings-form").addEventListener("input", (e) => {
  if (e.target.name) settingsDirty.add(e.target.name);
});
$("settings-form").addEventListener("change", (e) => {
  if (e.target.name) settingsDirty.add(e.target.name);
});

$("settings-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const patch = {};
  document.querySelectorAll("#settings-form [name]").forEach((el) => {
    if (!settingsDirty.has(el.name)) return;
    if (el.dataset.secret && !el.value.trim()) return;
    const type = el.dataset.type;
    if (type === "bool") patch[el.name] = el.checked;
    else if (type === "int") patch[el.name] = parseInt(el.value, 10) || 0;
    else patch[el.name] = el.value.trim();
  });
  if (!Object.keys(patch).length) {
    $("settings-msg").textContent = "Нечего сохранять.";
    return;
  }
  try {
    await api("settings", { method: "PUT", body: patch });
    settingsDirty = new Set();
    $("settings-msg").textContent = "Сохранено.";
    toast("Настройки сохранены.");
    loadSettings();
    pollOnce();
  } catch (err) {
    if (err.message !== "Нужен пароль") toast(err.message, true);
  }
});

// ---- start ----------------------------------------------------------------------

(async function init() {
  try {
    const ping = await fetch("api/ping");
    const info = await ping.json();
    if (info.auth_required && !token) {
      showLogin();
      return;
    }
    if (info.auth_required) {
      try {
        await api("state");
      } catch (_) {
        return; // showLogin already called
      }
    }
    startPolling();
  } catch (_) {
    toast("Нет связи с сервером. Проверь, что python src\\main.py запущен.", true);
    setTimeout(init, 3000);
  }
})();
