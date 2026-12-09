// Frontend build (CommonJS: package.json is "type": "module"): copy src/ -> dist/ (the frontendDist Tauri embeds) and
// stamp a content hash onto the detail.js / main.js / styles.css references in
// index.html.
//
// Why the hash: the Tauri webview (WebView2) caches assets served from
// tauri.localhost across app rebuilds and updates. index.html used a
// hand-bumped `main.js?v=2` that hadn't changed in weeks, so new builds
// kept running the old frontend. A content hash changes exactly when the
// file does. Used by `npm run build` (CI's "Build frontend" step and
// build-tauri.bat).
const crypto = require("crypto");
const fs = require("fs");
const path = require("path");

const root = path.resolve(__dirname, "..");
const src = path.join(root, "src");
const dist = path.join(root, "dist");

fs.rmSync(dist, { recursive: true, force: true });
fs.cpSync(src, dist, { recursive: true });

const hashOf = (file) =>
  crypto
    .createHash("sha256")
    .update(fs.readFileSync(path.join(dist, file)))
    .digest("hex")
    .slice(0, 10);

const indexPath = path.join(dist, "index.html");
let html = fs.readFileSync(indexPath, "utf8");
for (const file of ["detail.js", "main.js", "styles.css"]) {
  const escaped = file.replace(/\./g, "\\.");
  // "main.js" or "main.js?v=anything", in either quote style.
  const re = new RegExp(`(["'])${escaped}(?:\\?v=[^"']*)?\\1`, "g");
  if (!re.test(html)) throw new Error(`index.html does not reference ${file}`);
  html = html.replace(re, `$1${file}?v=${hashOf(file)}$1`);
}
fs.writeFileSync(indexPath, html);
console.log("dist/ built (assets stamped)");
