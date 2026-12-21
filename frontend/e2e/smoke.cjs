// Browser smoke test of the built dashboard (frontend/dist) against a running API with SYNTHETIC data.
// Run by backend/tests/test_ui_smoke.py (which starts the API and seeds the data); it can also be run by hand:
//   BASE_URL=http://127.0.0.1:8765 API_TOKEN=... node frontend/e2e/smoke.cjs
// Exit codes: 0 = all checks passed, 1 = a check failed, 77 = no browser available (skipped).
const { chromium } = require("playwright");

const BASE = process.env.BASE_URL;
const TOKEN = process.env.API_TOKEN;
const OPERATOR = "Нұрлан Сәрсенов"; // non-Latin-1 on purpose: regression test for the X-Operator header bug
const checks = [];
const problems = [];

function check(name, cond, detail = "") {
  checks.push({ name, ok: !!cond });
  if (!cond) problems.push(`${name}${detail ? " — " + detail : ""}`);
}

async function appears(page, selector, timeout = 10000) {
  try { await page.locator(selector).first().waitFor({ state: "visible", timeout }); return true; } catch { return false; }
}

async function api(path, init = {}) {
  const r = await fetch(BASE + path, { ...init, headers: { Authorization: `Bearer ${TOKEN}`, "X-Operator": encodeURIComponent(OPERATOR), "Content-Type": "application/json", ...(init.headers || {}) } });
  return r.json();
}

(async () => {
  let browser;
  try {
    browser = await chromium.launch();
  } catch (e) {
    console.log("SKIP: cannot launch a browser:", String(e).split("\n")[0]);
    process.exit(77);
  }
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const consoleErrors = [];
  const failedRequests = [];
  page.on("pageerror", (e) => consoleErrors.push("pageerror: " + e.message));
  page.on("console", (m) => m.type() === "error" && consoleErrors.push("console: " + m.text()));
  page.on("response", (r) => { if (r.status() >= 400 && r.url().includes("/api/") && ![401].includes(r.status())) failedRequests.push(`${r.status()} ${r.url()}`); });
  const nav = (name) => page.getByRole("navigation", { name: "main" }).getByRole("link", { name }).or(page.getByRole("navigation", { name: "main" }).getByRole("button", { name }));

  // ---- login: wrong token is refused, right token + Cyrillic/Kazakh operator name works --------------------------------
  await page.goto(BASE + "/");
  await page.locator("input[type=password]").fill("this-is-a-wrong-token-123");
  await page.locator("input:not([type=password])").first().fill(OPERATOR);
  await page.locator("button[type=submit]").click();
  await page.waitForTimeout(800);
  check("wrong token does not log in", await page.locator("input[type=password]").count() === 1);
  consoleErrors.length = 0; // the browser logs the deliberate 401 above; everything after this point must be clean
  await page.locator("input[type=password]").fill(TOKEN);
  await page.locator("button[type=submit]").click();
  await page.getByRole("navigation", { name: "main" }).waitFor({ timeout: 10000 });
  check("login with a Kazakh operator name works (header is percent-encoded)", true);
  const stored = await page.evaluate(() => ({ session: JSON.stringify(sessionStorage), local: JSON.stringify(localStorage) }));
  check("token lives in sessionStorage only", !stored.local.includes(TOKEN) && stored.session.includes(TOKEN));

  // ---- overview ---------------------------------------------------------------------------------------------------------
  await page.waitForSelector("text=Шолу", { timeout: 10000 });
  check("overview shows KPI tiles", await appears(page, "text=Барлық кандидат"));
  check("dry-run is visible in the header (no real sending)", await appears(page, "text=dry-run"));
  // Kaspi 48h reply timer: every seeded candidate wrote to us and nobody answered yet, so all are on the list
  check("overview lists candidates waiting for a first Kaspi reply", await appears(page, "[data-testid=deadline-list] li"));
  check("the timer says it is an estimate (we cannot read Kaspi's real timer)", await appears(page, "[data-testid=deadline-list] >> text=болжам"));

  // ---- hostile candidate text is inert ---------------------------------------------------------------------------------
  await nav("Кандидаттар").click();
  await page.getByPlaceholder(/./).first().fill("Хакер").catch(() => {});
  await page.waitForTimeout(900);
  await page.locator("tbody tr", { hasText: "Хакер" }).first().click();
  await page.waitForSelector("text=Әңгіме", { timeout: 10000 });
  await page.waitForTimeout(500);
  const xss = await page.evaluate(() => ({ flag: window.__xss, img: document.querySelectorAll("img[src='x']").length, scripts: [...document.querySelectorAll("main script, #root script")].length }));
  check("script/img payload from a candidate does not execute", xss.flag === undefined && xss.img === 0 && xss.scripts === 0, JSON.stringify(xss));
  check("payload is shown as plain text", await appears(page, "text=<img src=x"));
  check("candidate text is labelled untrusted", await appears(page, "text=сенімсіз"));

  // ---- Kaspi timer: the operator syncs the estimate with the countdown in the Kaspi app ------------------------------------
  const hacker = (await api("/api/candidates?q=" + encodeURIComponent("Хакер"))).items[0];
  check("a fresh candidate starts as an estimate", hacker && hacker.reply_deadline && hacker.reply_deadline.source !== "operator", JSON.stringify(hacker && hacker.reply_deadline));
  check("candidate page offers to sync the timer with the Kaspi app", await appears(page, "text=Санауышты Kaspi қолданбасымен сәйкестендіру"));
  await page.getByLabel("Қалған сағат").fill("100"); // more than the window: the button stays disabled
  check("sync button is disabled for a value above the window", await page.getByRole("button", { name: "Сәйкестендіру" }).isDisabled());
  await page.getByLabel("Қалған сағат").fill("10.5");
  await page.getByRole("button", { name: "Сәйкестендіру" }).click();
  await page.waitForFunction(async ([id, tok]) => {
    const r = await fetch("/api/candidates/" + id, { headers: { Authorization: `Bearer ${tok}` } });
    const j = await r.json();
    return j.candidate.reply_deadline && j.candidate.reply_deadline.source === "operator";
  }, [hacker.candidate_id, TOKEN], { timeout: 8000 }).catch(() => {});
  const synced = (await api("/api/candidates/" + hacker.candidate_id)).candidate.reply_deadline;
  check("syncing from the UI stores the operator's value", synced && synced.source === "operator" && Math.abs(synced.hours_left - 10.5) < 0.1, JSON.stringify(synced));
  check("the synced timer is shown without the 'estimate' wording on the candidate header", await appears(page, "text=Оператор Kaspi қолданбасындағы санауышпен сәйкестендірді"));

  // ---- approvals: a human approves one draft -----------------------------------------------------------------------------
  await nav("Бекіту").click();
  await page.waitForSelector("[role=tab]", { timeout: 10000 });
  const before = (await api("/api/outbox?state=PENDING_APPROVAL")).length;
  check("seeded drafts are waiting for approval", before >= 1, `pending=${before}`);
  const firstCard = page.locator("button", { hasText: /^Бекіту$/ }).first();
  await firstCard.waitFor({ state: "visible", timeout: 10000 });
  await firstCard.click();
  await page.waitForFunction(async ([b, tok]) => {
    const r = await fetch("/api/outbox?state=PENDING_APPROVAL", { headers: { Authorization: `Bearer ${tok}` } });
    return (await r.json()).length < b;
  }, [before, TOKEN], { timeout: 8000 }).catch(() => {});
  const after = (await api("/api/outbox?state=PENDING_APPROVAL")).length;
  check("approving through the UI moves exactly one draft out of the queue", after === before - 1, `${before} -> ${after}`);

  // ---- dangerous actions need typing the word -----------------------------------------------------------------------------
  await nav("Баптаулар").click();
  await page.waitForSelector("text=Нақты жіберу", { timeout: 10000 });
  const armBtn = page.getByRole("button", { name: "Live қосу" });
  check("Live cannot be armed from the UI while the .env key is off", await armBtn.isDisabled());
  check("the UI explains the first key", await appears(page, "text=ALLOW_LIVE_SENDING=true"));
  await page.getByRole("button", { name: /^Автомат/ }).click();
  const dlg = page.getByRole("dialog");
  await dlg.waitFor();
  const confirmBtn = dlg.getByRole("button", { name: "Автомат" });
  check("AUTO mode: confirm disabled until the word is typed", await confirmBtn.isDisabled());
  await dlg.locator("input").fill("AUT");
  check("AUTO mode: still disabled with a partial word", await confirmBtn.isDisabled());
  await dlg.locator("input").fill("AUTO");
  check("AUTO mode: enabled after typing AUTO", await confirmBtn.isEnabled());
  await dlg.getByRole("button", { name: "Болдырмау" }).click();
  check("cancelling leaves the mode unchanged", (await api("/api/settings")).mode !== "AUTO");

  // ---- emergency stop ------------------------------------------------------------------------------------------------------
  await page.getByRole("button", { name: /Төтенше тоқтату$/ }).first().click();
  await page.getByRole("alert").waitFor({ timeout: 8000 });
  check("emergency stop shows a banner and the API agrees", (await api("/api/overview")).system.emergency_stop === true);
  await page.getByRole("button", { name: "Төтенше тоқтатуды алу" }).first().click();
  const clear = page.getByRole("dialog");
  await clear.waitFor();
  check("clearing emergency stop asks for confirmation first", (await api("/api/overview")).system.emergency_stop === true);
  await clear.getByRole("button", { name: "Төтенше тоқтатуды алу" }).click();
  await page.waitForTimeout(1500);
  check("emergency stop cleared after the human confirmed", (await api("/api/overview")).system.emergency_stop === false);

  // ---- language switch + sign out ----------------------------------------------------------------------------------------
  await page.getByRole("group", { name: "language" }).getByRole("button", { name: "RU" }).click();
  check("UI switches to Russian", await appears(page, "nav[aria-label=main] >> text=Подтверждения"));
  await page.getByRole("button", { name: "Выйти" }).click();
  await page.locator("input[type=password]").waitFor();
  check("sign out returns to the login form and forgets the token", !(await page.evaluate(() => JSON.stringify(sessionStorage))).includes(TOKEN));

  check("no JavaScript errors in the console", consoleErrors.length === 0, consoleErrors.join(" | "));
  check("no failed API calls during the session", failedRequests.length === 0, failedRequests.join(" | "));

  await browser.close();
  console.log(JSON.stringify({ passed: checks.filter((c) => c.ok).length, total: checks.length, problems }, null, 1));
  process.exit(problems.length ? 1 : 0);
})().catch((e) => { console.log("FAILED with exception:", e && e.stack ? e.stack : e); process.exit(1); });
