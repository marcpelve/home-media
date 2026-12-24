// Frontend build (CommonJS: package.json is "type": "module"): copy src/ -> dist/ (the frontendDist Tauri embeds) and
// stamp a content hash onto the references to every .js and .css file in
// index.html. Also stamps the app and the staged backend with what they were
// built from (build-info.cjs).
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
const { buildInfo } = require("./build-info.cjs");
const mpv = require("./mpv.cjs");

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
// Every file in src/ must be in index.html: a new one that isn't would only be
// noticed as a missing function in the app.
for (const file of fs.readdirSync(dist).filter((f) => /\.(js|css)$/.test(f))) {
  const escaped = file.replace(/\./g, "\\.");
  // "main.js" or "main.js?v=anything", in either quote style.
  const re = new RegExp(`(["'])${escaped}(?:\\?v=[^"']*)?\\1`, "g");
  if (!re.test(html)) throw new Error(`index.html does not reference ${file}`);
  html = html.replace(re, `$1${file}?v=${hashOf(file)}$1`);
}

const info = buildInfo(root);
const json = JSON.stringify(info);
// In index.html rather than a file of its own, which WebView2 could cache.
const attr = json.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");
if (!html.includes("</head>")) throw new Error("index.html has no </head>");
html = html.replace("</head>", () => `  <meta name="hm-build" content="${attr}" />\n</head>`);
fs.writeFileSync(indexPath, html);
// The backend is staged before this runs (build-test.bat, sync-main.bat,
// build-tauri-msvc.bat, release.yml).
const staged = path.join(root, "src-tauri", "resources", "home-media");
if (fs.existsSync(staged)) fs.writeFileSync(path.join(staged, "build.json"), json + "\n");
else console.log("no staged backend: only the app is stamped");

// The Google client for Drive sign-in, when this build has one: release.yml
// passes the repository's secrets (backend/app/drive_client.py). Its values are
// never printed. Without them, an earlier build's file must not stay behind.
const clientFile = path.join(staged, "drive-client.json");
const clientId = (process.env.DRIVE_CLIENT_ID || "").trim();
const clientSecret = (process.env.DRIVE_CLIENT_SECRET || "").trim();
fs.rmSync(clientFile, { force: true });
if (clientId && clientSecret && fs.existsSync(staged)) {
  fs.writeFileSync(clientFile, JSON.stringify({ client_id: clientId, client_secret: clientSecret }));
  console.log("Google Drive client: built in");
} else console.log("Google Drive client: none, Settings will ask for one");

// mpv, last: it can need the network, and a build without it must fail.
(fs.existsSync(staged) ? mpv.stage(staged) : Promise.resolve())
  .then(() => console.log("dist/ built (assets stamped): " + json))
  .catch((e) => { console.error("ERROR: no mpv for this build: " + e.message); process.exit(1); });
