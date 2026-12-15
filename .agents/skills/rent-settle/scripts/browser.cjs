// 可选的独立浏览器入口。使用当前环境已有的 Playwright，默认不执行网页脚本。
const { isIP } = require("node:net");
const { lookup } = require("node:dns").promises;
const collectEvidence = require("./evidence.js");

function publicV4(ip) {
  if (isIP(ip) !== 4) return false;
  const [a, b] = ip.split(".").map(Number);
  return !([0, 10, 127].includes(a) || a >= 224 ||
    (a === 100 && b >= 64 && b <= 127) || (a === 169 && b === 254) ||
    (a === 172 && b >= 16 && b <= 31) || (a === 192 && [0, 168].includes(b)) ||
    (a === 198 && [18, 19].includes(b)));
}

function checkUrl(raw) {
  const url = new URL(raw);
  if (url.protocol !== "https:" || url.username || url.password || url.port ||
      !/^[a-z0-9.-]+\.[a-z]{2,}$/.test(url.hostname) ||
      url.hostname.endsWith(".local") || url.hostname.endsWith(".localhost")) {
    throw new Error();
  }
  return url;
}

// 只取首个 HTML 响应。固定已检查的地址，保留 TLS 主机名验证。
async function fetchDocument(url) {
  const hosts = await lookup(url.hostname, { family: 4, all: true });
  if (!hosts.length || !hosts.every(host => publicV4(host.address))) throw new Error();
  return new Promise((resolve, reject) => {
    const req = require("node:https").get(url, {
      agent: false, family: 4, lookup: (_name, _options, cb) => cb(null, hosts[0].address, 4),
      headers: { Accept: "text/html", "Accept-Encoding": "identity" },
    }, response => {
      const type = response.headers["content-type"] || "";
      if (response.statusCode !== 200 || !/^text\/html(?:;|$)/i.test(type)) {
        resolve({ status: "unavailable", http: response.statusCode });
        response.destroy();
        return;
      }
      let size = 0;
      const chunks = [];
      response.on("data", chunk => {
        size += chunk.length;
        if (size > 3000000) response.destroy(new Error());
        else chunks.push(chunk);
      });
      response.on("error", reject);
      response.on("end", () => resolve({ type, body: Buffer.concat(chunks) }));
    });
    const timeout = setTimeout(() => req.destroy(new Error()), 15000);
    req.on("close", () => clearTimeout(timeout));
    req.on("error", reject);
  });
}

async function readPage(chromium, input, fetch = fetchDocument) {
  const url = checkUrl(input.url);
  url.hash = "";
  const html = await fetch(url);
  if (html.status) return html;
  const env = {};
  for (const key of ["PATH", "HOME", "TMPDIR", "TEMP", "TMP", "SystemRoot", "USERPROFILE", "LOCALAPPDATA"]) {
    if (process.env[key]) env[key] = process.env[key];
  }
  const browser = await chromium.launch({
    chromiumSandbox: true, env, timeout: 15000,
  });
  try {
    const context = await browser.newContext({
      javaScriptEnabled: false, acceptDownloads: false, serviceWorkers: "block", permissions: [],
    });
    const page = await context.newPage();
    let served = false;
    await context.route("**/*", route => {
      const req = route.request();
      if (served || req.url() !== url.href || req.resourceType() !== "document" ||
          req.frame() !== page.mainFrame()) return route.abort();
      served = true;
      return route.fulfill({
        contentType: html.type, body: html.body,
        headers: { "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'" },
      });
    });
    const response = await page.goto(url.href, { timeout: 15000, waitUntil: "domcontentloaded" });
    if (!response || !response.ok()) return { status: "unavailable", http: response?.status() };
    return await page.evaluate(collectEvidence, { keyword: input.keyword, limit: input.limit });
  } finally {
    await browser.close();
  }
}

async function main() {
  let chromium;
  try {
    ({ chromium } = require("playwright"));
  } catch {
    console.log(JSON.stringify({ status: "unavailable", reason: "missing_playwright" }));
    process.exitCode = 1;
    return;
  }
  try {
    const input = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
    const result = await readPage(chromium, input);
    console.log(JSON.stringify(result));
    if (result.status !== "ok" && result.status !== "empty") process.exitCode = 1;
  } catch {
    console.log(JSON.stringify({ status: "unavailable", reason: "check_public_url_browser_or_network" }));
    process.exitCode = 1;
  }
}

if (require.main === module) main();
module.exports = { checkUrl, publicV4, readPage, fetchDocument };
