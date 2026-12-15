// 在已打开的公开网页中执行。仅提取当前可见内容，无导航、存储或网络操作。
function collectEvidence({ keyword = "", limit = 8 } = {}) {
  if (typeof keyword !== "string" || !Number.isInteger(limit) || limit < 1 || limit > 20) {
    throw new TypeError("需要关键词及 1 到 20 之间的整数上限");
  }
  function publicLink(href) {
    try {
      const url = new URL(href, document.baseURI);
      if (url.protocol !== "https:" || url.username || url.password) return null;
      // 查询串、片段可能携带登录或追踪信息。需要参数才能定位时标为待核验。
      return { url: url.origin + url.pathname, trimmed: Boolean(url.search || url.hash) };
    } catch {
      return null;
    }
  }
  const clean = value => value.replace(/\s+/g, " ").trim()
    .replace(/1[3-9]\d{9}/g, "[手机号]")
    .replace(/[\w.+-]+@[\w.-]+\.[a-z]+/gi, "[邮箱]")
    .replace(/https?:\/\/\S+/gi, "[链接]");
  const result = {
    source: publicLink(location.href), title: clean(document.title).slice(0, 120),
    checked_at: new Date().toISOString(), items: [],
  };
  if (!result.source) return { status: "unsupported", items: [] };
  const visible = el => el.getClientRects().length && !el.closest('[hidden],[aria-hidden="true"]')
    && getComputedStyle(el).visibility === "visible";
  const unique = new Set();
  const nodes = document.querySelectorAll("h1,h2,h3,p,li,tr,article,dt,dd,[role=listitem],a[href]");
  for (const el of nodes) {
    if (!visible(el) || el.closest("form,nav,footer,script,style,[contenteditable]")) continue;
    const content = clean(el.innerText || "");
    const at = content.toLowerCase().indexOf(keyword.toLowerCase());
    if (!content || at < 0 || unique.has(content)) continue;
    const links = [];
    for (const a of el.matches("a[href]") ? [el] : el.querySelectorAll("a[href]")) {
      if (!visible(a)) continue;
      const url = publicLink(a.href);
      if (url) links.push({ ...url, label: clean(a.innerText || "").slice(0, 80) });
      if (links.length === 3) break;
    }
    unique.add(content);
    const start = Math.max(0, at - 80);
    result.items.push({ text: content.slice(start, start + 260), links });
    if (result.items.length === limit) break;
  }
  return { ...result, status: result.items.length ? "ok" : "empty" };
}

if (typeof module !== "undefined" && module.exports) module.exports = collectEvidence;
