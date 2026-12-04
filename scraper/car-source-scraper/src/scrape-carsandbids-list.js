// Read one Cars & Bids index page and return the listings on it.
//
// Not a search for a car somebody already chose -- this is where the car
// comes from. /past-auctions/ carries a complete gallery and a real sold
// price on every entry, which is the one hook this channel has that cannot
// be argued with: "it sold for eighteen and a half" is a dated fact about
// a specific car, not an estimate.
//
// Deliberately dumb about which car is good. It returns what is on the
// page, with the price parsed out, and the choosing happens in Python
// where it can be tested without a browser. The only judgement here is
// scrolling far enough, because these pages load on scroll and a shallow
// pass returns the same dozen cars every day -- which, with a dedupe
// against everything already built, is a pipeline that stops finding
// anything within a fortnight.
//
//   node src/scrape-carsandbids-list.js --page=past-auctions --out-json=...
import fs from "fs/promises";
import path from "path";
import puppeteer from "puppeteer-extra";
import StealthPlugin from "puppeteer-extra-plugin-stealth";

puppeteer.use(StealthPlugin());

const LAUNCH_ARGS = [
  "--no-sandbox",
  "--disable-setuid-sandbox",
  "--disable-blink-features=AutomationControlled",
  "--disable-infobars",
  "--window-size=1440,1200",
];

// The index pages worth reading, by the name you pass in. Anything else
// is refused rather than guessed at: a typo that silently loaded the home
// page would return a handful of cars every day and look like a site that
// had stopped publishing.
const PAGES = {
  "past-auctions": "https://carsandbids.com/past-auctions/",
  "trending-auctions": "https://carsandbids.com/trending-auctions/",
  "featured-auctions": "https://carsandbids.com/featured-auctions/",
  "notable-results": "https://carsandbids.com/notable-results/",
};

function argValue(name, fallback = null) {
  const prefix = `--${name}=`;
  const match = process.argv.find((arg) => arg.startsWith(prefix));
  return match ? match.slice(prefix.length) : fallback;
}

function chromeExecutableOverride() {
  return process.env.PUPPETEER_EXECUTABLE_PATH || process.env.CHROME_PATH || undefined;
}

async function autoScroll(page, rounds, delayMs) {
  for (let index = 0; index < rounds; index += 1) {
    await page.evaluate(() => window.scrollBy(0, window.innerHeight * 0.9));
    await new Promise((resolve) => setTimeout(resolve, delayMs));
  }
}

async function collect(page, url, timeoutMs, rounds) {
  await page.goto(url, { waitUntil: "networkidle2", timeout: timeoutMs });
  await page.waitForSelector("a[href*='/auctions/']", { timeout: 30000 });
  await autoScroll(page, rounds, 450);

  return page.evaluate(() => {
    const results = [];
    const seen = new Set();
    for (const anchor of Array.from(document.querySelectorAll("a[href*='/auctions/']"))) {
      const raw = anchor.href.startsWith("http")
        ? anchor.href
        : `https://carsandbids.com${anchor.getAttribute("href")}`;
      const href = raw ? raw.split("?")[0] : raw;
      if (!href || seen.has(href)) continue;
      seen.add(href);
      // The card around the link, which is where the price and the
      // subtitle live -- the anchor itself is often just the photo.
      const card = anchor.closest("article, li, div");
      const text = (card?.innerText || anchor.innerText || "").replace(/\s+/g, " ").trim();
      const title = (anchor.innerText || "").replace(/\s+/g, " ").trim();
      results.push({ url: href, title, text });
    }
    return results;
  });
}

async function main() {
  const pageName = argValue("page", "past-auctions");
  const outJson = argValue("out-json");
  const timeoutMs = Number(argValue("timeout-ms", "90000")) || 90000;
  const rounds = Number(argValue("scroll-rounds", "14")) || 14;
  const url = PAGES[pageName];
  if (!url) {
    throw new Error(`--page must be one of ${Object.keys(PAGES).join(", ")}, not ${pageName}`);
  }
  if (!outJson) throw new Error("--out-json is required.");

  const browser = await puppeteer.launch({
    headless: "new",
    executablePath: chromeExecutableOverride(),
    args: LAUNCH_ARGS,
  });
  let result = { page: pageName, url, listings: [], ok: false, error: "" };
  try {
    const tab = await browser.newPage();
    await tab.setUserAgent(
      "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    );
    await tab.setExtraHTTPHeaders({ "Accept-Language": "en-US,en;q=0.9" });
    await tab.setViewport({ width: 1440, height: 1200, deviceScaleFactor: 1 });
    const listings = await collect(tab, url, timeoutMs, rounds);
    result = { page: pageName, url, listings, ok: listings.length > 0, error: "" };
  } catch (err) {
    // Fails open with the reason, the way the other scrapers do: the
    // caller decides whether an empty page is fatal, and it has other
    // pages it can try.
    result.error = String(err && err.message ? err.message : err);
  } finally {
    await browser.close();
  }

  await fs.mkdir(path.dirname(path.resolve(outJson)), { recursive: true });
  await fs.writeFile(path.resolve(outJson), JSON.stringify(result, null, 2), "utf8");
  process.stderr.write(
    `[list] ${pageName}: ${result.listings.length} listing(s)` +
    (result.error ? ` (${result.error})` : "") + "\n"
  );
}

main().catch((err) => {
  console.error(err.message);
  process.exitCode = 1;
});
