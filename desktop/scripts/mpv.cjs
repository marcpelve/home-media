// The mpv this version is built with: the one named in
// backend/app/mpv_pin.json, checked by sha256, for releases and local builds
// alike. Until 0.5.0 local builds copied C:\ai\mpv\mpv.exe, so what was
// tested wasn't quite what a release shipped.
//
//   node scripts/mpv.cjs                   download it into desktop/.mpv/
//   node scripts/mpv.cjs archive <folder>  the checked .7z only (mpv-mirror.yml)
//
// build.cjs calls stage() on every build. Downloads are kept in desktop/.mpv/
// (gitignored). To change mpv, change mpv_pin.json (AGENTS.md, "mpv").
const { execFileSync } = require("child_process");
const crypto = require("crypto");
const fs = require("fs");
const path = require("path");

const root = path.resolve(__dirname, "..");
const PIN = path.join(root, "..", "backend", "app", "mpv_pin.json");
const CACHE = path.join(root, ".mpv");
// Our own copy (mpv-mirror.yml): shinchiro deletes builds after some weeks.
const MIRROR = "https://github.com/marcpelve/home-media/releases/download/mpv-builds/";
// Unpacks .7z on a PC without 7-Zip.
const SEVENZR = {
  url: "https://github.com/ip7z/7zip/releases/download/26.02/7zr.exe",
  sha256: "56b8cc9f4971cef253644fafe54063ed7fdca551d4dee0f8c6baa81b855acd72",
};

const readPin = () => JSON.parse(fs.readFileSync(PIN, "utf8"));
const archiveName = (pin) => pin.url.split("/").pop();

function sha256(file) {
  const hash = crypto.createHash("sha256");
  const fd = fs.openSync(file, "r");
  try {
    const buf = Buffer.alloc(1 << 20);
    for (let n; (n = fs.readSync(fd, buf, 0, buf.length, null)) > 0; ) hash.update(buf.subarray(0, n));
  } finally { fs.closeSync(fd); }
  return hash.digest("hex");
}

const isGood = (file, want) => fs.existsSync(file) && sha256(file) === want;

// The first url that gives the right file. A wrong one is never kept.
async function download(urls, want, file) {
  const problems = [];
  for (const url of urls) {
    try {
      console.log("downloading " + url);
      const res = await fetch(url);
      if (!res.ok) throw new Error("HTTP " + res.status);
      const data = Buffer.from(await res.arrayBuffer());
      const got = crypto.createHash("sha256").update(data).digest("hex");
      if (got !== want) throw new Error("wrong sha256 " + got);
      fs.mkdirSync(path.dirname(file), { recursive: true });
      fs.writeFileSync(file + ".part", data);
      fs.renameSync(file + ".part", file);
      return;
    } catch (e) {
      problems.push(`${url}: ${e.message}${e.cause ? " (" + (e.cause.code || e.cause.message) + ")" : ""}`);
    }
  }
  throw new Error("couldn't download " + path.basename(file) + "\n  " + problems.join("\n  "));
}

async function getArchive(pin, folder) {
  const file = path.join(folder, archiveName(pin));
  if (!isGood(file, pin.sha256)) await download([pin.url, MIRROR + archiveName(pin)], pin.sha256, file);
  return file;
}

async function sevenZip() {
  for (const exe of ["7z", "C:\\Program Files\\7-Zip\\7z.exe"]) {
    try { execFileSync(exe, ["i"], { stdio: "ignore" }); return exe; } catch (e) { /* not this one */ }
  }
  if (process.platform !== "win32") throw new Error("7z is needed to unpack mpv");
  const exe = path.join(CACHE, "7zr.exe");
  if (!isGood(exe, SEVENZR.sha256)) await download([SEVENZR.url], SEVENZR.sha256, exe);
  return exe;
}

// desktop/.mpv/<build>-<commit>/ with the pinned files, downloaded if needed.
async function ensure(pin = readPin()) {
  const dir = path.join(CACHE, pin.build + "-" + pin.commit);
  const names = Object.keys(pin.files);
  const bad = () => names.filter((n) => !isGood(path.join(dir, n), pin.files[n]));
  if (bad().length) {
    const archive = await getArchive(pin, CACHE);
    execFileSync(await sevenZip(), ["e", "-y", "-o" + dir, archive, ...names], { stdio: ["ignore", "ignore", "inherit"] });
    fs.rmSync(archive, { force: true });
    if (bad().length) throw new Error("unpacked, but not the pinned file: " + bad().join(", "));
  }
  return dir;
}

// Next to home-media.exe, where the installed app looks for it.
async function stage(folder) {
  const pin = readPin();
  if (Object.keys(pin.files).some((n) => !isGood(path.join(folder, n), pin.files[n]))) {
    const dir = await ensure(pin);
    for (const n of Object.keys(pin.files)) fs.copyFileSync(path.join(dir, n), path.join(folder, n));
  }
  console.log(`mpv: ${pin.build} (${pin.commit}), sha256 checked`);
}

module.exports = { stage };

if (require.main === module) {
  const [what, folder] = process.argv.slice(2);
  (what === "archive" ? getArchive(readPin(), path.resolve(folder)) : ensure())
    .then((p) => console.log(p))
    .catch((e) => { console.error("ERROR: " + e.message); process.exit(1); });
}
