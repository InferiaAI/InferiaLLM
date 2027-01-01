// Run against a disposable scripts.smoke.lab --preview installation.
// NODE_PATH=<Playwright node_modules> node scripts/smoke/portal.mjs /path/to/sign-in.txt
import { randomUUID } from "node:crypto";
import { lstat, readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { basename } from "node:path";

let step = "read private lab sign-in.txt";
function check(ok) {
  if (!ok) throw new Error(step);
}

async function preview(file) {
  check(process.argv.length === 3 && basename(file) === "sign-in.txt");
  const info = await lstat(file);
  check(info.isFile() && !(info.mode & 0o077) && info.size < 8192);
  const text = await readFile(file, "utf8");
  check(text.startsWith("Temporary local preview only."));
  const match = /^Customer  (http:\/\/127\.0\.0\.1:\d+\/api\/hosted\/)\n(customer@example\.com)\n([^\n]+)\n\nCustomer API key\n(ihk_[\w-]+)$/m.exec(text);
  check(match && new URL(match[1]).port);
  return { url: match[1], email: match[2], password: match[3], key: match[4] };
}

async function exercise(page, lab) {
  const el = selector => page.locator(selector);
  const text = async selector => (await el(selector).innerText()).trim();
  const click = selector => el(selector).click();
  const micros = async selector => {
    const value = await text(selector);
    check(/^\$\d+(?:\.\d{1,6})?$/.test(value));
    return Math.round(Number(value.slice(1)) * 1e6);
  };
  let clean = true;
  page.setDefaultTimeout(10_000);
  page.on("pageerror", () => { clean = false; });
  await page.route("**/*", route => route.request().url().startsWith(lab.url) ? route.continue() : route.abort());
  // Capture what the button copies without putting a credential on the system clipboard.
  await page.addInitScript(() => {
    Object.defineProperty(navigator, "clipboard", { value: {
      writeText: async value => { window.copied = value; },
    } });
  });

  async function widths() {
    for (const width of [390, 1440]) {
      await page.setViewportSize({ width, height: 844 });
      check(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    }
  }

  async function copy(id) {
    await click('[data-copy="' + id + '"]');
    check(await el("#" + id).evaluate(node => {
      const matches = node.textContent && node.textContent === window.copied;
      delete window.copied;
      return matches;
    }));
  }

  async function authorize(key, expected) {
    const response = await page.request.get(lab.url + "v1/models", {
      headers: { Authorization: "Bearer " + key }, maxRedirects: 0,
    });
    check(response.status() === expected);
    if (expected === 200) check((await response.json()).data.some(model => model.id === "lab-model"));
  }

  async function saveKey() {
    await el("#issued").waitFor();
    const key = await text("#secret");
    check(key.startsWith("ihk_"));
    await widths();
    await copy("secret");
    await click("#dismiss");
    await el("#issued").waitFor({ state: "hidden" });
    check(await page.evaluate(secret => ![document.body.textContent, ...Object.values(localStorage),
      ...Object.values(sessionStorage)].some(value => value.includes(secret)), key));
    await authorize(key, 200);
    return key;
  }

  async function enter(email, password, signup) {
    await el("#switch").waitFor();
    if ((await el("#password").getAttribute("autocomplete") === "new-password") !== signup) await click("#switch");
    check(page.url() === lab.url);
    await el("#email").fill(email);
    await el("#password").fill(password);
    const [response] = await Promise.all([page.waitForResponse(lab.url + "account"), click("#submit")]);
    check(response.ok() && (await response.json()).email === email);
    await el("#account").waitFor();
    await page.waitForFunction(() => !document.querySelector("#refresh").disabled);
    check(await text("#email-label") === email);
  }

  async function logout() {
    const [response] = await Promise.all([page.waitForResponse(lab.url + "logout"), click("#logout")]);
    check(response.status() === 204);
    await el("#welcome").waitFor();
    check(!await el("#account").isVisible() && !await text("#secret"));
    check(!await text("#email-label") && !await text("#usage") && !await text("#grants"));
  }

  step = "open local customer portal";
  const [catalog] = await Promise.all([page.waitForResponse(lab.url + "catalog"), page.goto(lab.url)]);
  check((await catalog.json()).signup_mode === "public");
  await el("#switch").waitFor();
  await widths();

  step = "check service prices and customer examples";
  const { services } = await catalog.json();
  check(services.length === 7 && await el("#service-list tr").count() === services.length);
  await click("#services > details > summary");
  for (const service of services) {
    await el("#service").selectOption(service.id);
    const command = await text("#service-command");
    check(service.request_micros === 1000 && command.includes(service.id));
    check(command.includes(lab.url + service.path.slice(1)) && command.includes("INFERIA_API_KEY"));
    check(!command.includes("INFERIA_SERVING_"));
    if (service.task === "speech") check(command.includes("reply.wav"));
    if (service.task === "transcription") check(command.includes("@clip.wav"));
    if (service.task === "ocr") check(command.includes("@page.png"));
    if (service.task === "rerank") check(command.includes('"documents":["Returns","Shipping times"]'));
    check(await el("#video-jobs").isVisible() === (service.task === "video"));
    if (service.task === "video") {
      await click("#video-jobs summary");
      check((await text("#video-submit")).includes("Idempotency-Key:"));
      check((await text("#video-submit")).includes(lab.url + "v1/videos/jobs"));
      check((await text("#video-result")).includes("VIDEO_JOB_ID"));
      await widths();
      await copy("video-result");
    }
  }
  await widths();
  await copy("service-command");
  await click("#services > details > summary");

  step = "create a customer and save the one-time key";
  await enter(randomUUID() + "@example.com", randomUUID(), true);
  const first = await saveKey();
  check(await micros("#available") === 0 && await text("#requests") === "0");
  check(await el("#test").isDisabled() && (await text("#account-status")).includes("Add credit"));
  check(await el("#usage tr").count() === 0 && await el("#grants tr").count() === 0);
  check(await text("#base-url") === lab.url + "v1");
  await copy("base-url");

  step = "estimate token cost and verify funding instructions";
  await el("#model").selectOption("lab-model");
  await el("#estimate-input").fill("897");
  await el("#estimate-error").waitFor();
  await el("#estimate-input").fill("101");
  await el("#estimate-output").fill("8");
  // Lab rates are $0.50 and $1.50 per million. The hold reserves all 896 input tokens.
  check(await micros("#estimated-cost") === 63 && await micros("#required-credit") === 460);
  for (const button of ["#python", "#curl"]) {
    await click(button);
    const command = await text("#command");
    check(command.includes("lab-model") && command.includes("INFERIA_API_KEY") && !command.includes(first));
    check(command.includes(button === "#python" ? "max_tokens=8" : '"max_tokens": 8'));
    if (button === "#python") check(command.includes("max_retries=0") && command.includes("Idempotency-Key"));
    await copy("command");
  }
  await click("#fund");
  await el("#funding").waitFor();
  check(await text("#provider") && await text("#account-id"));
  await widths();
  await copy("account-id");
  await click("#done-funding");

  // Rotate only the disposable account's key. Preserve the lab fixture for repeated runs.
  step = "replace the key and confirm the old key is revoked";
  await click("#replace");
  await click("#rotate");
  check(await saveKey() !== first);
  await authorize(first, 401);
  await logout();

  step = "sign in to the funded lab account and reconcile the ledger";
  await enter(lab.email, lab.password, false);
  const before = Number(await text("#requests"));
  check(!await el("#issued").isVisible() && before >= 1);
  check(await el("#test").isEnabled() && (await text("#account-status")).includes("Ready"));
  const spent = await micros("#spent");
  check(spent > 0 && spent + await micros("#available") === 5_000_000);
  check((await text("#usage tr:first-child")).includes("lab-model") && await micros("#grants tr td:last-child") === 5_000_000);
  await widths();

  step = "send a paid trial to the lab simulator and reconcile the charge";
  await click("#test");
  await el("#trial").waitFor();
  await widths();
  await el("#trial-key").fill(lab.key);
  const [response] = await Promise.all([page.waitForResponse(lab.url + "v1/chat/completions"), click("#send")]);
  check(response.ok());
  await el("#trial-result").filter({ hasText: "Hello!" }).waitFor();
  check(!await el("#trial-key").inputValue());
  await click("#close-trial");
  await page.waitForFunction(n => Number(document.querySelector("#requests").textContent) === n, before + 1);
  const charge = await micros("#usage tr:first-child td:nth-child(5)");
  check(Number(response.headers()["x-hosted-charge-micros"]) === charge);
  check(response.headers()["x-hosted-request-id"] === await text("#usage tr:first-child td:last-child"));
  check(charge > 0 && await micros("#spent") === spent + charge);
  check(await micros("#held") === 0 && await micros("#available") === 5_000_000 - spent - charge);
  await logout();
  check(clean);
}

try {
  const lab = await preview(process.argv[2]);
  step = "launch Chrome with Playwright";
  delete process.env.DEBUG;
  delete process.env.PWDEBUG;
  const { chromium } = createRequire(import.meta.url)("playwright");
  const browser = await chromium.launch({ channel: "chrome" });
  try {
    await exercise(await browser.newPage({ serviceWorkers: "block" }), lab);
  } finally {
    await browser.close();
  }
  console.log("Customer signup, key rotation, pricing, funding, paid trial, usage, logout and responsive layouts passed.");
} catch {
  // Playwright diagnostics may include form values or authorization headers.
  console.error("Customer portal smoke failed during " + step);
  process.exitCode = 1;
}
