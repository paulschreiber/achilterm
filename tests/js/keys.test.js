const { test } = require("node:test");
const assert = require("node:assert/strict");

const { loadPage } = require("./page");

// What the next request sends after the key is pressed.
async function sent(key, platform) {
  const page = await loadPage({ platform }).start();
  page.keydown(key);
  return page.next().fields.k;
}

for (const [name, key, expected] of [
  ["Backspace", { key: "Backspace" }, "\x7f"],
  ["Up", { key: "ArrowUp" }, "\x1b[A"],
  ["F5", { key: "F5" }, "\x1b[[E"],
  ["Ctrl-C", { key: "c", ctrlKey: true }, "\x03"],
  ["Ctrl-[", { key: "[", ctrlKey: true }, "\x1b"],
  ["Ctrl-Space", { key: " ", code: "Space", ctrlKey: true }, "\x00"],
  ["Ctrl-C on a Cyrillic layout", { key: "с", code: "KeyC", ctrlKey: true }, "\x03"],
  ["Alt-B", { key: "b", altKey: true }, "\x1bb"],
  ["Alt-Backspace", { key: "Backspace", altKey: true }, "\x1b\x7f"],
  ["Alt-Left", { key: "ArrowLeft", altKey: true }, "\x1b[D"],
]) {
  test(`${name} is sent`, async () => {
    assert.equal(await sent(key), expected);
  });
}

test("Option on a Mac types the symbols a layout needs it for", async () => {
  assert.equal(await sent({ key: "[", altKey: true }, "MacIntel"), "[");
});

test("Space after Option-N types a tilde", async () => {
  const page = await loadPage({ platform: "MacIntel" }).start();
  page.keydown({ key: "Dead", code: "KeyN", altKey: true });
  page.keydown({ key: " ", code: "Space" });
  assert.equal(page.next().fields.k, "~");
});

test("a click ends the wait that follows Option-N", async () => {
  const page = await loadPage({ platform: "MacIntel" }).start();
  page.keydown({ key: "Dead", code: "KeyN", altKey: true });
  page.click();
  page.keydown({ key: "a", code: "KeyA" });
  page.type("a");
  assert.equal(page.next().fields.k, "a");
});

test("Enter and Space press a focused button instead of being sent", async () => {
  const page = await loadPage().start();
  for (const key of ["Enter", " "]) {
    assert.equal(page.keydown({ key, target: page.colors }).prevented, false);
  }
  page.type(" ", page.paste);
  const enter = page.keypress({ key: "Enter", charCode: 13, target: page.paste });
  assert.equal(enter.prevented, false);
  page.type("a", page.paste);
  assert.equal(page.next().fields.k, "a");
});

test("a pressed button gives up the focus", async () => {
  const page = await loadPage().start();
  page.colors.listeners.click();
  page.paste.listeners.click();
  assert.deepEqual([page.colors.blurred, page.paste.blurred], [1, 1]);
});

test("holding a key that pressed a button sends nothing", async () => {
  const page = await loadPage().start();
  page.keydown({ key: "Enter", target: page.colors });
  assert.equal(page.keydown({ key: "Enter", repeat: true }).prevented, true);
  assert.equal(page.keypress({ key: "Enter", charCode: 13, repeat: true }).prevented, true);
  // Pressed again, it's typed.
  page.keypress({ key: "Enter", charCode: 13 });
  assert.equal(page.next().fields.k, "\r");
});

test("pressing a button ends the wait that follows Option-N", async () => {
  for (const option of ["colors", "paste"]) {
    const page = await loadPage({ platform: "MacIntel" }).start();
    page.keydown({ key: "Dead", code: "KeyN", altKey: true });
    page[option].listeners.click();
    page.keydown({ key: "a", code: "KeyA" });
    page.type("a");
    assert.equal(page.next().fields.k, "a");
  }
});

test("Enter on a link follows it instead of being sent", async () => {
  const page = await loadPage().start();
  let blurred = 0;
  const link = { closest: () => link, blur: () => blurred++ };
  assert.equal(page.keypress({ key: "Enter", charCode: 13, target: link }).prevented, false);
  // an image inside the link
  const image = { closest: () => link };
  assert.equal(page.pressOn(image), true);
  assert.equal(page.pressOn({ closest: () => null }), false);
  page.clickOn(image);
  assert.equal(blurred, 1);
  // A link only takes Enter, so a space is typed.
  page.type(" ", link);
  assert.equal(page.next().fields.k, " ");
});

test("keys that aren't handled are left to the browser", async () => {
  const page = await loadPage().start();
  for (const key of [{ key: "a" }, { key: "c", metaKey: true }]) {
    assert.equal(page.keydown(key).prevented, false);
  }
});
