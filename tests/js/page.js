// Runs achilterm.js against a stand-in for the browser, with the network and
// the clock in the test's hands.
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const SCRIPT = path.join(__dirname, "../../achilterm/achilterm.js");

class ClassList extends Set {
  toggle(name, on) {
    return on ? this.add(name) : this.delete(name);
  }
}

function element() {
  return {
    className: "",
    textContent: "",
    innerHTML: "",
    listeners: {},
    classList: new ClassList(),
    append() {},
    blurred: 0,
    blur() {
      this.blurred++;
    },
    addEventListener(type, listener) {
      this.listeners[type] = listener;
    },
  };
}

// An event that records whether the page cancelled it.
function event(properties) {
  return {
    prevented: false,
    preventDefault() {
      this.prevented = true;
    },
    stopPropagation() {},
    ...properties,
  };
}

function loadPage({
  platform = "Linux x86_64",
  clipboard,
  baseURI = "http://localhost:8022/",
} = {}) {
  const container = element();
  const created = [];
  const requests = [];
  const listeners = {};
  let timers = [];
  let nextTimer = 1;

  // What the page does with a request. Only this and DOMParser below know how
  // it's sent and read.
  function fetch(url, { method, headers, body, signal, keepalive, redirect }) {
    return new Promise((resolve, reject) => {
      // Lets the page finish with the answer.
      const settle = () => new Promise(setImmediate);
      const answer = (status, { session = null, body = "", type = "text/xml" } = {}, read) => {
        const replyHeaders = new Headers({ "Content-Type": type });
        if (session) {
          replyHeaders.set("X-Achilterm-Session", session);
        }
        resolve({ status, headers: replyHeaders, text: read ?? (async () => body) });
        return settle();
      };
      requests.push({
        method,
        url: url.toString(),
        headers,
        timeout: signal?.timeout,
        keepalive,
        redirect,
        fields: Object.fromEntries(new URLSearchParams(body.toString())),
        reply: answer,
        // The connection fails, or no answer arrives in time.
        fail: () => {
          reject(new TypeError("failed to fetch"));
          return settle();
        },
        // The connection fails partway through the answer.
        cutOff: (status, reply) =>
          answer(status, reply, () => Promise.reject(new TypeError("cut off"))),
      });
    });
  }

  // Only as much XML as the tests send: one element, perhaps declared.
  class DOMParser {
    parseFromString(text) {
      const whole = /^(?:<\?xml[^>]*\?>)?<(\w+)[^>]*>.*<\/\1>$/s.exec(text);
      return {
        documentElement: { tagName: whole?.[1] ?? "parsererror" },
        getElementsByTagName: () => (whole ? [] : [{}]),
      };
    }
  }

  const document = {
    baseURI,
    addEventListener: (type, listener) => {
      listeners[`document ${type}`] = listener;
    },
    getElementById: () => container,
    createElement: () => {
      const node = element();
      created.push(node);
      return node;
    },
  };
  const window = {
    setTimeout: (run, delay) => {
      timers.push({ id: nextTimer, run, delay });
      return nextTimer++;
    },
    clearTimeout: (id) => {
      timers = timers.filter((timer) => timer.id !== id);
    },
    addEventListener: (type, listener) => {
      listeners[type] = listener;
    },
  };
  const context = vm.createContext({
    document,
    window,
    navigator: { platform, clipboard },
    URL,
    URLSearchParams,
    fetch,
    DOMParser,
    AbortSignal: { timeout: (timeout) => ({ timeout }) },
  });
  const script = fs.readFileSync(SCRIPT, "utf8");
  vm.runInContext(`${script}\nachilterm.Terminal("term", 80, 25);`, context, { filename: SCRIPT });

  // The status bar: its light, the two options and the message.
  const [, light, colors, paste, message] = created;

  function key(type, properties) {
    const pressed = event({
      key: "",
      code: "",
      charCode: 0,
      ctrlKey: false,
      altKey: false,
      shiftKey: false,
      metaKey: false,
      getModifierState: () => false,
      ...properties,
    });
    document[type](pressed);
    return pressed;
  }

  const page = {
    container,
    light,
    colors,
    paste,
    // whether the screen is shown without colors
    get mono() {
      return created.at(-1).classList.has("mono");
    },
    get screen() {
      return created.at(-1).innerHTML;
    },
    get message() {
      return message.textContent;
    },
    // How long until each waiting timer, in milliseconds.
    get delays() {
      return timers.map((timer) => timer.delay);
    },
    // Every request sent so far.
    get sent() {
      return requests;
    },
    // Runs the waiting timer, and returns the request it sent.
    next() {
      const timer = timers.shift();
      if (!timer) {
        throw new Error("no timer is waiting");
      }
      timer.run();
      return requests.at(-1);
    },
    keydown: (properties) => key("onkeydown", properties),
    keypress: (properties) => key("onkeypress", properties),
    // Typing a character that the browser reports with a keypress.
    type(text, target) {
      for (const character of text) {
        key("onkeypress", { key: character, charCode: character.codePointAt(0), target });
      }
    },
    click() {
      listeners.mousedown(event());
    },
    // A click that reaches the document from an element.
    clickOn(target) {
      listeners["document click"](event({ target }));
    },
    // Whether the page cancelled a mouse button pressed on an element.
    pressOn(target) {
      const pressed = event({ target });
      listeners["document mousedown"](pressed);
      return pressed.prevented;
    },
    leave() {
      const leaving = event();
      listeners.beforeunload(leaving);
      return leaving.prevented;
    },
    // The page going away, unless the browser keeps it to show again.
    hide(persisted = false) {
      listeners.pagehide({ persisted });
    },
    // A page whose terminal has started.
    async start() {
      await page.next().reply(200, { session: "abc", body: "<pre>$ </pre>" });
      return page;
    },
  };
  return page;
}

module.exports = { loadPage };
