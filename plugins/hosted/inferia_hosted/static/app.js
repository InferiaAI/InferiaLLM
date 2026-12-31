"use strict";

const byId = (id) => document.getElementById(id);
const usd = new Intl.NumberFormat("en-US", {style: "currency", currency: "USD", maximumFractionDigits: 6});
const money = (micros) => usd.format(micros / 1_000_000);
const sessionName = "inferia.hosted.session";
let token;
let signup = false;
let signupMode = "closed";
let models = [];
let toastTimer;

function feedback(message) {
  clearTimeout(toastTimer);
  byId("feedback").textContent = message;
  toastTimer = setTimeout(() => { byId("feedback").textContent = ""; }, 3500);
}

function message(id, text = "") {
  byId(id).textContent = text;
  byId(id).hidden = !text;
}

async function request(path, method = "GET", body, session) {
  const headers = {Accept: "application/json"};
  if (body) headers["Content-Type"] = "application/json";
  if (session) headers.Authorization = "Bearer " + session;
  const response = await fetch("./" + path, {
    method, headers, body: JSON.stringify(body), cache: "no-store",
    credentials: "omit", redirect: "error", signal: AbortSignal.timeout(20000)
  });
  if (response.status === 204) return;
  const data = await response.json().catch(() => null);
  if (session && session === token && response.status === 401) {
    logout();
    throw new Error("Session expired. Sign in again.");
  }
  if (!response.ok || !data) {
    throw new Error(typeof data?.detail === "string" ? data.detail : "Request failed (" + response.status + "). Please try again.");
  }
  return data;
}

function row(tableBody, cells) {
  const tr = byId(tableBody).insertRow();
  const headers = tr.closest("table").tHead.rows[0].cells;
  cells.forEach((value, i) => {
    const cell = tr.insertCell();
    cell.dataset.label = headers[i].textContent;
    cell.textContent = value ?? "—";
  });
}

function example() {
  const model = models[byId("model").selectedIndex];
  if (!model) return;
  const endpoint = new URL("./v1/chat/completions", location.href).href;
  const body = JSON.stringify({
    model: model.id,
    messages: [{role: "user", content: "Hello!"}],
    max_tokens: Math.min(64, model.max_output_tokens)
  });
  // Shell-quote catalog values as data, including single quotes in a model ID.
  const quote = (value) => "'" + value.replaceAll("'", "'\\''") + "'";
  byId("command").textContent = [
    "curl " + quote(endpoint),
    '  -H "Authorization: Bearer $INFERIA_API_KEY"',
    "  -H 'Content-Type: application/json'",
    "  -d " + quote(body)
  ].join(" \\\n");
}

async function loadCatalog() {
  byId("reload").hidden = true;
  try {
    const {data, signup_mode} = await request("catalog");
    const previous = signupMode;
    signupMode = ["invite", "public"].includes(signup_mode) ? signup_mode : "closed";
    byId("switch-row").hidden = signupMode === "closed";
    if (previous !== signupMode && (signup || (!token && !byId("email").value && !byId("password").value))) {
      setSignup(true);
    }
    models = data;
    byId("model").replaceChildren();
    byId("model-list").replaceChildren();
    for (const model of models) {
      byId("model").add(new Option(model.id, model.id));
      row("model-list", [
        model.id, usd.format(model.input_usd_per_million), usd.format(model.output_usd_per_million),
        model.max_input_tokens.toLocaleString(), model.max_output_tokens.toLocaleString()
      ]);
    }
    byId("prices").hidden = byId("example").hidden = !models.length;
    byId("reload").hidden = !!models.length;
    byId("catalog-status").textContent = models.length
      ? "USD per million tokens. Limits apply per request."
      : "No published models yet.";
    example();
  } catch {
    byId("catalog-status").textContent = "Catalog unavailable. Try again.";
    byId("reload").hidden = false;
  }
}

function setSignup(enabled) {
  signup = enabled && signupMode !== "closed";
  const invited = signup && signupMode === "invite";
  const code = byId("invitation-token");
  code.value = "";
  code.required = invited;
  code.disabled = byId("invitation").hidden = !invited;
  message("access-error");
  byId("form-title").textContent = signup ? "Create an account" : "Sign in";
  byId("form-help").textContent = invited ? "Use the email address and code from your invitation."
    : signup ? "Create a key and request credit from your administrator." : "Manage your API key, credit and usage.";
  byId("password").autocomplete = signup ? "new-password" : "current-password";
  byId("password").value = "";
  byId("password-help").hidden = !signup;
  byId("submit").textContent = signup ? "Create account" : "Sign in";
  byId("switch-label").textContent = signup ? "Already registered?" : "Need an account?";
  byId("switch").textContent = signup ? "Sign in" : "Create account";
}

function showKey(key = "") {
  // Full keys only exist in this panel until dismissed or the page is left.
  byId("secret").textContent = key;
  byId("issued").hidden = !key;
  if (key) byId("issued").querySelector("h2").focus();
}

function setSession(value) {
  token = value;
  try {
    if (token) sessionStorage.setItem(sessionName, token);
    else sessionStorage.removeItem(sessionName);
  } catch { /* Private windows may block storage. The in-memory session still works. */ }
  byId("account").hidden = byId("email-label").hidden = byId("logout").hidden = !token;
  byId("welcome").hidden = !!token;
  if (token) byId("models").after(byId("example"));
  else byId("intro").append(byId("example"));
}

function logout() {
  setSession(null);
  setSignup(false);
  byId("confirm").close();
  showKey();
  for (const id of ["account-id", "prefix", "available", "held", "spent", "requests", "email-label", "usage"]) {
    byId(id).replaceChildren();
  }
  byId("history").hidden = true;
  message("empty", "Loading usage…");
  message("notice");
  byId("email").focus();
}

function showAccount(account) {
  byId("email-label").textContent = account.email;
  byId("account-id").textContent = account.account_id;
  byId("available").textContent = money(account.available_micros);
  byId("held").textContent = money(account.held_micros);
  if (account.key_prefix) byId("prefix").textContent = account.key_prefix + "…";
  if (account.total_requests == null) return;
  byId("spent").textContent = money(account.total_spent_micros);
  byId("requests").textContent = account.total_requests.toLocaleString();
  if (!account.recent_requests) return;
  byId("usage").replaceChildren();
  for (const item of account.recent_requests) {
    row("usage", [
      new Date(item.created_at).toLocaleString(), item.model, item.input_tokens, item.output_tokens,
      item.charge_micros == null ? "Pending" : money(item.charge_micros)
    ]);
  }
  const empty = account.recent_requests.length === 0;
  byId("history").hidden = empty;
  message("empty", empty ? "No requests yet." : "");
}

async function refresh() {
  const session = token;
  byId("refresh").disabled = byId("replace").disabled = true;
  message("notice");
  try {
    const account = await request("account", "GET", undefined, session);
    if (session === token) showAccount(account);
  } catch (error) {
    if (!token || session === token) message("notice", error.message);
  } finally {
    byId("refresh").disabled = byId("replace").disabled = false;
  }
}

byId("access").onsubmit = async (event) => {
  event.preventDefault();
  message("access-error");
  message("notice");
  const password = byId("password").value;
  const bytes = new TextEncoder().encode(password).length;
  if (signup && (bytes < 12 || bytes > 72)) {
    message("access-error", "Password length is " + bytes + " bytes. Use 12–72 bytes.");
    byId("password").focus();
    return;
  }
  byId("submit").disabled = byId("switch").disabled = true;
  try {
    const credentials = {email: byId("email").value.trim(), password};
    if (signup && signupMode === "invite") {
      credentials.invitation_token = byId("invitation-token").value.trim();
    }
    const data = await request(signup ? "signup" : "login", "POST", credentials);
    byId("access").reset();
    setSession(data.session_token);
    showAccount(data);
    byId("account").querySelector("h1").focus();
    showKey(data.api_key);
    await refresh();
  } catch (error) {
    message("access-error", error.message);
  } finally {
    byId("submit").disabled = byId("switch").disabled = false;
  }
};

byId("logout").onclick = async () => {
  const session = token;
  logout();
  try {
    await request("logout", "POST", undefined, session);
  } catch {
    message("notice", "Signed out locally. Server sign-out is unconfirmed.");
  }
};

byId("rotate").onclick = async () => {
  const session = token;
  byId("confirm").close();
  byId("replace").disabled = byId("refresh").disabled = true;
  message("notice");
  try {
    const data = await request("keys/rotate", "POST", undefined, session);
    if (token !== session) return;
    byId("prefix").textContent = data.key_prefix + "…";
    showKey(data.api_key);
  } catch (error) {
    if (!token || token === session) message("notice", error.message);
  } finally {
    byId("replace").disabled = byId("refresh").disabled = false;
  }
};

for (const button of document.querySelectorAll("[data-copy]")) {
  button.onclick = async () => {
    const source = byId(button.dataset.copy);
    try {
      await navigator.clipboard.writeText(source.textContent);
      feedback("Copied to clipboard");
    } catch {
      const selection = window.getSelection();
      selection.selectAllChildren(source);
      feedback("Text selected. Use your device’s copy command.");
    }
  };
}

byId("switch").onclick = () => { setSignup(!signup); byId("email").focus(); };
byId("model").onchange = example;
byId("reload").onclick = loadCatalog;
byId("refresh").onclick = refresh;
byId("replace").onclick = () => byId("confirm").showModal();
byId("cancel").onclick = () => byId("confirm").close();
byId("dismiss").onclick = () => { showKey(); byId("refresh").focus(); };
window.addEventListener("pagehide", () => { showKey(); byId("invitation-token").value = ""; });

try { token = sessionStorage.getItem(sessionName); } catch { /* Storage unavailable. */ }
setSession(token);
if (token) refresh();
byId("submit").disabled = false;
loadCatalog();
