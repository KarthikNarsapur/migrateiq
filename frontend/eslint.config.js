import js from "@eslint/js";
import tseslint from "typescript-eslint";
import reactHooks from "eslint-plugin-react-hooks";

const storageMessage =
  "Tokens live in memory only (src/auth/tokenStore.ts). Web storage is allowed only in src/auth/oauth.ts for the PKCE round trip.";

export default tseslint.config(
  { ignores: ["dist/", "node_modules/"] },
  js.configs.recommended,
  ...tseslint.configs.strict,
  {
    files: ["src/**/*.{ts,tsx}"],
    plugins: { "react-hooks": reactHooks },
    rules: {
      ...reactHooks.configs.recommended.rules,
      "no-eval": "error",
      "no-implied-eval": "error",
      "no-new-func": "error",
      "no-restricted-globals": [
        "error",
        { name: "localStorage", message: storageMessage },
        { name: "sessionStorage", message: storageMessage },
        { name: "indexedDB", message: storageMessage },
      ],
      "no-restricted-properties": [
        "error",
        { object: "window", property: "localStorage", message: storageMessage },
        { object: "window", property: "sessionStorage", message: storageMessage },
        { object: "window", property: "indexedDB", message: storageMessage },
        { object: "document", property: "cookie", message: storageMessage },
        { object: "document", property: "write", message: "No document.write." },
        { property: "innerHTML", message: "Render text through React; never set HTML." },
        { property: "outerHTML", message: "Render text through React; never set HTML." },
        { property: "insertAdjacentHTML", message: "Render text through React; never set HTML." },
      ],
      "no-restricted-syntax": [
        "error",
        {
          selector: "JSXAttribute[name.name='dangerouslySetInnerHTML']",
          message: "Never render HTML from data.",
        },
        {
          selector: "JSXAttribute[name.name='style']",
          message: "No inline styles: the CSP allows style-src 'self' only. Use styles.css.",
        },
        {
          selector: "JSXAttribute[name.name=/^on[A-Z]/][value.type='Literal']",
          message: "No string event handlers.",
        },
      ],
    },
  },
  {
    // The one place web storage is allowed: the PKCE verifier, state and nonce for the redirect.
    files: ["src/auth/oauth.ts"],
    rules: {
      "no-restricted-properties": [
        "error",
        { object: "window", property: "localStorage", message: storageMessage },
        { object: "window", property: "indexedDB", message: storageMessage },
        { object: "document", property: "cookie", message: storageMessage },
        { property: "innerHTML", message: "Render text through React; never set HTML." },
      ],
    },
  },
);
