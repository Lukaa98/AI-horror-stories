import fs from "fs/promises";
import path from "path";
import { fileURLToPath } from "url";
import puppeteer from "puppeteer-extra";
import StealthPlugin from "puppeteer-extra-plugin-stealth";

puppeteer.use(StealthPlugin());

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const LAUNCH_ARGS = [
  "--no-sandbox",
  "--disable-setuid-sandbox",
  "--disable-blink-features=AutomationControlled",
  "--disable-infobars",
  "--window-size=1440,1200",
];

function argValue(name, fallback = null) {
  const prefix = `--${name}=`;
  const match = process.argv.find((arg) => arg.startsWith(prefix));
  return match ? match.slice(prefix.length) : fallback;
}

function chromeExecutableOverride() {
  return process.env.PUPPETEER_EXECUTABLE_PATH || process.env.CHROME_PATH || undefined;
}

function slugify(value) {
  return String(value || "asset")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "") || "asset";
}

async function ensureDir(dir) {
  await fs.mkdir(dir, { recursive: true });
}

async function autoScroll(page, steps = 10, delayMs = 500) {
  for (let index = 0; index < steps; index += 1) {
    await page.evaluate(() => {
      window.scrollBy(0, Math.max(window.innerHeight, 900));
    });
    await new Promise((resolve) => setTimeout(resolve, delayMs));
  }
  await page.evaluate(() => window.scrollTo(0, 0));
}

function extensionFromContentType(contentType, url = "") {
  const cleanUrl = url.split("?")[0].split("#")[0].toLowerCase();
  const urlExt = path.extname(cleanUrl);
  if ([".jpg", ".jpeg", ".png", ".webp"].includes(urlExt)) {
    return urlExt;
  }
  if (!contentType) return ".jpg";
  if (contentType.includes("png")) return ".png";
  if (contentType.includes("webp")) return ".webp";
  return ".jpg";
}

function normalizeMediaUrl(rawUrl, baseUrl) {
  if (!rawUrl) return null;
  const value = String(rawUrl).trim().replace(/&amp;/g, "&");
  if (!value || value.startsWith("data:")) return null;
  try {
    const normalized = new URL(value, baseUrl).href;
    return normalized.replace(
      /(cdn-cgi\/image\/[^/]*?)width=\d+/i,
      "$1width=1800"
    );
  } catch {
    return null;
  }
}

function normalizeAuctionUrl(rawUrl) {
  try {
    const url = new URL(String(rawUrl));
    return `${url.origin}${url.pathname}`;
  } catch {
    return String(rawUrl || "");
  }
}

function extractAuctionId(url) {
  const match = normalizeAuctionUrl(url).match(/\/auctions\/([^/?#]+)/i);
  return match ? match[1] : null;
}

function extractSearchTokens(value) {
  return String(value || "")
    .toLowerCase()
    .split(/[^a-z0-9+.-]+/i)
    .filter(Boolean);
}

function escapeRegExp(value) {
  return String(value).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function humanizeAuctionUrl(url) {
  const normalized = normalizeAuctionUrl(url);
  const slug = normalized.split("/").filter(Boolean).pop() || "";
  return slug
    .split("-")
    .map((part) => part ? part.charAt(0).toUpperCase() + part.slice(1) : part)
    .join(" ");
}

function buildSearchUrl({ make, model, startYear, endYear, sort = "10" }) {
  const url = new URL(`https://carsandbids.com/search/${slugify(make)}/${slugify(model)}`);
  if (startYear) url.searchParams.set("start_year", String(startYear));
  if (endYear) url.searchParams.set("end_year", String(endYear));
  if (sort) url.searchParams.set("csort", String(sort));
  return url.href;
}

function classifyCandidate(candidate, visualHighlight = "") {
  const haystack = [
    candidate.url,
    candidate.alt,
    candidate.anchorText,
    candidate.context,
    candidate.section,
    candidate.title,
    visualHighlight,
  ]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
  const labels = new Set(candidate.labels || []);
  const addIf = (label, patterns) => {
    if (patterns.some((pattern) => haystack.includes(pattern))) labels.add(label);
  };

  addIf("interior", ["interior", "cabin", "cockpit", "seat", "dashboard", "gauge"]);
  // "mechanical" is what Cars & Bids calls the engine bay, in the photo
  // section and in the image URL itself (/photos/mechanical/...). Without
  // it no listing on that site ever produced an engine photo, so a beat
  // written as "pop both hoods" was spoken over whatever was left.
  addIf("engine", ["engine", "mechanical", "frunk", "trunk", "bay"]);
  addIf("rear", [" rear", "taillight", "taillamp", "back ", "spoiler"]);
  addIf("front", [" front", "nose", "grille", "headlight", "bumper"]);
  addIf("wheel", ["wheel", "rim", "brake"]);
  addIf("detail", ["detail", "badge", "blade", "trim", "carbon", "light"]);
  addIf("highlight", visualHighlight ? [String(visualHighlight).toLowerCase()] : []);

  if (!labels.size) labels.add("exterior");
  if (!labels.has("interior") && !labels.has("engine")) labels.add("exterior");
  return { ...candidate, labels: Array.from(labels) };
}

function scoreCandidate(candidate, desiredLabels, queryTokens) {
  const haystack = [candidate.url, candidate.alt, candidate.anchorText, candidate.context, candidate.section]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
  const labels = new Set(candidate.labels || []);
  let score = 0;
  for (const label of desiredLabels) {
    if (labels.has(label)) score += 50;
  }
  if (labels.has("exterior")) score += 12;
  if (labels.has("interior")) score += 18;
  if (labels.has("engine")) score += 16;
  if (labels.has("rear")) score += 10;
  if (labels.has("front")) score += 10;
  if (labels.has("highlight")) score += 8;
  const matchedTokens = queryTokens.filter((token) => haystack.includes(token));
  score += matchedTokens.length * 14;
  if (queryTokens.length && matchedTokens.length === 0) score -= 35;
  score += Math.min(Number(candidate.width || 0), 2200) / 100;
  score += Math.min(Number(candidate.height || 0), 2200) / 120;
  if (/doug's take|related|recommended|shipping|carfax|seller q&a|comments/i.test(haystack)) score -= 80;
  if (/logo|avatar|icon|profile|thumbnail|dougscore|shipping|carfax|banner/i.test(haystack)) score -= 120;
  if (/\.svg(\?|#|$)/i.test(candidate.url || "")) score -= 120;
  if ((candidate.width || 0) < 320 || (candidate.height || 0) < 240) score -= 80;
  return score;
}

async function downloadImage(candidate, outDir, filenamePrefix) {
  const response = await fetch(candidate.url, {
    headers: {
      "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/128 Safari/537.36",
      Accept: "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
      Referer: candidate.auctionUrl,
    },
  });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  const contentType = response.headers.get("content-type") || "";
  if (!contentType.startsWith("image/")) throw new Error(`Not an image: ${contentType}`);
  const buffer = Buffer.from(await response.arrayBuffer());
  if (buffer.length < 20_000) throw new Error(`Too small: ${buffer.length} bytes`);
  const filename = `${filenamePrefix}${extensionFromContentType(contentType, candidate.url)}`;
  await fs.writeFile(path.join(outDir, filename), buffer);
  return {
    path: filename,
    url: candidate.url,
    labels: candidate.labels,
    section: candidate.section || null,
    width: candidate.width || null,
    height: candidate.height || null,
    bytes: buffer.length,
  };
}

async function collectAuctionEntries(page, searchUrl, queryTokens, startYear, endYear, limit = 6) {
  await page.goto(searchUrl, { waitUntil: "networkidle2", timeout: 90000 });
  await page.waitForSelector("a[href*='/auctions/']", { timeout: 30000 });
  // Cars & Bids search results load via infinite scroll, so a shallow scroll
  // only surfaces a handful of cards. Whether a same-relevance batch of
  // listings happens to have any seller-uploaded videos varies a lot, so
  // widening the pool (deeper scroll, higher limit) matters for video tests.
  await autoScroll(page, limit > 6 ? 20 : 6, 400);

  const entries = await page.evaluate(() => {
    const results = [];
    const seen = new Set();
    for (const anchor of Array.from(document.querySelectorAll("a[href*='/auctions/']"))) {
      const rawHref = anchor.href.startsWith("http")
        ? anchor.href
        : `https://carsandbids.com${anchor.getAttribute("href")}`;
      const href = rawHref ? rawHref.split("?")[0] : rawHref;
      if (seen.has(href)) continue;
      seen.add(href);
      const card = anchor.closest("article, li, div");
      const text = (card?.innerText || anchor.innerText || "").replace(/\s+/g, " ").trim();
      const title = anchor.innerText.replace(/\s+/g, " ").trim() || text.split("Watch")[0]?.trim() || href;
      results.push({ url: href, title, text });
    }
    return results;
  });

  const tokens = queryTokens.map((token) => token.toLowerCase()).filter(Boolean);
  return entries
    .map((entry) => {
      const haystack = `${entry.title} ${entry.text} ${entry.url}`.toLowerCase();
      const cleanedTitle = /sold for|bid to|featured/i.test(entry.title) ? humanizeAuctionUrl(entry.url) : entry.title;
      const titleYear = Number(
        (`${cleanedTitle} ${entry.url}`.match(/\b(19|20)\d{2}\b/) || [])[0] || 0
      );
      let score = 0;
      for (const token of tokens) {
        if (haystack.includes(token)) score += token.length > 2 ? 18 : 8;
      }
      if (tokens.length && haystack.includes(tokens.join(" "))) score += 45;
      if (titleYear && (!startYear || titleYear >= startYear) && (!endYear || titleYear <= endYear)) score += 28;
      if (titleYear && ((startYear && titleYear < startYear) || (endYear && titleYear > endYear))) score -= 180;
      const variantTokens = tokens.filter((token) =>
        ["v6", "v8", "v10", "v12", "plus", "performance", "gt", "gts", "gt3", "gt4", "rs", "rwd", "rws", "awd", "quattro", "spyder", "coupe"].includes(token)
      );
      for (const token of variantTokens) {
        if (!haystack.includes(token)) score -= 90;
      }
      if (/sold for|bid to|sold after|ended/i.test(entry.text)) score += 6;
      // Prefer a coupe/hardtop listing over a convertible/roadster one by
      // default -- a drop-top's own roofline/rear deck makes for a worse
      // establishing shot and (for models sold both ways) an inconsistent
      // silhouette across scenes. Only skip this when the request itself
      // asked for a convertible/spyder/roadster/cabriolet body style, or
      // when the model is convertible-only (has no matching hardtop
      // listings) -- this is a soft ranking penalty, not a hard filter, so
      // a convertible still wins if it's genuinely the only option.
      const wantsConvertible = tokens.some((token) =>
        ["convertible", "spyder", "roadster", "cabriolet", "cabrio", "drophead", "targa"].includes(token)
      );
      if (!wantsConvertible && /\b(convertible|spyder|roadster|cabriolet|cabrio|drophead)\b/i.test(haystack)) {
        score -= 30;
      }
      if (/spyder|convertible/i.test(haystack) && tokens.includes("coupe")) score -= 25;
      return { ...entry, title: cleanedTitle, titleYear: titleYear || null, score };
    })
    .sort((a, b) => b.score - a.score)
    .slice(0, limit);
}

// The listing page shows a handful of photographs. The gallery behind
// them holds all of them, tabbed Exterior / Interior / Mechanical / Docs,
// and only there do the image URLs carry the section they belong to.
//
// On one listing the page gave 50 images, 41 of which carried no section
// at all and so were classified as "exterior" by default. The same
// listing's gallery gave 102, properly sectioned, including 31 under
// mechanical -- which is where the engine bay lives, and why no build had
// ever shown one.
async function openPhotoGallery(page) {
  try {
    const opened = await page.evaluate(() => {
      // The hero is the biggest image on the page, and clicking it is
      // what opens the gallery. There is no button to look for.
      const biggest = Array.from(document.querySelectorAll("img"))
        .map((image) => ({ image, area: image.clientWidth * image.clientHeight }))
        .sort((a, b) => b.area - a.area)[0];
      if (!biggest?.area) return false;
      biggest.image.click();
      biggest.image.closest("a,button,[role=button]")?.click();
      return true;
    });
    if (!opened) return false;
    await new Promise((resolve) => setTimeout(resolve, 2500));
    await autoScroll(page, 10, 350);
    // Then each section in turn. The gallery loads as it is scrolled, and
    // Mechanical sits after Exterior and Interior: on a 170-photo listing
    // the scroll above never reached it, so a gallery that opened
    // correctly still yielded 276 exteriors and no engine bay at all.
    // Clicking the tab goes straight there, and the photos already loaded
    // stay in the page.
    for (const section of ["Exterior", "Interior", "Mechanical"]) {
      try {
        const hit = await page.evaluate((name) => {
          const match = Array.from(document.querySelectorAll("button, a, li, [role=tab]"))
            .find((node) => (node.innerText || "").replace(/\s+/g, " ").trim() === name);
          if (!match) return false;
          match.click();
          return true;
        }, section);
        if (!hit) continue;
        await new Promise((resolve) => setTimeout(resolve, 1500));
        await autoScroll(page, 14, 700);
        // Tag what is on screen under this tab. The URL cannot be
        // trusted for it: one listing's photos are filed under
        // /photos/exterior/ and /photos/mechanical/, the next listing's
        // are all under /photos/application/, which is not a section at
        // all. Which tab a photograph appears under is the site's own
        // answer to the question.
        await page.evaluate((name) => {
          window.__cnbSections = window.__cnbSections || {};
          for (const image of Array.from(document.querySelectorAll("img"))) {
            // Only what is actually shown: the other tabs' photos stay
            // in the page, hidden, and tagging those would file every
            // exterior under whichever tab was clicked last.
            if (!image.offsetParent || !image.clientHeight) continue;
            const source = image.currentSrc || image.src || "";
            if (source && !window.__cnbSections[source]) {
              window.__cnbSections[source] = name.toLowerCase();
            }
          }
        }, section);
      } catch {
        // One tab that will not open is not worth the gallery.
      }
    }
    // Did it actually open? The tab strip is the evidence.
    return await page.evaluate(() => /\bMechanical\b|\bAll Photos\b/i.test(
      document.body?.innerText || ""));
  } catch {
    return false;
  }
}

async function extractAuctionGallery(page, auctionUrl, visualHighlight) {
  await page.goto(auctionUrl, { waitUntil: "networkidle2", timeout: 90000 });
  await page.waitForSelector("img", { timeout: 30000 });
  await autoScroll(page, 12, 450);
  // Before the sweep below, so it sees every photograph rather than the
  // few the page puts on show. A listing whose gallery will not open is
  // still scraped, from the page, exactly as it was.
  const galleryOpened = await openPhotoGallery(page);

  const raw = await page.evaluate(() => {
    const headingText = (node) => {
      let current = node;
      while (current) {
        const heading = current.querySelector?.("h1,h2,h3,h4,strong");
        const text = heading?.innerText?.replace(/\s+/g, " ").trim();
        if (text) return text;
        current = current.parentElement;
      }
      return "";
    };

    const nextData = (() => {
      const node = document.querySelector("#__NEXT_DATA__");
      if (!node) return null;
      try {
        return JSON.parse(node.textContent || "{}");
      } catch {
        return null;
      }
    })();
    const auction =
      nextData?.props?.pageProps?.auction ||
      nextData?.props?.pageProps?.listing ||
      null;
    const bodyText = document.body?.innerText || "";
    let salePrice = auction?.salePrice || auction?.finalSalePrice || null;
    if (!salePrice) {
      const match = bodyText.match(/(?:Sold for|Bid to)\s+\$([\d,]+)/i);
      if (match) salePrice = Number(match[1].replace(/,/g, ""));
    }

    const candidates = [];
    const videoCandidates = [];
    const pushCandidate = (candidate) => {
      if (!candidate?.url || !/media\.carsandbids\.com|carsandbids\.com/i.test(candidate.url)) return;
      candidates.push(candidate);
    };

    for (const anchor of Array.from(document.querySelectorAll("a[href]"))) {
      const img = anchor.querySelector("img");
      if (!img) continue;
      const url = img.currentSrc || img.src || anchor.href || null;
      const container = anchor.closest("section, article, li, div");
      const context = container?.innerText?.replace(/\s+/g, " ").trim().slice(0, 320) || "";
      pushCandidate({
        url,
        alt: img.alt || "",
        anchorText: anchor.getAttribute("aria-label") || anchor.getAttribute("title") || anchor.innerText || "",
        anchorHref: anchor.href || anchor.getAttribute("href") || "",
        context,
        section: headingText(container),
        width: img.naturalWidth || img.width || 0,
        height: img.naturalHeight || img.height || 0,
        auctionUrl: location.href,
        auctionTitle: document.querySelector("h1")?.innerText?.trim() || document.title,
        title: document.querySelector("h1")?.innerText?.trim() || document.title,
      });
    }

    const seen = new Set();
    for (const img of Array.from(document.querySelectorAll("img"))) {
      const url = img.currentSrc || img.src || null;
      if (!url || seen.has(url)) continue;
      seen.add(url);
      const container = img.closest("section, article, li, div");
      const context = container?.innerText?.replace(/\s+/g, " ").trim().slice(0, 320) || "";
      pushCandidate({
        url,
        alt: img.alt || img.getAttribute("aria-label") || "",
        anchorText: img.closest("a")?.getAttribute("aria-label") || img.closest("a")?.getAttribute("title") || "",
        anchorHref: img.closest("a")?.href || img.closest("a")?.getAttribute("href") || "",
        context,
        section: headingText(container),
        width: img.naturalWidth || img.width || 0,
        height: img.naturalHeight || img.height || 0,
        auctionUrl: location.href,
        auctionTitle: document.querySelector("h1")?.innerText?.trim() || document.title,
        title: document.querySelector("h1")?.innerText?.trim() || document.title,
      });
    }

    const videoUrls = new Set();
    const addVideo = (url, node = null, contextOverride = "") => {
      if (!url || videoUrls.has(url)) return;
      if (!/cloudflarestream\.com|videodelivery\.net|\.m3u8(?:\?|$)|\.mp4(?:\?|$)/i.test(url)) return;
      videoUrls.add(url);
      const container = node?.closest?.("section, article, li, div") || node?.parentElement;
      // A player's own title/aria-label (or a sibling tab/caption element,
      // since Cars & Bids' video gallery is a tabbed list where each tab's
      // visible label sits next to, not inside, the active player) is far
      // more likely to carry the real clip label ("Cold Start", "Engine
      // Start") than the whole container's rendered text, which is often
      // just the listing's title repeated. Collect every specific signal
      // first and only fall back to the broader container text.
      const specificLabel = [
        node?.getAttribute?.("title"),
        node?.getAttribute?.("aria-label"),
        node?.getAttribute?.("alt"),
        node?.closest?.("a")?.getAttribute?.("title"),
        node?.closest?.("a")?.getAttribute?.("aria-label"),
        node?.closest?.("button")?.getAttribute?.("aria-label"),
        node?.previousElementSibling?.textContent,
        node?.nextElementSibling?.textContent,
      ].filter(Boolean).join(" ");
      const context = (
        contextOverride ||
        [specificLabel, container?.innerText].filter(Boolean).join(" | ")
      ).replace(/\s+/g, " ").trim().slice(0, 500);
      videoCandidates.push({
        url,
        context,
        section: headingText(container),
        title: document.querySelector("h1")?.innerText?.trim() || document.title,
      });
    };

    // Every image in the open gallery, with the section its own URL
    // names. These are the only candidates that can be told apart by
    // anything better than a guess.
    const tagged = window.__cnbSections || {};
    for (const image of Array.from(document.querySelectorAll("img"))) {
      const source = image.currentSrc || image.src || "";
      // The tab it was seen under first, and only then the URL, which on
      // some listings says "application" and means nothing.
      const found = /\/photos\/(exterior|interior|mechanical|docs)\//.exec(source);
      const section = tagged[source] || (found ? found[1] : "");
      if (!section) continue;
      pushCandidate({
        url: source,
        alt: image.alt || "",
        anchorText: "",
        anchorHref: "",
        context: section,
        section,
        title: document.querySelector("h1")?.innerText?.trim() || document.title,
      });
    }

    for (const node of Array.from(document.querySelectorAll(
      "iframe[src], video[src], video source[src], a[href], [data-video-id], [data-video-uid]"
    ))) {
      const url = node.src || node.href || node.getAttribute("src");
      addVideo(url, node);
      const uid = node.getAttribute("data-video-id") || node.getAttribute("data-video-uid");
      if (uid && /^[a-f0-9]{32}$/i.test(uid)) {
        addVideo(`https://videodelivery.net/${uid}/manifest/video.m3u8`, node);
      }
    }

    // Some Cars & Bids players are hydrated only after interaction. Their
    // Cloudflare Stream IDs still appear in the serialized page markup, with
    // multiple videos' JSON objects (each carrying its own "title") packed
    // close together. A fixed character window around the match can span
    // into a neighboring video's title, mislabeling e.g. an "Interior
    // Walkaround" clip as "Engine Start" just because it sits next to one.
    // Scope the context to the single JSON object enclosing the match
    // instead, by walking brace balance outward from the match position.
    const findEnclosingObject = (text, index) => {
      let start = index;
      let depth = 0;
      while (start > 0) {
        const ch = text[start];
        if (ch === "}") depth++;
        else if (ch === "{") {
          if (depth === 0) break;
          depth--;
        }
        start--;
      }
      let end = index;
      depth = 0;
      while (end < text.length) {
        const ch = text[end];
        if (ch === "{") depth++;
        else if (ch === "}") {
          if (depth === 0) { end++; break; }
          depth--;
        }
        end++;
      }
      return text.slice(start, end);
    };
    const markup = document.documentElement.innerHTML;
    const streamPattern = /https?:\\?\/\\?\/[^"'\\\s<>]*(?:cloudflarestream\.com|videodelivery\.net)[^"'\\\s<>]*/gi;
    for (const match of markup.matchAll(streamPattern)) {
      const rawUrl = match[0].replace(/\\u002F/gi, "/").replace(/\\\//g, "/").replace(/&amp;/g, "&");
      const enclosing = findEnclosingObject(markup, match.index);
      const context = (enclosing.length <= 4000 ? enclosing : match[0])
        .replace(/<[^>]+>/g, " ")
        .replace(/\\u002F/gi, "/")
        .replace(/\\\//g, "/")
        .replace(/\s+/g, " ");
      addVideo(rawUrl, null, context);
    }
    return {
      pageMeta: {
        title: auction?.title || document.querySelector("h1")?.innerText?.trim() || document.title,
        year: auction?.year || null,
        make: auction?.make || null,
        model: auction?.model || null,
        salePrice: salePrice || null,
        saleType: salePrice ? (/(sold for)/i.test(bodyText) ? "sold" : "bid_to") : null,
        location: auction?.location || null,
      },
      candidates,
      videoCandidates,
    };
  });

  return {
    galleryOpened,
    pageMeta: raw.pageMeta,
    candidates: raw.candidates
      .map((candidate) => ({
        ...candidate,
        url: normalizeMediaUrl(candidate.url, auctionUrl),
        anchorHref: normalizeAuctionUrl(candidate.anchorHref || ""),
      }))
      .filter((candidate) => candidate.url)
      .filter((candidate) => /media\.carsandbids\.com/i.test(candidate.url))
      .map((candidate) => classifyCandidate(candidate, visualHighlight)),
    videoCandidates: raw.videoCandidates
      .map((candidate) => {
        const haystack = `${candidate.section || ""} ${candidate.context || ""}`.toLowerCase();
        let type = "video";
        if (/cold\s*start|coldstart|engine\s*start|start[\s-]?up|start(?:up)?\s*(?:video|sound)/i.test(haystack)) type = "cold_start";
        else if (/\b(?:rev|revving|exhaust|engine sound)\b/i.test(haystack)) type = "engine_sound";
        else if (/walkaround|walk-around/i.test(haystack)) type = "walkaround";
        return {
          ...candidate,
          url: String(candidate.url || "").replace(/\\u002F/gi, "/").replace(/\\\//g, "/"),
          thumbnail_url: String(candidate.url || "").replace(/\\u002F/gi, "/").replace(/\\\//g, "/"),
          type,
          auction_url: auctionUrl,
        };
      })
      .filter((candidate) => candidate.url),
  };
}

function playbackUrl(candidate) {
  const raw = String(candidate?.url || "").replace(/&amp;/g, "&");
  if (/\.m3u8(?:\?|$)/i.test(raw) || /\.mp4(?:\?|$)/i.test(raw)) return raw;
  const uidMatch = raw.match(/(?:cloudflarestream\.com|videodelivery\.net)\/([a-f0-9]{32})/i);
  if (!uidMatch) return raw;
  const originMatch = raw.match(/^(https?:\/\/[^/]+)/i);
  const origin = originMatch?.[1] || "https://videodelivery.net";
  return `${origin}/${uidMatch[1]}/manifest/video.m3u8`;
}

function candidateLooksRelevant(candidate, { auctionId, makeToken, modelToken, queryTokens }) {
  const haystack = [
    candidate.url,
    candidate.alt,
    candidate.anchorText,
    candidate.anchorHref,
    candidate.context,
    candidate.section,
    candidate.auctionTitle,
  ]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();

  const linkedAuctionId = extractAuctionId(candidate.anchorHref);
  if (linkedAuctionId && auctionId && linkedAuctionId !== auctionId) return false;
  if (/related listings|you may also like|recommended|more auctions/i.test(haystack)) return false;

  const foreignMakes = ["acura", "alfa", "aston", "bentley", "bmw", "bugatti", "cadillac", "chevrolet", "ferrari", "ford", "honda", "hyundai", "jaguar", "lamborghini", "lexus", "lotus", "maserati", "mazda", "mclaren", "mercedes", "mini", "nissan", "porsche", "subaru", "tesla", "toyota", "volkswagen"];
  // The list above holds one word per make, and a real make is not always
  // one word. Asked for "mercedes-benz" this rejected every photo on a
  // Mercedes listing: "mercedes" is not equal to "mercedes-benz", so the
  // car's own make was tested as a foreign one and matched every time.
  // Both tests use the first word of the make for that reason.
  const makeRoot = makeToken.split(/[-\s/]+/).filter(Boolean)[0] || "";
  for (const foreignMake of foreignMakes) {
    if (foreignMake === makeToken || foreignMake === makeRoot) continue;
    if (new RegExp(`\\b${escapeRegExp(foreignMake)}\\b`, "i").test(haystack)) return false;
  }

  if (makeRoot && !new RegExp(`\\b${escapeRegExp(makeRoot)}\\b`, "i").test(haystack)) return false;

  const strongModelMatch = modelToken && new RegExp(`\\b${escapeRegExp(modelToken)}\\b`, "i").test(haystack);
  const queryMatches = queryTokens.filter((token) => token.length >= 2 && haystack.includes(token)).length;
  return Boolean(strongModelMatch || queryMatches >= 2);
}

// scoreCandidate ranks "interior" a little above "exterior" (18 vs 12), and
// a gallery frequently has far more cabin/dashboard/seat shots than clean
// exterior ones -- so the uncapped fill-to-8 pass below used to just take
// the next-highest-scoring candidates regardless of label, which in a
// gallery skewed that way silently filled most of the 8 download slots
// with more interior shots. Capping how many of each type can be picked
// keeps the download set from being dominated by one type before the AI/
// heuristic review even gets a chance to pick good exterior angles.
// Raised from 8 -- with AI review (and now dedupe_similar_images in
// cars_and_bids.py) both able to discard candidates before final selection,
// a bigger raw pool gives them more real variety to actually choose from
// instead of being stuck with whatever handful of types survived a
// tighter cap.
const MAX_CHOSEN = 14;
// engine/wheel raised from 2 -- with only 2 engine candidates forwarded,
// both failing the later strict AI review (bad angle, closed hood, blur)
// meant zero engine photos survived even when the gallery genuinely had
// good ones further down, never given a chance to be considered at all.
const MAX_CANDIDATES_PER_LABEL = { interior: 3, engine: 3, detail: 3, wheel: 3, highlight: 1 };

function chooseImages(candidates, desiredLabels, queryTokens) {
  const ranked = candidates
    .map((candidate) => ({ ...candidate, score: scoreCandidate(candidate, desiredLabels, queryTokens) }))
    .sort((a, b) => b.score - a.score);

  const chosen = [];
  const used = new Set();
  // Establishing exterior angles come first, one of each -- exterior
  // variety takes priority over cabin/engine/detail shots so a video isn't
  // dominated by whichever type this particular gallery happened to have
  // the most (or highest-scoring) candidates for.
  const targetOrder = ["front", "rear", "exterior", "engine", "interior", "highlight", "detail"];

  for (const target of targetOrder) {
    const match = ranked.find((candidate) => !used.has(candidate.url) && candidate.labels.includes(target));
    if (match) {
      used.add(match.url);
      chosen.push({ ...match, primaryLabel: target });
    }
  }

  const labelCounts = {};
  for (const item of chosen) labelCounts[item.primaryLabel] = (labelCounts[item.primaryLabel] || 0) + 1;

  for (const candidate of ranked) {
    if (chosen.length >= MAX_CHOSEN) break;
    if (used.has(candidate.url)) continue;
    const label = candidate.labels[0] || "exterior";
    const cap = MAX_CANDIDATES_PER_LABEL[label];
    if (cap != null && (labelCounts[label] || 0) >= cap) continue;
    used.add(candidate.url);
    labelCounts[label] = (labelCounts[label] || 0) + 1;
    chosen.push({ ...candidate, primaryLabel: label });
  }

  // Caps only skip candidates, they never shrink the target count -- if
  // this gallery genuinely doesn't have that many diverse shots, fall back
  // to whatever's left (even over-represented types) rather than shipping
  // an undersized set.
  for (const candidate of ranked) {
    if (chosen.length >= MAX_CHOSEN) break;
    if (used.has(candidate.url)) continue;
    used.add(candidate.url);
    chosen.push({ ...candidate, primaryLabel: candidate.labels[0] || "exterior" });
  }

  return chosen.slice(0, MAX_CHOSEN);
}

async function main() {
  const outDir = path.resolve(argValue("out-dir", "."));
  const outJson = argValue("out-json", path.join(outDir, "carsandbids-manifest.json"));
  const query = argValue("query", "");
  const visualHighlight = argValue("visual-highlight", "");
  const skipImages = argValue("skip-images", "false") === "true";
  // csort=10 sorts by highest price/bid first, which the main pipeline wants
  // for photo quality but which starves video discovery: the SQ5 test kept
  // finding 0 videos across 12 listings because every one of the top-priced
  // matches (all FEATURED/high-bid auctions) happened to lack a seller
  // video, while cheaper listings the user found by normal browsing had
  // clearly labeled Cold Start/Engine Start videos. Video-only tests drop
  // the forced price sort and use the site's own default ordering instead.
  // Fetching one already-known listing directly (rather than searching and
  // picking from the top results) guarantees the photos come from the exact
  // same physical car as a previously-found video -- the photo search's own
  // top-4-by-price picks and the video search's much wider unsorted pool
  // otherwise routinely land on two different auctions entirely.
  const auctionUrl = argValue("auction-url");

  const searchUrl = auctionUrl ? null : (argValue("search-url") || buildSearchUrl({
    make: argValue("make"),
    model: argValue("model"),
    startYear: argValue("start-year"),
    endYear: argValue("end-year"),
    sort: argValue("sort", skipImages ? "" : "10"),
  }));

  if (!auctionUrl && (!searchUrl || !/^https:\/\/carsandbids\.com\/search\//i.test(searchUrl))) {
    throw new Error("Provide --auction-url, --search-url, or --make/--model for a Cars & Bids search page.");
  }
  if (auctionUrl && !/^https:\/\/carsandbids\.com\/auctions\//i.test(auctionUrl)) {
    throw new Error("--auction-url must be a carsandbids.com/auctions/... listing URL.");
  }

  const startYear = Number(argValue("start-year", "0")) || null;
  const endYear = Number(argValue("end-year", "0")) || null;
  const queryTokens = query
    .toLowerCase()
    .split(/[^a-z0-9+.-]+/i)
    .filter(Boolean);
  const desiredLabels = queryTokens.filter((token) => ["coupe", "spyder", "convertible", "manual", "v8", "v10", "gt"].includes(token));
  const makeToken = String(argValue("make", "")).toLowerCase();
  const modelToken = String(argValue("model", "")).toLowerCase();

  await ensureDir(outDir);
  const browser = await puppeteer.launch({
    headless: "new",
    executablePath: chromeExecutableOverride(),
    args: LAUNCH_ARGS,
  });

  try {
    const page = await browser.newPage();
    await page.setUserAgent(
      "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    );
    await page.setExtraHTTPHeaders({ "Accept-Language": "en-US,en;q=0.9" });
    await page.setViewport({ width: 1440, height: 1200, deviceScaleFactor: 1 });

    const auctions = auctionUrl
      ? [{ url: auctionUrl, title: "", text: "", titleYear: null, score: 100 }]
      : await collectAuctionEntries(page, searchUrl, queryTokens, startYear, endYear, skipImages ? 20 : 6);
    if (!auctions.length) {
      throw new Error(`No auction links found at ${searchUrl}`);
    }

    let selectedAuction = auctions[0];
    let selectedCandidates = [];
    const auctionsUsed = [];
    const discoveredVideos = [];
    let bestSelectionScore = Number.NEGATIVE_INFINITY;
    let galleryOpenedAnywhere = false;
    // Video-only test runs skip image downloads entirely, so the only cost
    // of visiting more candidate auctions is page-load time - worth it,
    // since videos are unevenly distributed across same-score listings and
    // limiting to the first 4 of 6 was silently missing real cold-start clips.
    const auctionsToVisit = skipImages ? auctions : auctions.slice(0, 4);
    for (const auction of auctionsToVisit) {
      const gallery = await extractAuctionGallery(page, auction.url, visualHighlight);
      galleryOpenedAnywhere = galleryOpenedAnywhere || Boolean(gallery.galleryOpened);
      for (const video of gallery.videoCandidates || []) {
        discoveredVideos.push({
          ...video,
          playback_url: playbackUrl(video),
          auction_title: gallery.pageMeta?.title || auction.title,
          auction_year: gallery.pageMeta?.year || auction.titleYear || null,
          search_score: auction.score,
        });
      }
      const usable = gallery.candidates.filter((candidate) => {
        const haystack = `${candidate.url} ${candidate.alt} ${candidate.anchorText} ${candidate.context} ${candidate.section}`.toLowerCase();
        // "docs" is the listing's paperwork section: title, service
        // records, window sticker. Photographs of documents, in a video
        // about cars.
        if (/logo|icon|avatar|dougscore|shipping|carfax|\/photos\/docs\//i.test(haystack)) return false;
        return candidateLooksRelevant(candidate, {
          auctionId: extractAuctionId(auction.url),
          makeToken,
          modelToken,
          queryTokens,
        });
      });
      if (usable.length) {
        auctionsUsed.push({
          ...auction,
          usable_image_count: usable.length,
          sale_price: gallery.pageMeta?.salePrice || null,
          sale_type: gallery.pageMeta?.saleType || null,
          page_title: gallery.pageMeta?.title || null,
        });
      }
      // Keep one coherent auction gallery per entry. Pooling several auctions
      // can silently mix generations or trims that share the same make/model.
      const selectionScore = (Number(auction.score) || 0) * 100 + Math.min(usable.length, 50);
      if (usable.length && selectionScore > bestSelectionScore) {
        bestSelectionScore = selectionScore;
        selectedCandidates = usable;
        selectedAuction = {
          ...auction,
          sale_price: gallery.pageMeta?.salePrice || null,
          sale_type: gallery.pageMeta?.saleType || null,
          page_title: gallery.pageMeta?.title || null,
          year: gallery.pageMeta?.year || auction.titleYear || null,
          make: gallery.pageMeta?.make || null,
          model: gallery.pageMeta?.model || null,
          location: gallery.pageMeta?.location || null,
        };
      }
    }

    if (!skipImages && (!selectedAuction || !selectedCandidates.length)) {
      throw new Error("No usable Cars & Bids gallery images found.");
    }

    const chosen = skipImages ? [] : chooseImages(selectedCandidates, desiredLabels, queryTokens);
    const downloaded = [];
    for (const [index, candidate] of chosen.entries()) {
      try {
        downloaded.push(await downloadImage(candidate, outDir, `${slugify(candidate.primaryLabel)}-${String(index + 1).padStart(2, "0")}`));
      } catch (error) {
        downloaded.push({
          path: null,
          url: candidate.url,
          labels: candidate.labels,
          error: String(error?.message || error),
        });
      }
    }

    const manifest = {
      provider: "cars_and_bids",
      created_at: new Date().toISOString(),
      query,
      visual_highlight: visualHighlight || null,
      search_url: searchUrl,
      search_result_count: auctions.length,
      auctions_considered: auctions,
      auctions_used: auctionsUsed,
      selected_auction: selectedAuction,
      // What the whole usable pool looked like, not just the slice that
      // was downloaded. Without this, "this build has no engine photo"
      // cannot be told apart from "this listing has no engine photo".
      gallery_opened: galleryOpenedAnywhere,
      candidate_labels: selectedCandidates.reduce((counts, candidate) => {
        for (const label of candidate.labels || []) counts[label] = (counts[label] || 0) + 1;
        return counts;
      }, {}),
      candidate_sections: selectedCandidates.reduce((counts, candidate) => {
        const key = candidate.section || "unsectioned";
        counts[key] = (counts[key] || 0) + 1;
        return counts;
      }, {}),
      downloaded_images: downloaded,
      videos: discoveredVideos
        .sort((a, b) => {
          const typeScore = (item) => item.type === "cold_start" ? 1000 : item.type === "engine_sound" ? 500 : 0;
          return (typeScore(b) + Number(b.search_score || 0)) - (typeScore(a) + Number(a.search_score || 0));
        })
        .filter((video, index, all) =>
          index === all.findIndex((other) => other.playback_url === video.playback_url)
        ),
    };
    await fs.writeFile(outJson, JSON.stringify(manifest, null, 2));
    console.log(JSON.stringify(manifest, null, 2));
  } finally {
    await browser.close();
  }
}

main().catch((error) => {
  console.error(error);
  process.exit(1);
});
