// CommonJS, because the packages are installed by pre-commit, outside this
// project, where `require` finds them but `import` doesn't.
const js = require("@eslint/js");
const globals = require("globals");

module.exports = [
  js.configs.recommended,
  {
    files: ["achilterm/**/*.js"],
    languageOptions: {
      ecmaVersion: "latest",
      sourceType: "script",
      globals: {
        ...globals.browser,
      },
    },
    rules: {
      "no-unused-vars": ["error", { vars: "all", args: "none" }],
      "no-var": "error",
      "prefer-const": "error",
      "prefer-arrow-callback": "error",
      eqeqeq: "error",
      curly: ["error", "all"],
    },
  },
];
