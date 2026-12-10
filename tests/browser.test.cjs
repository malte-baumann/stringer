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
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit
from flask import request
from werkzeug.serving import make_server
from stringer import create_app
from tests.oidc_provider import AUTH_CONFIG, ISSUER, TestProvider

work = Path(os.environ["STRINGER_TEST_WORK"])
app = create_app({
    **AUTH_CONFIG,
    "DATABASE": work / "stringer.sqlite",
    "SECRET_KEY": "browser-test-key",
    "PUBLIC_ORIGIN": "http://127.0.0.1",
    "PAYPAL_USERNAME": "ClubStringer",
    "LOCAL_MAIL_DIRECTORY": work / "mail",
    "SMTP_HOST": None,
})

@app.after_request
def simulate_google_redirect(response):
    if request.endpoint == "start_sign_in" and response.status_code == 302:
        authorization = urlsplit(response.location)
        assert authorization.geturl().startswith(f"{ISSUER}/auth?")
        query = parse_qs(authorization.query)
        assert query["kc_idp_hint"] == ["google"]
        response.location = query["redirect_uri"][0] + "?" + urlencode({
            "state": query["state"][0],
            "code": query["nonce"][0],
        })
    return response

server = make_server("127.0.0.1", 0, app)
app.config["PUBLIC_ORIGIN"] += f":{server.server_port}"
print(app.config["PUBLIC_ORIGIN"], flush=True)
with patch("requests.sessions.Session.send", side_effect=TestProvider().send):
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
  await page.getByRole("link", { name: "Mit Google anmelden" }).click();
  await page.getByRole("heading", { name: "Besaitungsaufträge" }).waitFor();

  await page.getByRole("link", { name: "Preise" }).click();
  await page.getByLabel("Name der Saite").fill("Club string");
  await page.getByLabel("Preis für Erwachsene").fill("17,50");
  await page.getByRole("button", { name: "Saite hinzufügen" }).click();

  await page.getByRole("link", { name: "Aufträge", exact: true }).click();
  await page.getByRole("link", { name: "Schläger annehmen" }).click();
  await page.getByLabel("Vorname").fill("Mia");
  await page.getByLabel("Nachname").fill("PrivateSurname");
  await page.getByLabel("Saite (optional)").selectOption({ label: "Club string" });
  await page.getByText("17,50\u00a0€").waitFor();
  await page.getByLabel("Kinderpreis").check();
  await page.getByText("15,00\u00a0€").waitFor();
  await page.getByRole("button", { name: "Auftrag speichern" }).click();
  await page.getByText("Auftrag #1", { exact: true }).waitFor();
  const qr = page.getByRole("img", { name: "QR-Code zum Schlägerstatus" });
  assert.equal(await qr.evaluate((img) => img.complete || new Promise((resolve) => {
    img.addEventListener("load", () => resolve(true), { once: true });
    img.addEventListener("error", () => resolve(false), { once: true });
  })), true);
  assert.ok(await qr.evaluate((img) => img.naturalWidth > 0));
  const ownerUrl = await page.getByRole("link", { name: "Statusseite öffnen" }).getAttribute("href");
  await owner.goto(ownerUrl);
  await owner.getByRole("heading", { name: "Angenommen", exact: true }).waitFor();
  const paypal = owner.getByRole("link", { name: "Mit PayPal bezahlen" });
  const alternative = owner.getByText("Alternativ per Wero oder in Bar", { exact: true });
  assert.equal(await paypal.getAttribute("href"), "https://paypal.me/ClubStringer/15.00");
  await alternative.waitFor();
  assert.equal(await owner.getByRole("link", { name: /Wero/ }).count(), 0);
  assert.equal(await owner.getByText("PrivateSurname").count(), 0);
  await owner.getByLabel("E-Mail-Adresse für die Abholbenachrichtigung").fill("mia@example.com");
  await owner.getByRole("button", { name: "Mich benachrichtigen" }).click();
  await owner.getByText("Du erhältst eine E-Mail, sobald dein Schläger abholbereit ist.").waitFor();
  await page.getByRole("button", { name: "Als abholbereit markieren" }).click();
  await page.getByText("Abholbenachrichtigung gesendet.").waitFor();
  const files = await readdir(join(work, "mail"));
  assert.deepEqual(files, ["pickup-1.eml"]);
  assert.match(await readFile(join(work, "mail", files[0]), "utf8"), /To: mia@example\.com/);
  await owner.reload();
  await owner.getByRole("heading", { name: "Abholbereit" }).waitFor();
  const markReturned = page.getByRole("button", { name: "Als abgeholt markieren" });
  assert.equal(await markReturned.isDisabled(), true);
  await page.getByRole("button", { name: "Als bezahlt markieren" }).click();
  await page.getByText("Bezahlt", { exact: true }).waitFor();
  await owner.reload();
  await owner.getByText("bezahlt", { exact: true }).waitFor();
  assert.equal(await paypal.count(), 0);
  assert.equal(await alternative.count(), 0);
  await page.getByRole("link", { name: "Finanzen" }).click();
  const payment = page.getByRole("region", { name: "Einnahmen aus Besaitungen" }).getByRole("listitem");
  await payment.getByText("15,00\u00a0€", { exact: true }).waitFor();
  await payment.getByText(/Bezahlt am/).waitFor();
  await payment.getByRole("link", { name: "Mia PrivateSurname" }).click();
  assert.equal(await markReturned.isEnabled(), true);
  await markReturned.click();
  await page.getByText("Abgeholt", { exact: true }).first().waitFor();
  assert.equal((await owner.reload()).status(), 410);

  await page.getByRole("link", { name: "Aufträge", exact: true }).click();
  await page.getByRole("link", { name: "Schläger annehmen" }).click();
  await page.getByLabel("Vorname").fill("Mi");
  await page.getByRole("button", { name: "Mia PrivateSurname" }).click();
  assert.equal(await page.getByLabel("Vorname").inputValue(), "Mia");
  assert.equal(await page.getByLabel("Nachname").inputValue(), "PrivateSurname");
  await page.getByRole("group", { name: "Schläger 1" }).getByLabel("Besaitungshärte").fill("10");
  const addRacket = page.getByRole("button", { name: "Weiteren Schläger hinzufügen" });
  await addRacket.click();
  const secondRacket = page.getByRole("group", { name: "Schläger 2" });
  await secondRacket.getByLabel("Saite (optional)").selectOption({ label: "Club string" });
  await secondRacket.getByLabel("Besaitungshärte").fill("11");
  await secondRacket.getByText("17,50\u00a0€").waitFor();
  await addRacket.click();
  await page.getByRole("group", { name: "Schläger 3" }).waitFor();
  await page.getByRole("button", { name: "Letzten Schläger entfernen" }).click();
  await page.getByRole("button", { name: "Auftrag speichern" }).click();
  await page.getByText("Auftrag #2", { exact: true }).waitFor();
  const rackets = page.getByRole("region", { name: "Schläger", exact: true });
  await rackets.getByText("Saite offen · 10 Kg").waitFor();
  await rackets.getByText("Club string · 11 Kg").waitFor();
  const orderUrl = await page.getByRole("link", { name: "Statusseite öffnen" }).getAttribute("href");
  await owner.goto(orderUrl);
  await owner.getByRole("list", { name: "Schläger im Auftrag" }).getByText("Schläger 2").waitFor();
  await page.getByRole("button", { name: "Schläger 1 als besaitet markieren" }).click();
  await owner.reload();
  await owner.getByText("Besaitet", { exact: true }).waitFor();
  await page.getByRole("link", { name: "Aufträge", exact: true }).click();
  const workQueue = page.getByRole("region", { name: /Zu besaiten/ });
  assert.equal(await workQueue.getByRole("link", { name: /Auftrag #/ }).count(), 1);
  await workQueue.getByRole("link", { name: /Auftrag #2.*1\/2 besaitet/ }).waitFor();

  await page.getByRole("link", { name: "Finanzen" }).click();
  await page.getByLabel("Gezahlter Betrag").fill("24,90");
  await page.getByRole("button", { name: "Kauf speichern" }).click();
  const [year, month] = (await page.getByLabel("Datum", { exact: true }).inputValue()).split("-");
  const yearSelect = page.getByLabel("Jahr", { exact: true });
  const filterToggle = page.getByText(/^Zeitraum filtern/);
  assert.equal(await yearSelect.isVisible(), false);
  assert.equal(await page.locator("details").evaluate((element) => getComputedStyle(element).borderTopWidth), "0px");
  await filterToggle.click();
  assert.equal(await yearSelect.inputValue(), "");
  const years = await yearSelect.getByRole("option").allTextContents();
  assert.deepEqual(years, ["Alle Jahre", ...Array.from({ length: 6 }, (_, index) => String(Number(year) - index))]);
  await yearSelect.selectOption(year);
  await page.getByLabel("Monat", { exact: true }).selectOption(String(Number(month)));
  await page.getByRole("button", { name: "Filtern" }).click();
  await filterToggle.click();
  assert.equal(await yearSelect.isVisible(), false);
  assert.match(await filterToggle.textContent(), new RegExp(year));
  assert.equal(await page.locator(".spend-total").textContent(), "24,90\u00a0€");
  await page.getByRole("heading", { name: "Einnahmen und Ausgaben" }).waitFor();
  await page.getByText("-9,90\u00a0€", { exact: true }).waitFor();
  await page.getByRole("link", { name: "Mia PrivateSurname" }).waitFor();
  await page.getByRole("link", { name: "Bearbeiten", exact: true }).click();
  await page.getByRole("heading", { name: "Kauf bearbeiten" }).waitFor();
  assert.equal(await page.getByLabel("Gezahlter Betrag").inputValue(), "24,90");
  await page.getByLabel("Gezahlter Betrag").fill("20,50");
  await page.getByLabel("Notiz").fill("Neue Saitenrolle");
  await page.getByRole("button", { name: "Änderungen speichern" }).click();
  assert.equal(new URL(page.url()).searchParams.get("year"), year);
  assert.equal(new URL(page.url()).searchParams.get("month"), String(Number(month)));
  assert.equal(await page.locator(".spend-total").textContent(), "20,50\u00a0€");
  await page.getByText("Neue Saitenrolle", { exact: true }).waitFor();
  await page.getByRole("link", { name: "Gesamt anzeigen" }).click();
  assert.equal(new URL(page.url()).search, "");
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));

  await page.getByRole("link", { name: "Verlauf" }).click();
  await page.getByRole("heading", { name: "Besaitungsverlauf" }).waitFor();
  const statistics = page.getByRole("region", { name: "Schläger pro Person" });
  await statistics.getByText("Mia PrivateSurname", { exact: true }).waitFor();
  await statistics.getByText("2 Schläger", { exact: true }).waitFor();
  assert.equal(await yearSelect.isVisible(), false);
  await filterToggle.click();
  await yearSelect.selectOption(String(Number(year) - 1));
  await page.getByRole("button", { name: "Filtern" }).click();
  await page.getByText("In diesem Zeitraum wurden keine Schläger besaitet.").waitFor();
  await page.getByRole("link", { name: "Gesamt anzeigen" }).click();
  await statistics.getByText("2 Schläger", { exact: true }).waitFor();
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
  await page.getByRole("button", { name: "Abmelden" }).click();
  await page.getByRole("link", { name: "Mit Google anmelden" }).waitFor();
  assert.deepEqual(pageErrors, []);
});
