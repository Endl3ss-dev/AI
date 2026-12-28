/* Telegram AI Autopilot — control panel.
 * Plain JS, no build step. All server calls go through api() with RELATIVE
 * URLs ("api/..."), so the page works behind any proxy or preview host.
 */
(() => {
  'use strict';

  // ---------- tiny helpers ------------------------------------------------
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const RING_LEN = 2 * Math.PI * 52;

  const STATE_LABEL = {
    idle: 'ожидание',
    searching: 'ищем собеседника',
    connected: 'в чате',
    ended: 'собеседник ушёл',
  };

  const SETTINGS_SCHEMA = [
    {
      title: 'Telegram', sub: 'Аккаунт и целевой бот', icon: 'i-user',
      fields: [
        { k: 'telegram_api_id', label: 'API ID', type: 'text', hint: 'my.telegram.org/apps' },
        { k: 'telegram_api_hash', label: 'API Hash', type: 'password', hint: 'хранится локально' },
        { k: 'telegram_phone', label: 'Телефон', type: 'text', placeholder: '+77001234567' },
        { k: 'target_bot_username', label: 'Бот-собеседник', type: 'text', placeholder: 'anonrubot', prefix: '@' },
      ],
    },
    {
      title: 'GLM · OpenRouter', sub: 'Мозг агента', icon: 'i-sparkle',
      fields: [
        { k: 'openai_api_key', label: 'API ключ', type: 'password', hint: 'sk-or-v1-…' },
        { k: 'openai_model', label: 'Модель', type: 'text' },
        { k: 'openai_base_url', label: 'Base URL', type: 'text' },
        { k: 'max_response_tokens', label: 'Токены ответа GLM', type: 'number', min: 100, max: 4000, hint: 'рассуждения тоже считаются' },
      ],
    },
    {
      title: 'Поведение', sub: 'Когда и сколько отвечать', icon: 'i-bolt',
      fields: [
        { k: 'auto_reply', label: 'Отвечать автоматически', type: 'switch', hint: 'выкл — ответ по кнопке «Ответить»' },
        { k: 'manual_approval', label: 'Подтверждать каждый ответ', type: 'switch', hint: 'текст покажется до отправки' },
        { k: 'max_autonomous_replies', label: 'Лимит ответов в диалоге', type: 'number', min: 1, max: 200 },
        { k: 'chat_reply_max_chars', label: 'Макс. длина сообщения', type: 'number', min: 40, max: 500, hint: 'символов, коротко как человек' },
        { k: 'history_limit', label: 'История в контексте', type: 'number', min: 4, max: 200, hint: 'последних сообщений' },
      ],
    },
    {
      title: 'Персона и цель', sub: 'Как агент себя ведёт', icon: 'i-bot', wide: true,
      fields: [
        { k: 'goal', label: 'Цель и стиль общения', type: 'textarea', hint: 'GLM придумывает фразы сам, опираясь на это описание' },
      ],
    },
  ];

  const S = {
    view: 'chat',
    status: null,
    lastSeq: null,
    conv: null,
    seen: new Set(),
    token: sessionStorage.getItem('uiToken') || '',
    account: null,
    approvalShown: '',
    logCount: 0,
    polling: false,
    settingsBase: null,
    settingsLoaded: false,
  };

  function icon(id) {
    return `<svg aria-hidden="true"><use href="#${id}"/></svg>`;
  }

  function fmtTime(ts) {
    const d = ts ? new Date(ts * 1000) : new Date();
    return d.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
  }

  function fmtUptime(startedAt) {
    if (!startedAt) return '—';
    let sec = Math.max(0, Math.floor(Date.now() / 1000 - startedAt));
    const h = Math.floor(sec / 3600);
    const m = Math.floor((sec % 3600) / 60);
    const s = sec % 60;
    const pad = (n) => String(n).padStart(2, '0');
    return h ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
  }

  function toast(text, kind = 'info') {
    const el = document.createElement('div');
    el.className = `toast ${kind}`;
    el.textContent = text;
    $('#toasts').appendChild(el);
    setTimeout(() => el.classList.add('out'), 3800);
    setTimeout(() => el.remove(), 4300);
  }

  async function withBusy(btn, fn) {
    if (btn) { btn.classList.add('loading'); btn.disabled = true; }
    try {
      return await fn();
    } catch (err) {
      toast(err.message || String(err), 'error');
      return undefined;
    } finally {
      if (btn) { btn.classList.remove('loading'); btn.disabled = false; }
    }
  }

  // ---------- API -----------------------------------------------------------
  async function api(path, opts = {}) {
    const headers = {};
    const hasBody = opts.body !== undefined;
    if (hasBody) headers['Content-Type'] = 'application/json';
    if (S.token) headers.Authorization = `Bearer ${S.token}`;
    let res;
    try {
      res = await fetch(`api/${path}`, {
        method: opts.method || (hasBody ? 'POST' : 'GET'),
        headers,
        body: hasBody ? JSON.stringify(opts.body) : undefined,
        cache: 'no-store',
      });
    } catch (_) {
      throw new Error('Нет связи с сервером. Проверь, что он запущен.');
    }
    if (res.status === 401) {
      showLock(true);
      throw new Error('Нужен пароль UI.');
    }
    let data = null;
    try { data = await res.json(); } catch (_) { /* empty body */ }
    if (!res.ok) {
      let msg = (data && data.detail) || `Ошибка ${res.status}`;
      if (Array.isArray(msg)) msg = msg.map((m) => m.msg).join('; ');
      throw new Error(msg);
    }
    return data;
  }

  // ---------- views ---------------------------------------------------------
  const VIEW_TITLES = {
    chat: ['Диалог', 'Агент пишет от твоего имени в анонимном чате'],
    account: ['Аккаунт', 'Подключение твоего Telegram по MTProto'],
    settings: ['Настройки', 'Модель, поведение и персона агента'],
  };

  function setView(name) {
    S.view = name;
    $$('.view').forEach((v) => v.classList.toggle('active', v.id === `view-${name}`));
    $$('[data-view]').forEach((b) => b.classList.toggle('active', b.dataset.view === name));
    $('#pageTitle').textContent = VIEW_TITLES[name][0];
    $('#pageSub').textContent = VIEW_TITLES[name][1];
    if (name === 'account') loadAccount(true);
    if (name === 'settings' && !S.settingsLoaded) loadSettings();
  }

  // ---------- lock screen --------------------------------------------------
  function showLock(show) {
    $('#lock').hidden = !show;
    $('#app').hidden = show;
    if (show) setTimeout(() => $('#lockInput').focus(), 50);
  }

  // ---------- chat ----------------------------------------------------------
  function emptyState() {
    const d = document.createElement('div');
    d.className = 'empty';
    d.innerHTML = `
      <div class="empty-ico"><svg viewBox="0 0 24 24"><use href="#i-chat"/></svg></div>
      <h4>Пока тихо</h4>
      <p>Запусти агента. Он отправит /search, найдёт собеседника в чате и начнёт короткий живой разговор.</p>`;
    return d;
  }

  function addBubble(role, text, ts, key, animate = true) {
    const box = $('#messages');
    if (key) {
      if (S.seen.has(key)) return;
      S.seen.add(key);
    }
    const empty = box.querySelector('.empty');
    if (empty) empty.remove();

    const wrap = document.createElement('div');
    wrap.className = `msg ${role === 'me' ? 'me' : 'partner'}${animate ? ' in' : ''}`;
    const bubble = document.createElement('div');
    bubble.className = 'bubble';
    bubble.textContent = text;
    const meta = document.createElement('div');
    meta.className = 'meta';
    meta.textContent = `${role === 'me' ? 'Ты' : 'Собеседник'} · ${fmtTime(ts)}`;
    wrap.append(bubble, meta);
    box.appendChild(wrap);
    box.scrollTop = box.scrollHeight;
  }

  async function loadConversation() {
    const data = await api('conversation');
    S.conv = data.conv;
    S.seen = new Set();
    const box = $('#messages');
    box.innerHTML = '';
    if (!data.messages.length) {
      box.appendChild(emptyState());
    } else {
      for (const m of data.messages) {
        addBubble(m.role, m.text, m.ts, `${data.conv}:${m.seq}`, false);
      }
    }
    box.scrollTop = box.scrollHeight;
  }

  function pushLog(ev) {
    const log = $('#log');
    const empty = log.querySelector('.log-empty');
    if (empty) empty.remove();
    const line = document.createElement('div');
    line.className = `log-line ${ev.level || 'info'}`;
    const t = document.createElement('time');
    t.textContent = fmtTime(ev.ts);
    const s = document.createElement('span');
    s.textContent = ev.text;
    line.append(t, s);
    log.appendChild(line);
    S.logCount += 1;
    while (log.children.length > 150) log.firstChild.remove();
    log.scrollTop = log.scrollHeight;
  }

  function handleEvent(ev) {
    if (ev.kind === 'chat') {
      if (ev.conv !== S.conv) return; // the conversation reload will include it
      addBubble(ev.role, ev.text, ev.ts, `${ev.conv}:${ev.seq}`, true);
    } else if (ev.kind === 'log') {
      pushLog(ev);
      if (ev.level === 'error') toast(ev.text, 'error');
      else if (ev.level === 'warn') toast(ev.text, 'warn');
    }
  }

  // ---------- status rendering ----------------------------------------------
  function renderStatus(s) {
    S.status = s;
    const a = s.agent;
    const acc = s.account;
    const authorized = acc.state === 'authorized';

    // topbar pill
    let pillText;
    let pillCls = '';
    if (a.running) {
      pillText = STATE_LABEL[a.chat_state] || a.chat_state;
      pillCls = a.chat_state === 'connected' ? 'on live' : a.chat_state === 'searching' ? 'on search' : 'on';
    } else if (!authorized) {
      pillText = 'Аккаунт не подключён';
      pillCls = 'warn';
    } else {
      pillText = 'Выключен';
    }
    $('#pill').className = `pill ${pillCls}`.trim();
    $('#pillText').textContent = pillText;

    // power button
    $('#btnPower').classList.toggle('on', a.running);
    $('#powerTitle').textContent = a.running ? 'Агент работает' : 'Агент выключен';
    $('#powerSub').textContent = a.running
      ? (a.approval ? 'Ждёт твоего подтверждения' : a.auto_reply ? 'Отвечает сам' : 'Отвечает по кнопке')
      : authorized ? 'Нажми, чтобы запустить' : 'Сначала подключи аккаунт';
    $('#btnPower').disabled = !authorized && !a.running;

    // chat header
    $('#chatTitle').textContent = `@${s.target || 'не выбран'}`;
    $('#avatar').textContent = (s.target || '?').charAt(0).toUpperCase();
    const chip = $('#chipState');
    chip.textContent = STATE_LABEL[a.chat_state] || a.chat_state;
    chip.dataset.state = a.chat_state;
    const chipI = $('#chipInterests');
    chipI.hidden = !a.interests;
    chipI.textContent = a.interests ? `интересы: ${a.interests}` : '';

    $('#btnNew').disabled = !a.running;
    $('#btnReply').disabled = !(a.running && a.chat_state === 'connected' && !a.auto_reply);
    $('#btnReply').title = a.auto_reply
      ? 'Авто-ответ включён в настройках'
      : 'Ответить на последнее сообщение собеседника';
    $('#btnSend').disabled = !authorized;

    // stats
    const max = Math.max(1, a.max_replies || 1);
    const n = a.my_replies || 0;
    $('#ringNum').textContent = String(n);
    $('#ringMax').textContent = `из ${max}`;
    $('#ringBar').style.strokeDashoffset = String(RING_LEN * (1 - Math.min(1, n / max)));
    $('#statReplies').textContent = String(n);
    $('#statConvs').textContent = String(a.conv_count || 0);
    $('#statModel').textContent = s.model || '—';
    $('#statModel').title = s.model || '';

    // typing
    const typing = $('#typing');
    typing.hidden = !a.busy;
    $('#typingText').textContent = a.busy === 'thinking' ? 'GLM думает…' : 'печатает…';

    // approval card
    const card = $('#approval');
    if (a.approval) {
      card.hidden = false;
      if (S.approvalShown !== a.approval) {
        $('#approvalText').value = a.approval;
        S.approvalShown = a.approval;
      }
    } else {
      card.hidden = true;
      S.approvalShown = '';
    }

    renderBanner(s, authorized);
    renderMiniAccount(acc);
    $('#badgeAccount').hidden = authorized;
  }

  function renderBanner(s, authorized) {
    const banner = $('#banner');
    if (!authorized) {
      $('#bannerText').textContent = 'Подключи свой аккаунт Telegram, чтобы запустить агента.';
      $('#bannerBtn').textContent = 'Подключить';
      $('#bannerBtn').dataset.go = 'account';
      banner.hidden = false;
    } else if (s.missing && s.missing.length) {
      $('#bannerText').textContent = `Не заполнено: ${s.missing.join(', ')}.`;
      $('#bannerBtn').textContent = 'Настройки';
      $('#bannerBtn').dataset.go = 'settings';
      banner.hidden = false;
    } else {
      banner.hidden = true;
    }
  }

  function renderMiniAccount(acc) {
    const me = acc.me;
    if (acc.state === 'authorized' && me) {
      $('#miniAvatar').textContent = (me.name || me.username || '?').charAt(0).toUpperCase();
      $('#miniName').textContent = me.name || 'Аккаунт';
      $('#miniSub').textContent = me.username ? `@${me.username}` : (me.phone ? `+${me.phone}` : 'подключён');
    } else {
      $('#miniAvatar').textContent = '?';
      $('#miniName').textContent = 'Не подключён';
      $('#miniSub').textContent = acc.state === 'no_credentials' ? 'Добавь API-ключи' : 'Подключи аккаунт';
    }
  }

  // ---------- polling ---------------------------------------------------------
  async function tick() {
    if (document.hidden || !S.polling) return;
    try {
      const since = S.lastSeq === null ? 0 : S.lastSeq;
      const data = await api(`state?since=${since}`);
      renderStatus(data.status);
      if (S.lastSeq === null) {
        S.lastSeq = data.status.last_seq;
        await loadConversation();
        return;
      }
      if (data.status.agent.conv !== S.conv) {
        await loadConversation();
      }
      for (const ev of data.events) {
        S.lastSeq = Math.max(S.lastSeq, ev.seq);
        handleEvent(ev);
      }
    } catch (err) {
      if (!String(err.message).includes('пароль')) {
        // keep quiet about transient network blips; the next tick retries
        console.warn(err);
      }
    }
  }

  // ---------- agent actions ----------------------------------------------------
  async function agentAction(btn, path, body, okMsg) {
    return withBusy(btn, async () => {
      const status = await api(path, { method: 'POST', body });
      renderStatus(status);
      if (okMsg) toast(okMsg, 'ok');
      return status;
    });
  }

  // ---------- account wizard ---------------------------------------------------
  const PANES = ['1', '2', '3', 'ok'];

  function showPane(name) {
    PANES.forEach((p) => {
      const el = $(`[data-pane="${p}"]`);
      if (el) el.hidden = p !== name;
    });
  }

  function renderAccount(acc) {
    S.account = acc;
    const st = acc.state;
    let pane;
    if (st === 'authorized') pane = 'ok';
    else if (st === 'need_password') pane = '3';
    else if (st === 'code_sent') pane = '2';
    else if (st === 'no_credentials') pane = '1';
    else pane = '2'; // credentials saved, no code requested yet

    showPane(pane);

    // stepper
    const stepState = {
      1: st === 'no_credentials' ? 'active' : 'done',
      2: st === 'authorized' ? 'done' : st === 'code_sent' || st === 'idle' ? 'active' : st === 'need_password' ? 'done' : '',
      3: st === 'need_password' ? 'active' : st === 'authorized' ? 'done' : '',
    };
    $$('.step').forEach((el) => {
      const n = el.dataset.step;
      el.className = `step ${stepState[n] || ''}`.trim();
    });

    if (pane === '2') {
      const codeSent = st === 'code_sent';
      $('#codeField').hidden = !codeSent;
      $('#btnSignIn').hidden = !codeSent;
      $('#btnResend').hidden = !codeSent;
      $('#btnSendCode').hidden = codeSent;
      $('#codePhone').textContent = acc.phone ? `+${acc.phone.replace(/^\+/, '')}` : 'твой номер';
      $('#codeHint').innerHTML = codeSent
        ? 'Код отправлен в приложение Telegram на <b></b>. Введи его ниже.'
        : 'Отправим код входа в приложение Telegram на <b></b>.';
      $('#codeHint b').textContent = acc.phone || 'твой номер';
    }

    if (pane === 'ok' && acc.me) {
      const me = acc.me;
      $('#okAvatar').textContent = (me.name || me.username || '?').charAt(0).toUpperCase();
      $('#okName').textContent = me.name || 'Аккаунт';
      $('#okUser').textContent = me.username ? `@${me.username}` : 'без username';
      $('#okPhone').textContent = me.phone ? `+${me.phone}` : (acc.phone || '—');
      $('#okId').textContent = String(me.id);
    }

    if (pane === '1' || pane === '2') {
      const phoneInput = $('#credsForm [name="telegram_phone"]');
      if (phoneInput && acc.phone && !phoneInput.value) phoneInput.value = acc.phone;
    }
    renderMiniAccount(acc);
  }

  async function loadAccount(refresh = false) {
    $('#accLoading').hidden = !refresh;
    try {
      const acc = await api(refresh ? 'account?refresh=1' : 'account');
      renderAccount(acc);
      if (acc.error) toast(acc.error, 'error');
      if (refresh && acc.state === 'idle') {
        // credentials exist; prefill the non-secret fields
        await prefillCredentials();
      }
    } catch (err) {
      toast(err.message, 'error');
    } finally {
      $('#accLoading').hidden = true;
    }
  }

  async function prefillCredentials() {
    try {
      const s = await api('settings');
      const form = $('#credsForm');
      form.elements.telegram_api_id.value = s.telegram_api_id || '';
      form.elements.telegram_phone.value = s.telegram_phone || '';
      form.elements.telegram_api_hash.value = '';
      form.elements.telegram_api_hash.placeholder = s.telegram_api_hash ? `сохранён: ${s.telegram_api_hash}` : '32 символа';
    } catch (_) { /* not critical */ }
  }

  function bindAccount() {
    $('#credsForm').addEventListener('submit', (e) => {
      e.preventDefault();
      const btn = e.submitter || $('button[type="submit"]', e.currentTarget);
      withBusy(btn, async () => {
        const f = e.currentTarget.elements;
        const patch = {
          telegram_api_id: f.telegram_api_id.value.trim(),
          telegram_phone: f.telegram_phone.value.trim(),
        };
        // an empty hash field keeps the stored value
        if (f.telegram_api_hash.value.trim()) patch.telegram_api_hash = f.telegram_api_hash.value.trim();
        if (!/^\d+$/.test(patch.telegram_api_id)) throw new Error('API ID — это число из my.telegram.org.');
        await api('settings', { method: 'PUT', body: patch });
        S.settingsLoaded = false;
        const acc = await api('account/request-code', { method: 'POST' });
        renderAccount(acc);
        toast('Код отправлен в Telegram', 'ok');
      });
    });

    $('#btnSendCode').addEventListener('click', (e) => withBusy(e.currentTarget, async () => {
      renderAccount(await api('account/request-code', { method: 'POST' }));
      toast('Код отправлен в Telegram', 'ok');
    }));

    $('#btnResend').addEventListener('click', (e) => withBusy(e.currentTarget, async () => {
      renderAccount(await api('account/request-code', { method: 'POST' }));
      toast('Новый код отправлен', 'ok');
    }));

    $('#codeForm').addEventListener('submit', (e) => {
      e.preventDefault();
      withBusy(e.submitter, async () => {
        const code = e.currentTarget.elements.code.value.trim();
        const acc = await api('account/sign-in', { method: 'POST', body: { code } });
        renderAccount(acc);
        if (acc.state === 'authorized') {
          toast('Аккаунт подключён', 'ok');
          refreshStatusNow();
        }
      });
    });

    $('#pwForm').addEventListener('submit', (e) => {
      e.preventDefault();
      withBusy(e.submitter, async () => {
        const password = e.currentTarget.elements.password.value;
        const acc = await api('account/password', { method: 'POST', body: { password } });
        e.currentTarget.elements.password.value = '';
        renderAccount(acc);
        if (acc.state === 'authorized') {
          toast('Аккаунт подключён', 'ok');
          refreshStatusNow();
        }
      });
    });

    $('#btnLogout').addEventListener('click', (e) => {
      if (!confirm('Отключить аккаунт и удалить сессию Telegram на этом компьютере?')) return;
      withBusy(e.currentTarget, async () => {
        if (S.status && S.status.agent.running) {
          await api('agent/stop', { method: 'POST' });
        }
        renderAccount(await api('account/logout', { method: 'POST' }));
        toast('Аккаунт отключён', 'warn');
        refreshStatusNow();
      });
    });
  }

  function refreshStatusNow() {
    api('state?since=0').then((d) => renderStatus(d.status)).catch(() => {});
  }

  // ---------- settings ----------------------------------------------------------
  function buildSettingsForm(values) {
    const form = $('#settingsForm');
    form.innerHTML = '';
    for (const sec of SETTINGS_SCHEMA) {
      const card = document.createElement('section');
      card.className = `glass sec${sec.wide ? ' wide' : ''}`;
      card.innerHTML = `
        <div class="sec-head">
          <div class="pane-ico">${icon(sec.icon)}</div>
          <div><h3>${sec.title}</h3><small>${sec.sub}</small></div>
        </div>`;
      for (const f of sec.fields) {
        card.appendChild(buildField(f, values[f.k]));
      }
      form.appendChild(card);
    }
    form.addEventListener('input', markDirty);
    form.addEventListener('change', markDirty);
  }

  function buildField(f, value) {
    if (f.type === 'textarea') {
      const label = document.createElement('label');
      label.className = 'field';
      label.innerHTML = `<span>${f.label}</span>`;
      const ta = document.createElement('textarea');
      ta.name = f.k;
      ta.value = value ?? '';
      ta.rows = 5;
      label.appendChild(ta);
      if (f.hint) label.insertAdjacentHTML('beforeend', `<small>${f.hint}</small>`);
      return label;
    }
    if (f.type === 'switch') {
      const row = document.createElement('div');
      row.className = 'row';
      row.innerHTML = `
        <div class="label"><b>${f.label}</b>${f.hint ? `<small>${f.hint}</small>` : ''}</div>
        <label class="switch"><input type="checkbox" name="${f.k}" ${value ? 'checked' : ''}><span class="knob"></span></label>`;
      return row;
    }
    if (f.type === 'number') {
      const row = document.createElement('div');
      row.className = 'row';
      row.innerHTML = `
        <div class="label"><b>${f.label}</b>${f.hint ? `<small>${f.hint}</small>` : ''}</div>
        <input type="number" name="${f.k}" min="${f.min}" max="${f.max}" value="${value ?? ''}">`;
      return row;
    }
    const label = document.createElement('label');
    label.className = 'field';
    label.innerHTML = `<span>${f.label}</span>`;
    const input = document.createElement('input');
    input.type = f.type === 'password' ? 'password' : 'text';
    input.name = f.k;
    input.value = value ?? '';
    input.autocomplete = 'off';
    if (f.placeholder) input.placeholder = f.placeholder;
    if (f.prefix) {
      const wrap = document.createElement('div');
      wrap.style.position = 'relative';
      const pre = document.createElement('span');
      pre.textContent = f.prefix;
      pre.style.cssText = 'position:absolute;left:14px;top:0;bottom:0;display:flex;align-items:center;color:var(--muted);pointer-events:none;';
      input.style.paddingLeft = '30px';
      wrap.append(pre, input);
      label.appendChild(wrap);
    } else {
      label.appendChild(input);
    }
    if (f.hint) label.insertAdjacentHTML('beforeend', `<small>${f.hint}</small>`);
    return label;
  }

  function readSettingsForm() {
    const form = $('#settingsForm');
    const patch = {};
    for (const sec of SETTINGS_SCHEMA) {
      for (const f of sec.fields) {
        const el = form.elements[f.k];
        if (!el) continue;
        if (f.type === 'switch') patch[f.k] = el.checked;
        else if (f.type === 'number') patch[f.k] = Number(el.value);
        else patch[f.k] = el.value;
      }
    }
    return patch;
  }

  function markDirty() {
    const now = JSON.stringify(readSettingsForm());
    const dirty = S.settingsBase !== null && now !== S.settingsBase;
    $('#savebar').classList.toggle('dirty', dirty);
    $('#dirtyHint').textContent = dirty ? 'Есть несохранённые изменения' : 'Все изменения сохранены';
  }

  async function loadSettings() {
    try {
      const values = await api('settings');
      buildSettingsForm(values);
      S.settingsBase = JSON.stringify(readSettingsForm());
      S.settingsLoaded = true;
      markDirty();
    } catch (err) {
      toast(err.message, 'error');
    }
  }

  function bindSettings() {
    $('#settingsForm').addEventListener('submit', (e) => {
      e.preventDefault();
      withBusy($('#btnSave'), async () => {
        const patch = readSettingsForm();
        // mask-aware: unchanged secrets are sent back as masked, the server ignores them
        const res = await api('settings', { method: 'PUT', body: patch });
        S.settingsLoaded = false;
        buildSettingsForm(res.values);
        S.settingsBase = JSON.stringify(readSettingsForm());
        S.settingsLoaded = true;
        markDirty();
        renderStatus(res.status);
        toast('Настройки сохранены', 'ok');
      });
    });
  }

  // ---------- binding -------------------------------------------------------------
  function bindChat() {
    $('#btnPower').addEventListener('click', (e) => {
      const running = S.status && S.status.agent.running;
      if (running) {
        agentAction(e.currentTarget, 'agent/stop', undefined, 'Агент остановлен');
      } else {
        agentAction(e.currentTarget, 'agent/start', undefined, 'Агент запущен — ищу собеседника');
      }
    });

    $('#btnNew').addEventListener('click', (e) =>
      agentAction(e.currentTarget, 'agent/new-partner', undefined, 'Ищу нового собеседника…'));

    $('#btnReply').addEventListener('click', (e) =>
      agentAction(e.currentTarget, 'agent/reply', undefined, 'Пишу ответ…'));

    $('#btnApprove').addEventListener('click', (e) =>
      agentAction(e.currentTarget, 'agent/approval', {
        action: 'approve',
        text: $('#approvalText').value,
      }, 'Отправлено'));

    $('#btnCancel').addEventListener('click', (e) =>
      agentAction(e.currentTarget, 'agent/approval', { action: 'cancel' }, 'Ответ отменён'));

    const composer = $('#composer');
    const text = $('#composerText');
    composer.addEventListener('submit', (e) => {
      e.preventDefault();
      const body = text.value.trim();
      if (!body) return;
      withBusy($('#btnSend'), async () => {
        const status = await api('agent/send', { method: 'POST', body: { text: body } });
        text.value = '';
        autoGrow(text);
        renderStatus(status);
      });
    });
    text.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        composer.requestSubmit();
      }
    });
    text.addEventListener('input', () => autoGrow(text));

    $('#btnClearLog').addEventListener('click', () => {
      $('#log').innerHTML = '<div class="log-empty">Журнал очищен</div>';
    });
  }

  function autoGrow(el) {
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 160)}px`;
  }

  function bindGlobal() {
    $$('[data-view]').forEach((btn) => btn.addEventListener('click', () => setView(btn.dataset.view)));
    $('#bannerBtn').addEventListener('click', (e) => setView(e.currentTarget.dataset.go || 'settings'));

    $('#lockForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const pw = $('#lockInput').value;
      S.token = pw;
      try {
        await api('state?since=0');
        sessionStorage.setItem('uiToken', pw);
        $('#lockErr').textContent = '';
        $('#lockInput').value = '';
        showLock(false);
        start();
      } catch (err) {
        S.token = '';
        sessionStorage.removeItem('uiToken');
        $('#lockErr').textContent = 'Неверный пароль.';
      }
    });
  }

  function start() {
    if (S.polling) return;
    S.polling = true;
    tick();
    setInterval(tick, 1200);
    setInterval(() => {
      if (S.status) {
        $('#statUptime').textContent = S.status.agent.running ? fmtUptime(S.status.agent.started_at) : '—';
      }
    }, 1000);
    loadAccount(true);
    loadSettings();
  }

  async function boot() {
    bindGlobal();
    bindChat();
    bindAccount();
    bindSettings();
    setView('chat');
    try {
      const ping = await fetch('api/ping', { cache: 'no-store' }).then((r) => r.json());
      if (ping.auth_required && !S.token) {
        showLock(true);
        return;
      }
    } catch (_) {
      toast('Сервер недоступен. Запусти python src/main.py.', 'error');
    }
    showLock(false);
    start();
  }

  document.addEventListener('DOMContentLoaded', boot);
})();
