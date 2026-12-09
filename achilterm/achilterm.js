const achilterm = {};
achilterm.Terminal = function (id, width, height) {
  // The fields sent with every request. s is the session ID: while it's empty,
  // the server starts a new session and returns its ID.
  const params = new URLSearchParams({ s: "", w: width, h: height });
  let timeout;
  // typed or pasted, and not yet sent
  let keybuf = "";
  // The most characters sent at once, so that a large paste goes in pieces that
  // the server accepts.
  const piece = 65536;
  let sending = false;
  // retrying after a lost connection, or refused by the server for good
  let retrying = false;
  let refused = false;
  let rmax = 1;
  // Option works differently on Apple's systems: Macs, and also iPhones and iPads
  // with keyboards. "mac" below covers them all.
  const mac = /^(Mac|iP)/.test(navigator.platform);
  // Option-N was pressed on a Mac, and the next key decides what it meant.
  let tilde = false;

  const div = document.getElementById(id);
  const dstat = document.createElement("pre");
  const sled = document.createElement("span");
  const opt_color = document.createElement("button");
  const opt_paste = document.createElement("button");
  const sdebug = document.createElement("span");
  const dterm = document.createElement("div");

  function debug(s) {
    sdebug.textContent = s;
  }

  // A message about something other than the connection, which mustn't replace
  // that it's lost, or why the page was refused.
  function notice(s) {
    if (!retrying && !refused) {
      debug(s);
    }
  }

  function opt_add(opt, name) {
    opt.type = "button";
    opt.className = "off";
    opt.textContent = ` ${name} `;
    // A click mustn't move the focus to the button, which would then take the
    // Space and Enter typed next.
    opt.addEventListener("mousedown", (ev) => ev.preventDefault());
    dstat.append(opt, " ");
  }

  // A button or link used from the keyboard, or a screen reader, keeps the focus,
  // and would take the Space or Enter typed next. Using one also ends the wait
  // that follows Option-N.
  function release(control) {
    control.blur();
    forget_tilde();
  }

  // Whether to show colors, shown by the Colors button. Without them, the page's
  // style sheet shows every color alike, except the cursor's.
  function set_color(on) {
    opt_color.className = on ? "on" : "off";
    opt_color.ariaPressed = String(on);
    dterm.classList.toggle("mono", !on);
  }

  function do_color() {
    if (!refused) {
      set_color(opt_color.className === "off");
    }
    // after the change, so that a screen reader hears the new state
    release(opt_color);
    notice(`Color ${opt_color.className}`);
  }

  function do_paste() {
    release(opt_paste);
    if (refused) {
      return;
    }
    // Browsers only offer the clipboard to pages served over HTTPS or from localhost.
    if (!navigator.clipboard?.readText) {
      notice("Paste needs HTTPS or localhost");
      return;
    }
    navigator.clipboard.readText().then(
      (text) => {
        if (text) {
          // Send line breaks as the Enter key does.
          if (queue(text.replace(/\r?\n/g, "\r"))) {
            debug("Pasted");
          }
        }
      },
      () => {
        notice("Clipboard access was denied");
      },
    );
  }

  // Where requests go. fetch refuses an address with a username and password,
  // which a page's own may have. The browser still sends the login it used to
  // load the page.
  const address = new URL("u", document.baseURI);
  address.username = "";
  address.password = "";

  // Sends the body to the server.
  function post(body, options) {
    return fetch(address, {
      method: "POST",
      // Shows the server that this request comes from its own page.
      headers: { "X-Achilterm": "1" },
      body,
      // A reply that is a redirect is not what the server sends, and the keys
      // would go on to wherever it says.
      redirect: "error",
      ...options,
    });
  }

  // Sends the fields, and returns what came back. The status is 0 if no whole
  // answer arrived.
  async function request() {
    try {
      const response = await post(params, {
        // A request that gets no answer fails, and is tried again.
        signal: AbortSignal.timeout(15000),
      });
      return {
        status: response.status,
        session: response.headers.get("X-Achilterm-Session"),
        type: response.headers.get("Content-Type"),
        text: await response.text(),
      };
    } catch {
      return { status: 0, session: null, type: null, text: "" };
    }
  }

  // The reply's screen, or null if it isn't whole XML.
  function parse_screen(type, text) {
    if (!/[/+]xml\b/i.test(type)) {
      return null;
    }
    const xml = new DOMParser().parseFromString(text, "text/xml");
    // A parser reports an error in the document it returns.
    return xml.getElementsByTagName("parsererror").length ? null : xml;
  }

  async function update() {
    if (sending) {
      return;
    }
    sending = true;
    sled.className = "on";
    let end = piece;
    // Don't split a character that takes two code units.
    if (/[\ud800-\udbff]/.test(keybuf.charAt(end - 1))) {
      end--;
    }
    const keys = keybuf.slice(0, end);
    params.set("k", keys);
    // Output usually follows input shortly, so wait only 100 ms after this reply,
    // even if the screen hasn't changed yet, which doubles this.
    if (keys) {
      rmax = 50;
    }
    keybuf = keybuf.slice(end);
    // After a lost response, ask for the whole screen again.
    if (retrying) {
      params.set("f", 1);
    } else {
      params.delete("f");
    }
    const { status, session, type, text } = await request();
    sled.className = "off";
    const screen = status === 200 && parse_screen(type, text);
    // A screen that starts a session but doesn't name it can't be used,
    // and asking again would start another terminal each time.
    const unnamed = screen && !session && !params.get("s");
    // Keep a new session's ID even if its screen can't be used.
    if (status === 200 && session) {
      params.set("s", session);
    }
    if (screen && session) {
      if (retrying) {
        retrying = false;
        tilde = false;
        debug("Reconnected. Check the last command: some input may be lost.");
      }
      if (screen.documentElement.tagName === "pre") {
        dterm.innerHTML = text;
        div.classList.add("shown");
        rmax = 100;
      } else {
        rmax = Math.min(rmax * 2, 2000);
      }
      sending = false;
      // Anything typed or changed while waiting for this reply
      // goes at once.
      timeout = window.setTimeout(update, keybuf ? 1 : rmax);
    } else if (!unnamed && ([0, 200, 408, 429].includes(status) || status >= 500)) {
      // The server or the connection may only be away briefly. Sending
      // part of what was typed could run the wrong command, so drop it.
      retrying = true;
      keybuf = "";
      sending = false;
      // With 429, the server explains why it didn't take the input.
      debug(
        status === 429 && text
          ? `${text} The rest was dropped.`
          : `Connection lost, retrying. Typing is ignored. Status:${status}`,
      );
      // Without a session, each request starts a terminal: ask less often.
      timeout = window.setTimeout(update, params.get("s") ? 2000 : 10000);
    } else {
      // The server refused this page, and would again.
      refused = true;
      debug(
        unnamed
          ? "The reply had no session ID. Check that no proxy removes it."
          : text || `Connection error status:${status}`,
      );
    }
  }

  // Sends the next request now, or as soon as the reply to the last one arrives.
  // While reconnecting, requests keep to their slower pace.
  function update_soon() {
    if (!sending && !retrying) {
      window.clearTimeout(timeout);
      timeout = window.setTimeout(update, 1);
    }
  }

  // Returns whether the input will be sent.
  function queue(s) {
    // Whatever is typed or pasted ends the wait that follows Option-N.
    tilde = false;
    if (retrying || refused) {
      return false;
    }
    keybuf += s;
    update_soon();
    return true;
  }

  // Keys that don't type a character, and what a Linux console sends for them.
  const special_keys = new Map([
    ["Backspace", "\x7f"],
    ["Tab", "\t"],
    ["Escape", "\x1b"],
    ["ArrowUp", "\x1b[A"],
    ["ArrowDown", "\x1b[B"],
    ["ArrowRight", "\x1b[C"],
    ["ArrowLeft", "\x1b[D"],
    ["Home", "\x1b[1~"],
    ["Insert", "\x1b[2~"],
    ["Delete", "\x1b[3~"],
    ["End", "\x1b[4~"],
    ["PageUp", "\x1b[5~"],
    ["PageDown", "\x1b[6~"],
    ["F1", "\x1b[[A"],
    ["F2", "\x1b[[B"],
    ["F3", "\x1b[[C"],
    ["F4", "\x1b[[D"],
    ["F5", "\x1b[[E"],
    ["F6", "\x1b[17~"],
    ["F7", "\x1b[18~"],
    ["F8", "\x1b[19~"],
    ["F9", "\x1b[20~"],
    ["F10", "\x1b[21~"],
    ["F11", "\x1b[23~"],
    ["F12", "\x1b[24~"],
  ]);
  // With Alt, the keys that move or edit do what they do without it, so that
  // the browser doesn't act on them, such as by going back a page. Sending
  // anything else for the arrows can upset programs such as zsh or vim.
  const editing_keys = [
    "ArrowUp",
    "ArrowDown",
    "ArrowRight",
    "ArrowLeft",
    "Home",
    "End",
    "PageUp",
    "PageDown",
    "Insert",
    "Delete",
  ];
  // Ctrl with these characters, in addition to Ctrl with a letter.
  const control_keys = new Map([
    [" ", "\x00"],
    ["@", "\x00"],
    ["[", "\x1b"],
    ["\\", "\x1c"],
    ["]", "\x1d"],
    ["6", "\x1e"],
    ["^", "\x1e"],
    ["-", "\x1f"],
    ["_", "\x1f"],
  ]);

  function is_altgr(ev) {
    // AltGr types characters, though some systems also report Ctrl and Alt.
    // Macs have no AltGr, but Firefox there reports it for Option.
    return !mac && ev.getModifierState("AltGraph");
  }

  function letter(ev) {
    if (/^[a-z]$/i.test(ev.key)) {
      return ev.key.toLowerCase();
    }
    // On other layouts, such as Cyrillic, and when Option turns a letter key into
    // an accent (a "dead key"), use the key's position.
    const accent = mac && ev.altKey && ev.key === "Dead";
    const foreign = ev.key.length === 1 && ev.key.charCodeAt(0) > 127;
    if ((accent || foreign) && /^Key[A-Z]$/.test(ev.code)) {
      return ev.code.charAt(3).toLowerCase();
    }
    return "";
  }

  // Punctuation and digits that a U.S. keyboard types.
  const ascii_symbol = /^[!-@[-`{-~]$/;
  // What the other keys of a U.S. keyboard type, without and with Shift.
  const us_keys = new Map([
    ["Digit1", "1!"],
    ["Digit2", "2@"],
    ["Digit3", "3#"],
    ["Digit4", "4$"],
    ["Digit5", "5%"],
    ["Digit6", "6^"],
    ["Digit7", "7&"],
    ["Digit8", "8*"],
    ["Digit9", "9("],
    ["Digit0", "0)"],
    ["Backquote", "`~"],
    ["Minus", "-_"],
    ["Equal", "=+"],
    ["BracketLeft", "[{"],
    ["BracketRight", "]}"],
    ["Backslash", "\\|"],
    ["Semicolon", ";:"],
    ["Quote", "'\""],
    ["Comma", ",<"],
    ["Period", ".>"],
    ["Slash", "/?"],
    ["Space", "  "],
  ]);

  // What to send for Alt, or Option on a Mac, with a key that types a character,
  // if anything.
  function alt_character(ev) {
    // Many layouts need Option to type characters such as [ ] | { } @ and ~.
    if (mac && ascii_symbol.test(ev.key)) {
      return ev.key;
    }
    let c = letter(ev);
    if (c) {
      return `\x1b${ev.shiftKey ? c.toUpperCase() : c}`;
    }
    if (mac) {
      // Option changes what a key types, so go by the key's position.
      c = us_keys.get(ev.code);
      if (c) {
        return `\x1b${c[ev.shiftKey ? 1 : 0]}`;
      }
    } else if (ascii_symbol.test(ev.key) && !ev.code.startsWith("Numpad")) {
      // The number pad is left alone: Windows enters characters with it.
      return `\x1b${ev.key}`;
    }
  }

  function send_key(ev, k) {
    ev.preventDefault();
    ev.stopPropagation();
    queue(k);
  }

  // Enter or Space is being held down after pressing a button or link.
  let pressing = false;

  // The link that an element is or is inside, if any.
  function link_of(element) {
    return element?.closest?.("a");
  }

  // Whether a key is for a button or link that has the focus, as from a screen
  // reader.
  function presses_control(ev) {
    if (!["Enter", " "].includes(ev.key)) {
      return false;
    }
    const link = ev.key === "Enter" && link_of(ev.target);
    if (ev.target === opt_color || ev.target === opt_paste || link) {
      pressing = true;
    } else if (pressing && ev.repeat) {
      // It gave up the focus, but the repeats aren't for the terminal.
      ev.preventDefault();
    } else {
      pressing = false;
    }
    return pressing;
  }

  // Special keys and Ctrl or Alt combinations. Anything not sent here is left
  // to the browser, and characters then arrive as keypress events.
  function keydown(ev) {
    // A refused page leaves every key to the browser, so it can be reloaded.
    if (refused || presses_control(ev)) {
      return;
    }
    if (ev.metaKey) {
      tilde = false;
      return;
    }
    if (tilde && !["Shift", "Control", "Alt", "CapsLock"].includes(ev.key)) {
      // As in other Mac programs, Space after Option-N types a tilde.
      if (ev.code === "Space" && !ev.ctrlKey) {
        return send_key(ev, "~");
      }
      // Any other key means that Option-N was Alt-N, followed by that key.
      queue("\x1bn");
    }
    if (ev.isComposing || is_altgr(ev)) {
      return;
    }
    // While reconnecting, typing is ignored, so leave Ctrl-Shift-R to reload the
    // page. F5 and Ctrl-R stay blocked: pressed from habit, they would lose a
    // terminal that may yet come back.
    if (retrying && ev.ctrlKey && ev.shiftKey && letter(ev) === "r") {
      return;
    }
    if (ev.ctrlKey && ev.altKey) {
      return;
    }
    let k;
    if (ev.ctrlKey) {
      const c = letter(ev);
      if (c) {
        k = String.fromCharCode(c.charCodeAt(0) - 96); // Ctrl-A..Z
      } else {
        k = control_keys.get(ev.key);
      }
    } else if (ev.altKey) {
      if (mac && ev.key === "Dead" && ev.code === "KeyN" && !ev.shiftKey) {
        // The browser doesn't say what this key types, so wait for the next.
        tilde = true;
        ev.preventDefault();
      } else if (ev.key === "Backspace") {
        k = "\x1b\x7f"; // deletes a word in shells such as bash and zsh
      } else if (editing_keys.includes(ev.key)) {
        k = special_keys.get(ev.key);
      } else {
        k = alt_character(ev);
      }
    } else if (special_keys.has(ev.key)) {
      k = special_keys.get(ev.key);
    }
    if (k !== undefined) {
      send_key(ev, k);
    }
  }

  function keypress(ev) {
    if (
      refused ||
      presses_control(ev) ||
      ev.metaKey ||
      ((ev.ctrlKey || ev.altKey) && !is_altgr(ev))
    ) {
      return;
    }
    if (ev.key === "Enter") {
      send_key(ev, "\r");
    } else if (ev.charCode) {
      send_key(ev, String.fromCodePoint(ev.charCode));
    }
  }

  // A key pressed after leaving the window or clicking isn't what follows
  // Option-N.
  function forget_tilde() {
    tilde = false;
  }

  // No mouse button may move the focus to a link, as not all of them click it.
  function keep_focus(ev) {
    if (link_of(ev.target)) {
      ev.preventDefault();
    }
  }

  // A followed link, which opens elsewhere, gives up the focus.
  function release_link(ev) {
    const link = link_of(ev.target);
    if (link) {
      release(link);
    }
  }

  // Reloading or coming back starts a new terminal, so have the browser ask
  // before leaving one that may still be running.
  function confirm_leaving(ev) {
    if (params.get("s") && !refused) {
      ev.preventDefault();
      ev.returnValue = true; // for browsers where that isn't enough
    }
  }

  // Tell the server this page is gone, so that its terminal ends now and not
  // after the timeout, and doesn't count against the limits meanwhile. A page
  // kept to be shown again by Back isn't gone.
  function close_session(ev) {
    const session = params.get("s");
    if (ev.persisted || !session) {
      return;
    }
    // keepalive lets the request finish after the page has.
    post(new URLSearchParams({ s: session, x: 1 }), { keepalive: true }).catch(() => {});
  }

  function init() {
    sled.append("\xb7");
    sled.className = "off";
    dstat.append(sled, " ");
    opt_add(opt_color, "Colors");
    set_color(true);
    opt_add(opt_paste, "Paste");
    dstat.append(sdebug);
    dstat.className = "stat";
    div.append(dstat, dterm);
    opt_color.addEventListener("click", do_color, true);
    opt_paste.addEventListener("click", do_paste, true);
    // Assigned, not added, so that if a page has several terminals, only the
    // last one gets the keys.
    document.onkeypress = keypress;
    document.onkeydown = keydown;
    document.addEventListener("mousedown", keep_focus);
    document.addEventListener("click", release_link);
    window.addEventListener("beforeunload", confirm_leaving);
    window.addEventListener("pagehide", close_session);
    window.addEventListener("blur", forget_tilde);
    window.addEventListener("mousedown", forget_tilde);
    timeout = window.setTimeout(update, 100);
  }

  init();
};
