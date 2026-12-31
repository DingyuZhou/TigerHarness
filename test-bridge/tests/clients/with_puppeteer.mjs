// What a tester does with Puppeteer, for test_live_for_real.py: as
// with_playwright.py. `node with_puppeteer.mjs FOLDER ADDRESS SITE`, where
// FOLDER/node_modules has puppeteer-core.
import {createRequire} from "node:module";
import {pathToFileURL} from "node:url";

const [folder, address, site] = process.argv.slice(2);
const at = createRequire(`${folder}/x.js`).resolve("puppeteer-core");
const {default: puppeteer} = await import(pathToFileURL(at));

const browser = await puppeteer.connect({browserURL: address, defaultViewport: null});
const seen = {pages: (await browser.pages()).length, console: [], network: []};
const page = await browser.newPage();
await page.setViewport({width: 1000, height: 700});
page.on("console", (x) => seen.console.push([x.type(), x.text()]));
page.on("response", (x) => seen.network.push([
  x.request().method(), x.url().replace(site, ""), x.status(),
  x.request().resourceType()]));
page.on("dialog", (x) => x.accept());

const words = (what) => page.$eval(what, (x) => x.innerText);
await page.goto(site);
seen.title = await page.title();
seen.text = await words("body");
await page.click("aria/Edit Bodo Marrowick");
seen.clicked = await words("#form-title");
await page.click("[name=city]", {count: 3});
await page.type("[name=city]", "Lanner \u4e16");
seen.typed = await page.$eval("[name=city]", (x) => x.value);
await Promise.all([
  page.waitForResponse((x) => x.url().endsWith("/customers/rows")),
  page.click("#save")]);
await page.waitForFunction(() => document.body.innerText.includes("Lanner \u4e16"));
seen.saved = await words("#message");
await page.evaluate(() => { console.log("hello", 7); console.error("oh"); });
seen.dialog = await page.evaluate(() => confirm("Sure?"));
const picture = Buffer.from(await page.screenshot({fullPage: true}));
seen.picture = [picture.readUInt32BE(16), picture.readUInt32BE(20)];
const [popup] = await Promise.all([
  new Promise((done) => page.once("popup", done)),
  page.evaluate(() => { window.open("/customers"); })]);
await popup.waitForSelector("#rows");
seen.tab = [popup.url().replace(site, ""), await popup.title()];
seen.big = (await page.evaluate(() => "x".repeat(12000000))).length;
await popup.close();
await page.close();
await browser.disconnect();
console.log(JSON.stringify(seen));
