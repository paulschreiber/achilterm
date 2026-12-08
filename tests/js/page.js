// Runs achilterm.js against a stand-in for the browser, with the network and
// the clock in the test's hands.
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const SCRIPT = path.join(__dirname, "../../achilterm/achilterm.js");

function element() {
  return {
    className: "",
    textContent: "",
    innerHTML: "",
    children: [],
    listeners: {},
    classes: new Set(),
    get classList() {
      return { add: (name) => this.classes.add(name) };
    },
    append(...nodes) {
      this.children.push(...nodes);
    },
    appendChild(node) {
      this.children.push(node);
    },
    addEventListener(type, listener) {
      this.listeners[type] = listener;
    },
  };
}

function loadPage({ platform = "Linux x86_64", clipboard } = {}) {
  const container = element();
  const created = [];
  const requests = [];
  const listeners = {};
  let timers = [];
  let nextTimer = 1;

  // What the page does with a request. Only this knows how it's sent.
  class FakeRequest {
    open(method, url) {
      Object.assign(this, { method, url, headers: {} });
    }

    setRequestHeader(name, value) {
      this.headers[name] = value;
    }

    send(body) {
      const request = {
        method: this.method,
        url: this.url,
        headers: this.headers,
        timeout: this.timeout,
        fields: Object.fromEntries(new URLSearchParams(body.toString())),
        reply: async (status, { session = null, body = "" } = {}) => {
          this.readyState = 4;
          this.status = status;
          this.responseText = body;
          const root = /^<(\w+)/.exec(body);
          this.responseXML = root && { documentElement: { tagName: root[1] } };
          this.getResponseHeader = () => session;
          this.onreadystatechange();
        },
        // The connection fails, or no answer arrives in time.
        fail: () => request.reply(0),
      };
      requests.push(request);
    }
  }

  const document = {
    getElementById: () => container,
    createElement: (tag) => {
      const created_element = element();
      created_element.tag = tag;
      created.push(created_element);
      return created_element;
    },
    createTextNode: (text) => text,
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
    URLSearchParams,
    XMLHttpRequest: FakeRequest,
  });
  const script = fs.readFileSync(SCRIPT, "utf8");
  vm.runInContext(`${script}\nachilterm.Terminal("term", 80, 25);`, context, { filename: SCRIPT });

  // The status bar: its light, the two options and the message.
  const [, light, colors, paste, message] = created;

  function key(type, properties) {
    const event = {
      key: "",
      code: "",
      charCode: 0,
      ctrlKey: false,
      altKey: false,
      shiftKey: false,
      metaKey: false,
      prevented: false,
      getModifierState: () => false,
      preventDefault() {
        this.prevented = true;
      },
      stopPropagation() {},
      ...properties,
    };
    document[type](event);
    return event;
  }

  const page = {
    container,
    requests,
    light,
    colors,
    paste,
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
    // Typing a character that the browser reports with a keypress.
    type(text) {
      for (const character of text) {
        key("onkeypress", { key: character, charCode: character.codePointAt(0) });
      }
    },
    leave() {
      const event = {
        prevented: false,
        preventDefault() {
          this.prevented = true;
        },
      };
      listeners.beforeunload(event);
      return event.prevented;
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
