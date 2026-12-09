const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");

// pre-commit needs the version twice, and only the second is what runs.
const CONFIG = path.join(__dirname, "../../.pre-commit-config.yaml");
// The source distribution has the tests, but not this file.
const skip = !fs.existsSync(CONFIG);

test("the ESLint hook installs the version its rev names", { skip }, () => {
  const config = fs.readFileSync(CONFIG, "utf8");
  // The rev is a commit, and the comment after it names the version.
  const rev = /mirrors-eslint\s+rev: \w+\s+# frozen: v(\S+)/.exec(config);
  const installed = /- eslint@(\S+)/.exec(config);
  assert.equal(installed[1], rev[1]);
});
