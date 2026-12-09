const { test } = require("node:test");
const assert = require("node:assert/strict");

const { loadPage } = require("./page");

const SCREEN = "<pre>hello</pre>";
// as the server sends it
const UNCHANGED = '<?xml version="1.0"?><idem></idem>';

test("the first request asks for a new terminal", () => {
  const page = loadPage();
  assert.deepEqual(page.delays, [100]);
  const request = page.next();
  assert.equal(request.method, "POST");
  assert.equal(request.url, "http://localhost:8022/u");
  assert.equal(request.headers["X-Achilterm"], "1");
  assert.equal(request.timeout, 15000);
  // Keys aren't sent on to wherever a redirect says.
  assert.equal(request.redirect, "error");
  assert.deepEqual(request.fields, { s: "", w: "80", h: "25", k: "" });
  assert.equal(page.light.className, "on");
});

test("requests go beside the page, without any password in its address", () => {
  const page = loadPage({ baseURI: "https://user:secret@example.com/terminal/?x=1" });
  assert.equal(page.next().url, "https://example.com/terminal/u");
});

test("a screen is shown, and its session used from then on", async () => {
  const page = loadPage();
  await page.next().reply(200, { session: "abc", body: SCREEN });
  assert.equal(page.screen, SCREEN);
  assert.ok(page.container.classList.has("shown"));
  assert.equal(page.light.className, "off");
  assert.deepEqual(page.delays, [100]);
  assert.equal(page.next().fields.s, "abc");
});

test("an unchanged screen is asked for less and less often", async () => {
  const page = await loadPage().start();
  const delays = [];
  for (let i = 0; i < 6; i++) {
    await page.next().reply(200, { session: "abc", body: UNCHANGED });
    delays.push(...page.delays);
  }
  assert.deepEqual(delays, [200, 400, 800, 1600, 2000, 2000]);
  assert.equal(page.screen, "<pre>$ </pre>");
});

test("typing is sent at once", async () => {
  const page = await loadPage().start();
  page.type("ls");
  assert.deepEqual(page.delays, [1]);
  const request = page.next();
  assert.equal(request.fields.k, "ls");
  await request.reply(200, { session: "abc", body: UNCHANGED });
  assert.deepEqual(page.delays, [100]);
});

test("typing during a request is sent after its reply", async () => {
  const page = await loadPage().start();
  const first = page.next();
  page.type("a");
  assert.deepEqual(page.delays, []);
  await first.reply(200, { session: "abc", body: UNCHANGED });
  assert.deepEqual(page.delays, [1]);
  assert.equal(page.next().fields.k, "a");
});

for (const status of [0, 200, 408, 429, 500, 503]) {
  test(`status ${status} without a usable screen is retried`, async () => {
    const page = await loadPage().start();
    const request = page.next();
    // Not yet sent when the request fails, so it must be dropped.
    page.type("rm");
    await (status ? request.reply(status) : request.fail());
    assert.match(page.message, new RegExp(`^Connection lost, retrying.*Status:${status}$`));
    assert.deepEqual(page.delays, [2000]);
    // Typing is ignored until the connection is back.
    page.type("x");
    const retry = page.next();
    assert.equal(retry.fields.k, "");
    assert.equal(retry.fields.f, "1");
    await retry.reply(200, { session: "abc", body: SCREEN });
    assert.match(page.message, /^Reconnected/);
    assert.equal(page.next().fields.f, undefined);
  });
}

for (const [name, answer] of [
  ["a screen that isn't whole", (request) => request.reply(200, { session: "abc", body: "<pre>" })],
  [
    "a reply that isn't XML",
    (request) => request.reply(200, { session: "abc", body: SCREEN, type: "text/html" }),
  ],
  ["an answer cut off partway", (request) => request.cutOff(410, { body: "ended" })],
]) {
  test(`${name} is retried`, async () => {
    const page = await loadPage().start();
    await answer(page.next());
    assert.match(page.message, /^Connection lost/);
    assert.equal(page.screen, "<pre>$ </pre>");
    assert.deepEqual(page.delays, [2000]);
  });
}

test("a failed first request is retried less often", async () => {
  const page = loadPage();
  await page.next().fail();
  assert.deepEqual(page.delays, [10000]);
});

test("a session ID is kept even if its screen can't be used", async () => {
  const page = loadPage();
  await page.next().reply(200, { session: "abc" });
  assert.equal(page.next().fields.s, "abc");
});

for (const [name, status, reply, message] of [
  ["an ended session", 410, { body: "The session has ended." }, "The session has ended."],
  ["a refusal with no text", 403, {}, "Connection error status:403"],
  [
    "a screen with no session ID",
    200,
    { body: SCREEN },
    "The reply had no session ID. Check that no proxy removes it.",
  ],
]) {
  test(`${name} stops the page`, async () => {
    const page = loadPage();
    await page.next().reply(status, reply);
    assert.equal(page.message, message);
    assert.deepEqual(page.delays, []);
    // Keys are left to the browser, so the page can be reloaded.
    assert.equal(page.keydown({ key: "Tab" }).prevented, false);
    assert.equal(page.leave(), false);
  });
}

test("leaving a page with a running terminal asks first", async () => {
  const page = loadPage();
  assert.equal(page.leave(), false);
  await page.start();
  assert.equal(page.leave(), true);
});

test("a page that goes away tells the server, unless it may come back", async () => {
  const page = await loadPage().start();
  const before = page.sent.length;
  page.hide(true);
  assert.equal(page.sent.length, before);
  page.hide();
  const request = page.sent.at(-1);
  assert.equal(page.sent.length, before + 1);
  assert.deepEqual(request.fields, { s: "abc", x: "1" });
  assert.equal(request.keepalive, true);
  assert.equal(request.redirect, "error");
  assert.equal(request.headers["X-Achilterm"], "1");
  // A page whose terminal never started has nothing to end.
  const fresh = loadPage();
  fresh.hide();
  assert.equal(fresh.sent.length, 0);
});

test("the Colors option changes how the screen is shown, without a request", async () => {
  const page = await loadPage().start();
  const request = page.next();
  assert.equal(request.fields.c, undefined);
  page.colors.listeners.click({});
  assert.equal(page.message, "Color off");
  assert.equal(page.mono, true);
  page.colors.listeners.click({});
  assert.equal(page.mono, false);
});

test("the options leave the lost connection message", async () => {
  const page = await loadPage().start();
  await page.next().fail();
  const message = page.message;
  page.colors.listeners.click();
  assert.equal(page.message, message);
  // There's no clipboard, which would otherwise be said.
  page.paste.listeners.click();
  assert.equal(page.message, message);
});

test("much typed at once is sent in pieces, without splitting a character", async () => {
  const page = await loadPage().start();
  const text = `${"a".repeat(65535)}\u{1f600}b`;
  page.type(text);
  const first = page.next();
  assert.equal(first.fields.k, "a".repeat(65535));
  await first.reply(200, { session: "abc", body: "<idem></idem>" });
  assert.deepEqual(page.delays, [1]);
  assert.equal(page.next().fields.k, "\u{1f600}b");
});

test("input that the server refuses is reported as such", async () => {
  const page = await loadPage().start();
  page.type("a");
  await page.next().reply(429, { body: "The command isn't reading its input." });
  assert.equal(page.message, "The command isn't reading its input. The rest was dropped.");
});

test("pasted line breaks are sent as Enter", async () => {
  const clipboard = { readText: () => Promise.resolve("a\r\nb\n") };
  const page = await loadPage({ clipboard }).start();
  page.paste.listeners.click({});
  await new Promise(setImmediate);
  assert.equal(page.message, "Pasted");
  assert.equal(page.next().fields.k, "a\rb\r");
});
