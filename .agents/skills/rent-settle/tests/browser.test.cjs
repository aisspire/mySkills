const test = require("node:test");
const assert = require("node:assert/strict");
const collect = require("../scripts/evidence.js");
const { checkUrl, publicV4 } = require("../scripts/browser.cjs");

test("拒绝非公开地址、账号和非 HTTPS 链接", () => {
  for (const raw of ["file:///local", "https://user@example.org/", "http://example.org/",
    "https://127.0.0.1", "https://localhost", "https://[::1]", "https://example.org:8765"]) {
    assert.throws(() => checkUrl(raw));
  }
  for (const ip of ["10.1.2.3", "127.0.0.1", "192.168.1.1", "169.254.169.254", "172.16.1.1"]) {
    assert.equal(publicV4(ip), false);
  }
  assert.equal(publicV4("8.8.8.8"), true);
});

test("仅摘录可见匹配项，去重，去掉链接参数和常见联系方式", () => {
  const link = (href, text, visible = true) => ({
    innerText: text, href, matches: () => true, closest: () => null,
    getClientRects: () => visible ? [1] : [],
  });
  const row = link("/events?token=private", "时间 9:00 13800000000 a@example.org");
  global.location = { href: "https://example.org/calendar?token=private" };
  global.document = {
    title: "日历", baseURI: location.href,
    querySelectorAll: () => [row, row, link("/a", "时间 隐藏", false),
                            link("javascript:void(0)", "时间 12:00"), link("/b", "无关")],
  };
  global.getComputedStyle = () => ({ visibility: "visible" });
  const result = collect({ keyword: "时间" });
  assert.equal(result.items.length, 2);
  assert.deepEqual(result.items[0].links[0].url, "https://example.org/events");
  assert.equal(result.items[0].links[0].trimmed, true);
  assert.equal(result.items[1].links.length, 0);
  assert.doesNotMatch(JSON.stringify(result), /private|13800000000|a@|隐藏/);
  assert.equal(collect({ keyword: "其他" }).status, "empty");
  assert.throws(() => collect({ limit: 100 }));
});

test("不加载重定向页面，临时浏览器只接收一次静态文档，失败也关闭", async () => {
  const { readPage } = require("../scripts/browser.cjs");
  const input = { url: "https://example.org/open" };
  const blocked = await readPage(null, input, async () => ({ status: "unavailable", http: 302 }));
  assert.equal(blocked.http, 302);
  let handler, closed = false;
  const page = {
    mainFrame: () => "main",
    goto: async url => {
      const route = {
        request: () => ({ url: () => url, resourceType: () => "document", frame: () => "main" }),
        fulfill: options => options.body, abort: () => "blocked",
      };
      assert.equal(handler(route), "test");
      assert.equal(handler(route), "blocked");
      return { ok: () => true };
    },
    evaluate: async () => { throw new Error("simulated"); },
  };
  const chromium = {
    launch: async options => {
      assert.equal(options.chromiumSandbox, true);
      assert.equal(options.env.AMAP_API_KEY, undefined);
      return {
        newContext: async args => {
          assert.equal(args.javaScriptEnabled, false);
          return { newPage: () => page, route: (_, fn) => { handler = fn; } };
        },
        close: () => { closed = true; },
      };
    },
  };
  await assert.rejects(readPage(chromium, input, async () => ({ body: "test" })), /simulated/);
  assert.equal(closed, true);
});
