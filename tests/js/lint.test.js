const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");

// pre-commit needs the version twice, and only the second is what runs.
test("the ESLint hook installs the version its rev names", () => {
  const config = fs.readFileSync(path.join(__dirname, "../../.pre-commit-config.yaml"), "utf8");
  const rev = /mirrors-eslint\s+rev: v(\S+)/.exec(config);
  const installed = /- eslint@(\S+)/.exec(config);
  assert.equal(installed[1], rev[1]);
});
