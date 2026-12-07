const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { mkdtemp, readdir, readFile, rm } = require("node:fs/promises");
const { tmpdir } = require("node:os");
const { join } = require("node:path");
const { createInterface } = require("node:readline");
const { test } = require("node:test");
const { chromium } = require("playwright");

const start = `
import os
from pathlib import Path
from werkzeug.security import generate_password_hash
from werkzeug.serving import make_server
from stringer import create_app

work = Path(os.environ["STRINGER_TEST_WORK"])
app = create_app({
    "DATABASE": work / "stringer.sqlite",
    "SECRET_KEY": "browser-test-key",
    "PASSWORD_HASH": generate_password_hash("test-password"),
    "PUBLIC_ORIGIN": "http://127.0.0.1",
    "LOCAL_MAIL_DIRECTORY": work / "mail",
    "SMTP_HOST": None,
})
server = make_server("127.0.0.1", 0, app)
app.config["PUBLIC_ORIGIN"] += f":{server.server_port}"
print(app.config["PUBLIC_ORIGIN"], flush=True)
server.serve_forever()
`;

test("phone intake, pricing, QR signup, pickup email and link expiry", { timeout: 40_000 }, async (t) => {
  const work = await mkdtemp(join(tmpdir(), "stringer-browser-"));
  const app = spawn(process.env.PYTHON || "python", ["-c", start], {
    env: { ...process.env, STRINGER_TEST_WORK: work },
    stdio: ["ignore", "pipe", "inherit"],
  });
  t.after(async () => {
    if (app.exitCode === null && app.pid) {
      await new Promise((resolve) => {
        app.once("exit", resolve);
        app.kill();
      });
    }
    await rm(work, { recursive: true, force: true });
  });
  const lines = createInterface({ input: app.stdout });
  const [origin] = await new Promise((resolve, reject) => {
    app.once("error", reject);
    app.once("exit", () => reject(new Error("Stringer exited before the test finished.")));
    lines.once("line", (line) => resolve([line]));
  });
  lines.close();

  const browser = await chromium.launch({ executablePath: process.env.CHROME_EXECUTABLE || undefined });
  t.after(() => browser.close());
  const phone = { viewport: { width: 360, height: 780 }, isMobile: true, hasTouch: true };
  const page = await browser.newPage(phone);
  const owner = await browser.newPage(phone);
  const pageErrors = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));
  await page.goto(origin);
  await page.getByLabel("Password").fill("test-password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.getByRole("heading", { name: "Stringing queue" }).waitFor();

  await page.getByRole("link", { name: "Prices" }).click();
  await page.getByLabel("String name").fill("Club string");
  await page.getByLabel("Adult price").fill("17.50");
  await page.getByRole("button", { name: "Add string" }).click();

  await page.getByRole("link", { name: "Queue", exact: true }).click();
  await page.getByRole("link", { name: "Receive racket" }).click();
  await page.getByLabel("First name").fill("Mia");
  await page.getByLabel("Last name").fill("PrivateSurname");
  await page.getByLabel("String (optional)").selectOption({ label: "Club string" });
  await page.getByText("€17.50").waitFor();
  await page.getByLabel("Kids’ price").check();
  await page.getByText("€15.00").waitFor();
  await page.getByRole("button", { name: "Save job" }).click();
  await page.getByText("Tag #1", { exact: true }).waitFor();
  const qr = page.getByRole("img", { name: "QR code for the owner’s racket status" });
  assert.equal(await qr.evaluate((img) => img.complete || new Promise((resolve) => {
    img.addEventListener("load", () => resolve(true), { once: true });
    img.addEventListener("error", () => resolve(false), { once: true });
  })), true);
  assert.ok(await qr.evaluate((img) => img.naturalWidth > 0));
  const ownerUrl = await page.getByRole("link", { name: "Open owner page" }).getAttribute("href");
  await owner.goto(ownerUrl);
  await owner.getByRole("heading", { name: "Received", exact: true }).waitFor();
  assert.equal(await owner.getByText("PrivateSurname").count(), 0);
  await owner.getByLabel("Email for pickup notification").fill("mia@example.com");
  await owner.getByRole("button", { name: "Notify me" }).click();
  await owner.getByText("Email notification set.").waitFor();
  await page.getByRole("button", { name: "Mark ready for pickup" }).click();
  await page.getByText("Pickup email sent.").waitFor();
  const files = await readdir(join(work, "mail"));
  assert.deepEqual(files, ["pickup-1.eml"]);
  assert.match(await readFile(join(work, "mail", files[0]), "utf8"), /To: mia@example\.com/);
  await owner.reload();
  await owner.getByRole("heading", { name: "Ready for pickup" }).waitFor();
  await page.getByRole("button", { name: "Mark returned" }).click();
  await page.getByText("Returned", { exact: true }).first().waitFor();
  assert.equal((await owner.reload()).status(), 410);

  await page.getByRole("link", { name: "Queue", exact: true }).click();
  await page.getByRole("link", { name: "Receive racket" }).click();
  await page.getByLabel("First name").fill("Mi");
  await page.getByRole("button", { name: "Mia PrivateSurname" }).click();
  assert.equal(await page.getByLabel("First name").inputValue(), "Mia");
  assert.equal(await page.getByLabel("Last name").inputValue(), "PrivateSurname");

  await page.getByRole("link", { name: "Purchases" }).click();
  await page.getByLabel("Total paid").fill("24.90");
  await page.getByRole("button", { name: "Save purchase" }).click();
  await page.getByRole("link", { name: "This month" }).click();
  assert.equal(await page.locator(".spend-total").textContent(), "€24.90");
  await page.getByRole("heading", { name: "Purchases & income" }).waitFor();
  await page.getByText("-€9.90", { exact: true }).waitFor();
  await page.getByRole("link", { name: "Mia PrivateSurname" }).waitFor();
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));

  await page.getByRole("link", { name: "History" }).click();
  await page.getByRole("heading", { name: "Stringing history" }).waitFor();
  const statistics = page.getByRole("region", { name: "Rackets by owner" });
  await statistics.getByText("Mia PrivateSurname", { exact: true }).waitFor();
  await statistics.getByText("1 racket", { exact: true }).waitFor();
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
  assert.deepEqual(pageErrors, []);
});
