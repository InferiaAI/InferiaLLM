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
  const chat = path === "v1/chat/completions";
  if (chat) headers["Idempotency-Key"] = crypto.randomUUID();
  const timeout = chat ? 125000 : 20000;
  let response;
  try {
    response = await fetch("./" + path, {
      method, headers, body: JSON.stringify(body), cache: "no-store",
      credentials: "omit", redirect: "error", signal: AbortSignal.timeout(timeout)
    });
  } catch (error) {
    throw new Error(error.name === "TimeoutError" ? "The service took too long to respond."
      : "Couldn’t reach the service. Check your connection.");
  }
  if (response.status === 204) return;
  const data = await response.json().catch(() => null);
  if (session && session === token && response.status === 401) {
    logout();
    throw new Error("Session expired. Sign in again.");
  }
  if (!response.ok || !data) {
    throw new Error(typeof data?.detail === "string" ? data.detail : "Request failed (" + response.status + "). Please try again.");
  }
  if (chat) return {data, charge: response.headers.get("X-Hosted-Charge-Micros")};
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

let available;
let language = "curl";
const input = byId("estimate-input");
const output = byId("estimate-output");
const base = new URL("./v1", location.href).href;
const selected = () => models[byId("model").selectedIndex];

// Match Offer.charge exactly, including rounding once per request. Multiplying
// maximum published prices by context length can exceed Number.MAX_SAFE_INTEGER.
function charge(model, prompt, reply) {
  const amount = BigInt(model.input_micros_per_million) * BigInt(prompt)
    + BigInt(model.output_micros_per_million) * BigInt(reply);
  return Number((amount + 999999n) / 1000000n);
}

const quote = (value) => "'" + value.replaceAll("'", "'\\''") + "'";
const serviceNames = {
  image: "Image", video: "Video", transcription: "Transcription", speech: "Speech",
  embedding: "Embedding", ocr: "Read text (OCR)", rerank: "Rerank results"
};
let services = [];

function serviceExample() {
  const offer = services[byId("service").selectedIndex];
  if (!offer) return;
  const page = offer.task === "ocr";
  const form = page || offer.task === "transcription";
  const rank = offer.task === "rerank";
  const speech = offer.task === "speech";
  const field = ["image", "video"].includes(offer.task) ? "prompt" : "input";
  const text = (field === "prompt" ? "A red sailboat" : "Hello").slice(0, offer.max_characters);
  const body = rank ? {
    model: offer.id, query: "shipping".slice(0, offer.max_characters),
    documents: ["Returns", "Shipping times"].map(value => value.slice(0, offer.max_characters)),
    top_n: 1,
  } : {model: offer.id, [field]: text};
  const url = new URL("./" + offer.path.slice(1), location.href);
  const lines = [
    "curl --fail-with-body " + quote(url.href),
    '  -H "Authorization: Bearer $INFERIA_API_KEY"',
  ];
  if (form) {
    lines.push("  -F " + quote("model=" + offer.id),
      page ? "  -F 'file=@page.png;type=image/png'" : "  -F 'file=@clip.wav;type=audio/wav'");
  } else {
    lines.push("  -H 'Content-Type: application/json'", "  -d " + quote(JSON.stringify(body)));
    if (speech) lines.push("  --output reply.wav");
  }
  byId("service-command").textContent = lines.join(" \\\n");
  const jobs = offer.task === "video" && offer.async_jobs === true;
  byId("video-jobs").hidden = !jobs;
  byId("video-jobs").open = false;
  if (jobs) {
    const endpoint = new URL("./v1/videos/jobs", location.href);
    const shared = ["curl --fail-with-body --dump-header /dev/stderr " + quote(endpoint.href), lines[1]];
    byId("video-submit").textContent = [
      ...shared, '  -H "Idempotency-Key: ${VIDEO_REQUEST_ID:?Set VIDEO_REQUEST_ID}"', ...lines.slice(2),
    ].join(" \\\n");
    byId("video-result").textContent = [
      ...shared, '  --get --data-urlencode "id=${VIDEO_JOB_ID:?Set VIDEO_JOB_ID}"',
    ].join(" \\\n");
  }
  const enough = available != null && available >= offer.request_micros;
  const info = page ? "Upload one PNG or JPEG page up to 4,096 pixels per side and under 8 MiB. Check the text against the original."
    : rank ? "The best match comes first. Each index refers to your original list, starting at zero."
    : form ? "Use a 16-bit PCM WAV recording (8–48 kHz). Keep the whole upload under 8 MiB."
    : speech ? "The example saves the audio to reply.wav."
    : field === "prompt" ? "Decode data[0].b64_json to save your " + (offer.task === "image" ? "image." : "MP4.")
    : "The vector is in data[0].embedding.";
  const credit = available == null ? "" : enough ? " Your balance covers this request."
    : " Add " + money(offer.request_micros - available) + " to make a request.";
  message("service-help", info + credit);
  if (!models.length && token) message("account-status", "Select a service below to check your credit.");
}

function listServices() {
  byId("services").hidden = !services.length;
  byId("service-list").replaceChildren();
  byId("service").replaceChildren();
  for (const item of services) {
    const limits = [
      item.max_page_tokens && "1 page · " + item.max_page_tokens.toLocaleString() + " output tokens",
      item.max_documents && item.max_documents + " documents",
      item.max_characters && item.max_characters.toLocaleString() + (item.max_documents ? " characters per input" : " characters"),
      item.size && item.size.replace("x", " × "),
      item.seconds && item.seconds + " seconds",
      item.voice
    ].filter(Boolean).join(" · ");
    const name = serviceNames[item.task];
    row("service-list", [item.id, name, item.region, limits, money(item.request_micros)]);
    byId("service").add(new Option(name + " · " + item.name + " (" + item.id + ")", item.id));
  }
  serviceExample();
}

function example() {
  const model = selected();
  if (model?.shared_context && output.validity.valid) {
    input.max = model.max_input_tokens - output.valueAsNumber;
  }
  const invalid = !model || !input.validity.valid || !output.validity.valid;
  byId("test").hidden = !token || invalid;
  byId("quote").hidden = invalid;
  byId("command").parentElement.hidden = invalid;
  message("afford");
  if (!model) return;
  message("estimate-error", invalid
    ? "Use whole numbers from 1 to " + input.max + " for input and 1 to " + output.max + " for output."
    : "");
  if (invalid) return;
  const limit = output.valueAsNumber;
  const required = charge(model, model.max_input_tokens, limit);
  byId("required-credit").textContent = money(required);
  byId("estimated-cost").textContent = money(charge(model, input.valueAsNumber, limit));
  const short = available != null && available < required;
  byId("test").disabled = available == null || short || byId("send").disabled;
  if (available != null) {
    message("afford", short ? "You need " + money(required - available) + " more in available credit."
      : "Your available credit covers this request.");
    byId("account-status").textContent = short ? "Add credit to use " + model.id + "."
      : "Ready to use " + model.id + ".";
  }
  const body = {model: model.id, messages: [{role: "user", content: "Hello!"}], max_tokens: limit};
  byId("command").textContent = language === "curl" ? [
    "curl --fail-with-body " + quote(base + "/chat/completions"),
    '  -H "Authorization: Bearer $INFERIA_API_KEY"',
    "  -H 'Content-Type: application/json'",
    "  -d " + quote(JSON.stringify(body, null, 2)),
  ].join(" \\\n") : [
    "import os", "from uuid import uuid4", "from openai import OpenAI", "",
    "client = OpenAI(",
    '    api_key=os.environ["INFERIA_API_KEY"],',
    "    base_url=" + JSON.stringify(base) + ",",
    "    max_retries=0,",
    ")", "",
    "response = client.chat.completions.create(",
    "    model=" + JSON.stringify(body.model) + ",",
    "    messages=" + JSON.stringify(body.messages) + ",",
    "    max_tokens=" + limit + ",",
    '    extra_headers={"Idempotency-Key": str(uuid4())},',
    ")", "print(response.choices[0].message.content)",
  ].join("\n");
}

function selectModel() {
  const model = selected();
  if (!model) return;
  input.max = model.max_input_tokens;
  output.max = model.max_output_tokens;
  output.value = Math.min(64, model.max_output_tokens);
  input.value = Math.min(100, model.max_input_tokens - (model.shared_context ? output.valueAsNumber : 0));
  example();
}

async function loadCatalog() {
  byId("reload").hidden = true;
  try {
    const catalog = await request("catalog");
    signupMode = ["invite", "public"].includes(catalog.signup_mode) ? catalog.signup_mode : "closed";
    byId("switch-row").hidden = signupMode === "closed";
    if (!token && !byId("email").value && !byId("password").value) setSignup(true);
    if (catalog.support_email) {
      const contact = document.createElement("a");
      contact.href = "mailto:" + catalog.support_email;
      contact.textContent = catalog.support_email;
      byId("provider").replaceChildren(contact);
    }
    models = catalog.data;
    services = catalog.services || [];
    listServices();
    byId("model").replaceChildren();
    byId("model-list").replaceChildren();
    for (const model of models) {
      byId("model").add(new Option(model.id, model.id));
      row("model-list", [
        model.id, model.region, money(model.input_micros_per_million), money(model.output_micros_per_million),
        model.max_input_tokens.toLocaleString() + (model.shared_context ? " shared" : ""), model.max_output_tokens.toLocaleString()
      ]);
      if (model.name && model.name !== model.id) {
        const name = document.createElement("small");
        name.textContent = model.name;
        byId("model-list").lastElementChild.cells[0].append(name);
      }
    }
    byId("prices").hidden = byId("example").hidden = !models.length;
    const empty = !models.length && !services.length;
    byId("reload").hidden = !empty;
    byId("chat-title").hidden = !services.length || !models.length;
    byId("chat-units").hidden = !models.length;
    byId("chat-units").textContent = "Prices in USD per million tokens. Limits apply to each request." +
      (models.some(model => model.shared_context) ? " For shared limits, the prompt and reply must fit together." : "");
    message("catalog-status", empty ? "No models are available yet. Check back with your provider." : "");
    if (empty) message("account-status", "Waiting for your provider to publish a model.");
    selectModel();
  } catch {
    byId("catalog-status").textContent = "Couldn’t load pricing. Reload to check current prices.";
    byId("reload").hidden = false;
  }
}

function revealPassword(visible) {
  byId("password").type = visible ? "text" : "password";
  byId("reveal").textContent = visible ? "Hide" : "Show";
}

function setSignup(enabled) {
  revealPassword(false);
  signup = enabled && signupMode !== "closed";
  const invited = signup && signupMode === "invite";
  const code = byId("invitation-token");
  code.value = "";
  code.required = invited;
  code.disabled = byId("invitation").hidden = !invited;
  message("access-error");
  byId("form-title").textContent = signup ? "Create an account" : "Sign in";
  byId("form-help").textContent = invited ? "Use the email address and code from your invitation."
    : signup ? "Get an API key to use the models below." : "Manage your key, credit and recent requests.";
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
  byId("replace").hidden = !!key;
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
  byId("activity").hidden = byId("activity-link").hidden = !token;
  example();
}

function logout() {
  available = undefined;
  setSession(null);
  serviceExample();
  trial.close();
  byId("funding").close();
  message("trial-result");
  message("account-status");
  setSignup(false);
  byId("confirm").close();
  showKey();
  for (const id of ["account-id", "prefix", "available", "held", "spent", "requests", "email-label", "usage", "grants"]) {
    byId(id).replaceChildren();
  }
  byId("history").hidden = byId("credits").hidden = true;
  message("empty", "Loading usage…");
  message("notice");
  byId("email").focus();
}

function showAccount(account) {
  byId("email-label").textContent = account.email;
  byId("account-id").textContent = account.account_id;
  available = account.available_micros;
  byId("available").textContent = money(available);
  byId("held").textContent = money(account.held_micros);
  if (account.key_prefix) byId("prefix").textContent = account.key_prefix + "…";
  byId("spent").textContent = money(account.total_spent_micros);
  byId("requests").textContent = account.total_requests.toLocaleString();
  example();
  serviceExample();
  if (!account.recent_requests) return;
  byId("usage").replaceChildren();
  for (const item of account.recent_requests) {
    const fixed = services.some(service => service.id === item.model);
    row("usage", [
      new Date(item.created_at).toLocaleString(), item.model, fixed ? "—" : item.input_tokens, fixed ? "—" : item.output_tokens,
      item.charge_micros == null ? money(item.reserved_micros) + " reserved" : money(item.charge_micros),
      item.request_id
    ]);
  }
  const empty = account.recent_requests.length === 0;
  byId("history").hidden = empty;
  message("empty", empty ? "No requests yet. Test a request to see its token count and cost here."
    : "Last 10 requests. A reserved amount is temporary until the final charge is confirmed.");
  byId("grants").replaceChildren();
  for (const grant of account.credit_grants) {
    row("grants", [new Date(grant.created_at).toLocaleString(), money(grant.amount_micros)]);
  }
  byId("credits").hidden = !account.credit_grants.length;
  message("empty-grants", account.credit_grants.length ? "Up to 10 recent credits from your provider." : "No credit added yet.");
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
  if (signup && (Array.from(password).length < 12 || bytes > 72)) {
    message("access-error", bytes > 72 ? "Choose a shorter password. Some characters use more than one of the 72 available bytes." : "Use at least 12 characters.");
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
    (button.closest("dialog") || document.body).append(byId("feedback"));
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
byId("model").onchange = selectModel;
byId("service").onchange = serviceExample;
input.oninput = output.oninput = example;
for (const type of ["curl", "python"]) {
  byId(type).onclick = () => {
    language = type;
    byId("curl").setAttribute("aria-pressed", String(type === "curl"));
    byId("python").setAttribute("aria-pressed", String(type === "python"));
    example();
  };
}
byId("base-url").textContent = base;
byId("reveal").onclick = () => revealPassword(byId("password").type === "password");
byId("fund").onclick = () => byId("funding").showModal();
byId("done-funding").onclick = () => byId("funding").close();

const trial = byId("trial");
const trialKey = byId("trial-key");
byId("test").onclick = () => {
  const model = selected();
  const hold = charge(model, model.max_input_tokens, output.valueAsNumber);
  byId("trial-cost").textContent = "Send “Hello!” to " + model.id + " with a reply limit of " + output.value
    + " tokens. The key’s account reserves " + money(hold) + " and pays only for tokens used.";
  message("trial-result");
  trial.showModal();
};
byId("close-trial").onclick = () => trial.close();
trial.onclose = () => { trialKey.value = ""; };
byId("trial-form").onsubmit = async (event) => {
  event.preventDefault();
  if (!token || byId("send").disabled) return;
  const session = token;
  const model = selected();
  const key = trialKey.value.trim();
  trialKey.value = "";
  if (!key || key === session) {
    message("trial-result", "Enter an API key.");
    return;
  }
  byId("send").disabled = true;
  byId("test").disabled = true;
  message("trial-result", "Waiting for a reply…");
  try {
    const {data: result, charge: billed} = await request("v1/chat/completions", "POST", {
      model: model.id, messages: [{role: "user", content: "Hello!"}], max_tokens: output.valueAsNumber
    }, key);
    if (session !== token || !trial.open) return;
    const cost = billed === null ? "Check activity for the charge" : money(Number(billed));
    message("trial-result", (result.choices?.[0]?.message?.content || "Request completed.")
      + "\n\n" + result.usage.prompt_tokens + " input tokens · " + result.usage.completion_tokens
      + " output tokens · " + cost);
  } catch (error) {
    if (session === token && trial.open) message("trial-result", error.message + " Check activity before retrying.");
  } finally {
    byId("send").disabled = false;
    example();
    if (session === token) await refresh();
  }
};
byId("reload").onclick = loadCatalog;
byId("refresh").onclick = refresh;
byId("replace").onclick = () => byId("confirm").showModal();
byId("cancel").onclick = () => byId("confirm").close();
byId("dismiss").onclick = () => { showKey(); byId("refresh").focus(); };
window.addEventListener("pagehide", () => { showKey(); byId("invitation-token").value = ""; trialKey.value = ""; byId("password").value = ""; });

try { token = sessionStorage.getItem(sessionName); } catch { /* Storage unavailable. */ }
setSignup(false);
setSession(token);
if (token) refresh();
byId("submit").disabled = false;
loadCatalog();
