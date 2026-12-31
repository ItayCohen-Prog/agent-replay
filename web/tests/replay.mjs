import assert from "node:assert/strict";
import { chromium } from "playwright-core";

const browser = await chromium.launch({ executablePath: process.env.REPLAY_CHROMIUM });
try {
  const page = await browser.newPage({ viewport: { width: 1360, height: 910 } });
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("response", (response) => {
    if (response.status() >= 400 && response.url().includes("/api/")) errors.push(response.url());
  });
  const button = (name) => page.getByRole("button", { name });
  const link = (name) => page.getByRole("link", { name, exact: true });
  await page.goto(process.argv[2] + "/#/replay");
  await button(/Failed tests/).click();
  await page.getByText("Suggested rule").waitFor();
  await page.getByText("Apply the coupon floor").waitFor();
  await page.evaluate(() => document.fonts.ready);
  if (process.env.REPLAY_SCREENSHOT) await page.screenshot({ path: process.env.REPLAY_SCREENSHOT });
  const build = page.locator("article").filter({ hasText: "Investigate a long build" });
  await build.getByText(/FAILED test_build.py::job_1$/).waitFor();
  await build.getByRole("button", { name: "Show 11 more" }).click();
  await build.getByRole("button", { name: "Next hits" }).click();
  await build.getByText("13–14 of 14 hits").waitFor();
  await build.getByText(/FAILED test_build.py::job_14$/).waitFor();
  await build.getByRole("button", { name: "Create eval" }).last().click();
  assert.equal(await page.getByRole("dialog").locator("textarea").inputValue(), "Investigate job 14.");
  await button("Close editor").click();
  await build.getByRole("button", { name: "Previous hits" }).click();
  await build.getByText("1–12 of 14 hits").waitFor();
  await page.getByLabel("Source", { exact: true }).selectOption("codex");
  await link("Make tests pass").waitFor();
  await button("Create eval").first().click();
  await page.getByLabel("Required answer text", { exact: false }).fill(" Verified ");
  const download = page.waitForEvent("download");
  await button("Download task").click();
  await (await download).saveAs(process.argv[3]);
  await button("Close editor").click();
  await link("Make tests pass").click();
  await page.waitForURL(/#\/browse\/codex%3Afixture-tests\?seq=2/);
  await page.getByText("Make the unit tests pass.", {exact:true}).first().waitFor();
  await link("Replay").click();
  await link("Eval runs").click();
  await button("Inspect trials").click();
  await page.getByText("All checks passed").waitFor();
  await page.getByText("Reproducibility details").click();
  await page.getByText("Adapter", { exact: false }).first().waitFor();
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
