/* LLM Chat frontend */

const $ = (sel) => document.querySelector(sel);
const state = {
  user: null,
  providers: [],
  conversations: [],
  activeConvo: null,
  messages: [],
  sending: false,
};

// ---------- API helper ----------
async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    credentials: "include",
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (!res.ok) {
    let detail = res.statusText;
    try { detail = (await res.json()).detail || detail; } catch {}
    throw new Error(detail);
  }
  return res.json();
}

// ---------- Auth ----------
function showAuth() {
  $("#auth-screen").classList.remove("hidden");
  $("#app").classList.add("hidden");
}

function showApp() {
  $("#auth-screen").classList.add("hidden");
  $("#app").classList.remove("hidden");
}

document.querySelectorAll(".tab").forEach((tab) => {
  if (tab.dataset.adminTab) return;
  tab.addEventListener("click", () => {
    document.querySelectorAll(".tab[data-tab]").forEach((t) => t.classList.remove("active"));
    tab.classList.add("active");
    const isLogin = tab.dataset.tab === "login";
    $("#login-form").classList.toggle("hidden", !isLogin);
    $("#register-form").classList.toggle("hidden", isLogin);
    $("#auth-error").classList.add("hidden");
  });
});

$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    state.user = await api("/api/login", {
      method: "POST",
      body: {
        username: $("#login-username").value,
        password: $("#login-password").value,
      },
    });
    await afterLogin();
  } catch (err) {
    $("#auth-error").textContent = err.message;
    $("#auth-error").classList.remove("hidden");
  }
});

$("#register-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if ($("#reg-password").value !== $("#reg-confirm").value) {
    $("#auth-error").textContent = "Passwords do not match";
    $("#auth-error").classList.remove("hidden");
    return;
  }
  try {
    state.user = await api("/api/register", {
      method: "POST",
      body: { username: $("#reg-username").value, password: $("#reg-password").value },
    });
    await afterLogin();
  } catch (err) {
    $("#auth-error").textContent = err.message;
    $("#auth-error").classList.remove("hidden");
  }
});

$("#logout-btn").addEventListener("click", async () => {
  await api("/api/logout", { method: "POST" });
  location.reload();
});

async function afterLogin() {
  showApp();
  $("#user-display").textContent = state.user.username;
  $("#admin-btn").classList.toggle("hidden", !state.user.is_admin);
  await Promise.all([loadProviders(), loadConversations(), loadUsage(), loadSettings()]);
}

// ---------- Providers ----------
async function loadProviders() {
  state.providers = await api("/api/providers");
  const sel = $("#provider-select");
  sel.innerHTML = "";
  if (!state.providers.length) {
    sel.innerHTML = '<option value="">No providers configured</option>';
    $("#model-select").innerHTML = '<option value="">—</option>';
    return;
  }
  for (const p of state.providers) {
    const opt = document.createElement("option");
    opt.value = p.id;
    opt.textContent = p.name + (p.is_local ? " (local)" : "");
    sel.appendChild(opt);
  }
  await loadModels();
}

$("#provider-select").addEventListener("change", loadModels);

async function loadModels() {
  const pid = $("#provider-select").value;
  const modelSel = $("#model-select");
  modelSel.innerHTML = '<option value="">Loading…</option>';
  if (!pid) { modelSel.innerHTML = '<option value="">—</option>'; return; }
  try {
    const models = await api(`/api/providers/${pid}/models`);
    modelSel.innerHTML = "";
    const known = ["gpt-4o", "gpt-4o-mini", "gpt-4.1", "gpt-4.1-mini", "o3-mini"];
    const ids = models.map((m) => m.id);
    const ordered = [...known.filter((k) => ids.includes(k)), ...ids.filter((i) => !known.includes(i))];
    if (!ordered.length) ordered.push("llama3.2");
    for (const id of ordered) {
      const opt = document.createElement("option");
      opt.value = id;
      opt.textContent = id;
      modelSel.appendChild(opt);
    }
  } catch (err) {
    modelSel.innerHTML = `<option value="">Error: ${err.message}</option>`;
  }
}

// ---------- Conversations ----------
async function loadConversations() {
  state.conversations = await api("/api/conversations");
  renderConvoList();
}

function renderConvoList() {
  const list = $("#convo-list");
  list.innerHTML = "";
  for (const c of state.conversations) {
    const div = document.createElement("div");
    div.className = "convo-item" + (state.activeConvo === c.id ? " active" : "");
    div.innerHTML = `<span class="title"></span><button class="icon-btn del" title="Delete">✕</button>`;
    div.querySelector(".title").textContent = c.title;
    div.addEventListener("click", (e) => {
      if (e.target.classList.contains("del")) return;
      openConversation(c.id);
    });
    div.querySelector(".del").addEventListener("click", async () => {
      await api(`/api/conversations/${c.id}`, { method: "DELETE" });
      if (state.activeConvo === c.id) newChat();
      await loadConversations();
    });
    list.appendChild(div);
  }
}

async function openConversation(cid) {
  state.activeConvo = cid;
  state.messages = await api(`/api/conversations/${cid}/messages`);
  renderMessages();
  renderConvoList();
}

function newChat() {
  state.activeConvo = null;
  state.messages = [];
  renderMessages();
  renderConvoList();
  $("#input").focus();
}

$("#new-chat-btn").addEventListener("click", newChat);
$("#sidebar-toggle").addEventListener("click", () => $("#sidebar").classList.toggle("collapsed"));

// ---------- Messages rendering ----------
function renderMessages() {
  const box = $("#messages");
  box.innerHTML = "";
  if (!state.messages.length) {
    box.innerHTML = `<div class="empty-state"><h2>Start a conversation</h2><p>Select a provider and model above, then type a message.</p></div>`;
    return;
  }
  for (const m of state.messages) {
    appendMessage(m.role, m.content, m.model);
  }
  box.scrollTop = box.scrollHeight;
}

function appendMessage(role, content, model) {
  $("#empty-state")?.remove();
  const div = document.createElement("div");
  div.className = `msg ${role}`;
  const bubble = document.createElement("div");
  bubble.className = "bubble";
  bubble.textContent = content;
  div.appendChild(bubble);
  if (role === "assistant" && model) {
    const tag = document.createElement("div");
    tag.className = "model-tag";
    tag.textContent = model;
    bubble.appendChild(tag);
  }
  $("#messages").appendChild(div);
  $("#messages").scrollTop = $("#messages").scrollHeight;
  return bubble;
}

// ---------- Chat ----------
const input = $("#input");
input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    send();
  }
});
input.addEventListener("input", () => {
  input.style.height = "auto";
  input.style.height = Math.min(input.scrollHeight, 160) + "px";
});
$("#send-btn").addEventListener("click", () => send());

async function send() {
  const text = input.value.trim();
  if (!text || state.sending) return;
  const pid = $("#provider-select").value;
  const model = $("#model-select").value;
  if (!pid || !model) {
    setStatus("Configure a provider first (admin panel)", true);
    return;
  }

  state.sending = true;
  $("#send-btn").disabled = true;
  setStatus("Thinking…");

  const history = [...state.messages, { role: "user", content: text }];
  state.messages.push({ role: "user", content: text });
  appendMessage("user", text);
  input.value = "";
  input.style.height = "auto";

  const bubble = appendMessage("assistant", "");
  bubble.textContent = "…";

  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "include",
      body: JSON.stringify({
        conversation_id: state.activeConvo,
        messages: history,
        model,
        provider_id: Number(pid),
        stream: true,
      }),
    });

    if (!res.ok) {
      let detail = res.statusText;
      try { detail = (await res.json()).detail || detail; } catch {}
      throw new Error(detail);
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    let full = "";
    let newCid = null;

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const lines = buf.split("\n");
      buf = lines.pop();
      for (const line of lines) {
        if (!line.startsWith("data: ")) continue;
        const data = line.slice(6).trim();
        if (data === "[DONE]") continue;
        try {
          const parsed = JSON.parse(data);
          if (parsed.error) throw new Error(parsed.error);
          if (parsed.content) {
            full += parsed.content;
            bubble.textContent = full;
            $("#messages").scrollTop = $("#messages").scrollHeight;
          }
          if (parsed.done) {
            newCid = parsed.conversation_id;
            if (parsed.usage) setStatus(`${parsed.usage.total} tokens used this period`);
            if (parsed.tool_result) renderToolResult(parsed.tool_result);
          }
        } catch (e) {
          if (e.message && !e.message.includes("JSON")) throw e;
        }
      }
    }

    state.messages.push({ role: "assistant", content: full, model });
    if (newCid && !state.activeConvo) {
      state.activeConvo = newCid;
      await loadConversations();
    }
    await loadUsage();
    setStatus("");
  } catch (err) {
    bubble.textContent = "Error: " + err.message;
    setStatus(err.message, true);
  } finally {
    state.sending = false;
    $("#send-btn").disabled = false;
    input.focus();
  }
}

function setStatus(msg, isError) {
  const el = $("#status");
  el.textContent = msg;
  el.style.color = isError ? "var(--danger)" : "";
}

function renderToolResult(result) {
  const div = document.createElement("div");
  div.className = "msg tool";
  const wrap = document.createElement("div");
  wrap.className = "tool-result";
  if (result.error) {
    wrap.innerHTML = `<div class="tool-header">⚠ Tool: <b></b></div><div class="tool-error"></div>`;
    wrap.querySelector("b").textContent = result.tool || "unknown";
    wrap.querySelector(".tool-error").textContent = result.error;
  } else {
    const header = document.createElement("div");
    header.className = "tool-header";
    header.innerHTML = `🔧 Tool: <b></b>`;
    header.querySelector("b").textContent = result.tool || "unknown";
    wrap.appendChild(header);
    for (const r of result.results || []) {
      if (r.type === "image") {
        const img = document.createElement("img");
        img.src = r.url;
        img.className = "tool-image";
        img.loading = "lazy";
        img.addEventListener("error", () => {
          img.replaceWith(Object.assign(document.createElement("div"), {
            className: "tool-error",
            textContent: `Image unavailable: ${r.url}`,
          }));
        });
        wrap.appendChild(img);
      }
    }
  }
  div.appendChild(wrap);
  $("#messages").appendChild(div);
  $("#messages").scrollTop = $("#messages").scrollHeight;
}

// ---------- Usage ----------
async function loadUsage() {
  try {
    const u = await api("/api/usage");
    const bar = $("#usage-bar");
    const text = $("#usage-text");
    if (u.limit > 0) {
      const pct = Math.min(100, (u.used / u.limit) * 100);
      bar.style.width = pct + "%";
      bar.classList.toggle("over", !u.allowed);
      text.textContent = `${u.used.toLocaleString()} / ${u.limit.toLocaleString()} tokens (${u.period})`;
    } else {
      bar.style.width = "0%";
      text.textContent = `${u.used.toLocaleString()} tokens used`;
    }
  } catch {}
}

// ---------- Settings modal ----------
$("#settings-btn").addEventListener("click", async () => {
  const me = await api("/api/me");
  $("#sys-prompt").value = me.settings.system_prompt || "";
  $("#max-ctx").value = me.settings.max_context_messages || 40;
  $("#settings-modal").classList.remove("hidden");
});

$("#settings-cancel").addEventListener("click", () => $("#settings-modal").classList.add("hidden"));

$("#settings-save").addEventListener("click", async () => {
  await api("/api/settings", {
    method: "PUT",
    body: {
      system_prompt: $("#sys-prompt").value,
      max_context_messages: Number($("#max-ctx").value) || 40,
    },
  });
  $("#settings-modal").classList.add("hidden");
  setStatus("Settings saved");
  setTimeout(() => setStatus(""), 2000);
});

// ---------- Admin modal ----------
$("#admin-btn").addEventListener("click", () => {
  $("#admin-modal").classList.remove("hidden");
  loadAdminProviders();
  loadAdminTools();
  loadAdminUsers();
});
$("#admin-close").addEventListener("click", () => $("#admin-modal").classList.add("hidden"));

document.querySelectorAll(".tab[data-admin-tab]").forEach((tab) => {
  tab.addEventListener("click", () => {
    document.querySelectorAll(".tab[data-admin-tab]").forEach((t) => t.classList.remove("active"));
    tab.classList.add("active");
    $("#admin-providers").classList.toggle("hidden", tab.dataset.adminTab !== "providers");
    $("#admin-tools").classList.toggle("hidden", tab.dataset.adminTab !== "tools");
    $("#admin-users").classList.toggle("hidden", tab.dataset.adminTab !== "users");
  });
});

// ---------- Tools (admin) ----------
async function loadAdminTools() {
  const tbody = $("#tools-table tbody");
  let tools;
  try {
    tools = await api("/api/admin/tools");
  } catch {
    return;
  }
  tbody.innerHTML = "";
  for (const t of tools) {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td></td><td></td><td></td><td></td><td><button class="btn danger">Remove</button></td>`;
    const cells = tr.querySelectorAll("td");
    cells[0].textContent = t.name;
    cells[1].textContent = t.tool_type;
    cells[2].textContent = t.description;
    cells[3].textContent = t.trigger_keywords;
    cells[4].querySelector("button").addEventListener("click", async () => {
      if (!confirm(`Remove tool "${t.name}"?`)) return;
      await api(`/api/admin/tools/${t.id}`, { method: "DELETE" });
      await loadAdminTools();
    });
    tbody.appendChild(tr);
  }
}

$("#tool-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  let config;
  try {
    config = JSON.parse($("#tool-config").value || "{}");
  } catch {
    alert("Config must be valid JSON");
    return;
  }
  await api("/api/admin/tools", {
    method: "POST",
    body: {
      name: $("#tool-name").value,
      tool_type: $("#tool-type").value,
      description: $("#tool-desc").value,
      trigger_keywords: $("#tool-keywords").value,
      config,
      is_active: true,
    },
  });
  e.target.reset();
  $("#tool-config").value = "";
  await loadAdminTools();
});

async function loadAdminProviders() {
  const tbody = $("#providers-table tbody");
  tbody.innerHTML = "";
  for (const p of state.providers) {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td></td><td></td><td></td><td></td><td><button class="btn danger">Remove</button></td>`;
    const cells = tr.querySelectorAll("td");
    cells[0].textContent = p.name;
    cells[1].textContent = p.is_local ? "Local" : "API";
    cells[2].textContent = p.base_url;
    cells[3].textContent = p.model_allowlist.length ? p.model_allowlist.join(", ") : "all";
    cells[4].querySelector("button").addEventListener("click", async () => {
      if (!confirm(`Remove provider "${p.name}"?`)) return;
      await api(`/api/admin/providers/${p.id}`, { method: "DELETE" });
      await loadProviders();
      await loadAdminProviders();
    });
    tbody.appendChild(tr);
  }
}

$("#provider-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  await api("/api/admin/providers", {
    method: "POST",
    body: {
      name: $("#prov-name").value,
      provider_type: $("#prov-type").value,
      base_url: $("#prov-url").value,
      api_key: $("#prov-key").value,
      model_allowlist: $("#prov-models").value,
      is_active: true,
    },
  });
  e.target.reset();
  await loadProviders();
  await loadAdminProviders();
});

async function loadAdminUsers() {
  const [users, limits] = await Promise.all([api("/api/admin/users"), api("/api/admin/limits")]);
  const tbody = $("#users-table tbody");
  tbody.innerHTML = "";
  const limitMap = Object.fromEntries(limits.map((l) => [l.id, l]));
  for (const u of users) {
    const lim = limitMap[u.id];
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td></td>
      <td>${u.is_admin ? "✔" : ""}</td>
      <td>${Number(u.used).toLocaleString()}</td>
      <td><input type="number" min="0" value="${lim ? lim.token_limit : 0}" /></td>
      <td>
        <select>
          <option value="total">total</option>
          <option value="daily">daily</option>
          <option value="weekly">weekly</option>
          <option value="monthly">monthly</option>
        </select>
      </td>
      <td><button class="btn">Save</button></td>`;
    const cells = tr.querySelectorAll("td");
    cells[0].textContent = u.username;
    const limitInput = cells[3].querySelector("input");
    const periodSel = cells[4].querySelector("select");
    if (lim) {
      periodSel.value = lim.period;
    }
    cells[5].querySelector("button").addEventListener("click", async () => {
      const limit = Number(limitInput.value) || 0;
      if (limit > 0) {
        await api(`/api/admin/limits/${u.id}`, {
          method: "PUT",
          body: { token_limit: limit, period: periodSel.value, period_days: 30 },
        });
      } else {
        await api(`/api/admin/limits/${u.id}`, { method: "DELETE" });
      }
      await loadAdminUsers();
    });
    tbody.appendChild(tr);
  }
}

async function loadSettings() {
  try {
    const me = await api("/api/me");
    state.user.is_admin = me.is_admin;
    $("#admin-btn").classList.toggle("hidden", !me.is_admin);
  } catch {}
}

// ---------- Boot ----------
(async function init() {
  try {
    const me = await api("/api/me");
    state.user = me;
    await afterLogin();
  } catch {
    showAuth();
  }
})();