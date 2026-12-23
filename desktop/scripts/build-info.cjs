// What a build was made from: version, branch, commit and time. Shown in
// Settings > About and written to backend.log, to tell test builds apart
// (they all have the last release's version number).
//
// build.cjs writes it in two places on every build: into dist/index.html (the
// app) and next to home-media.exe (the backend). The app reuses a backend
// that's already running, so the two can come from different builds; About
// compares them. build-test.bat keeps the staged backend when backend/ hasn't
// changed, and it still gets the new stamp, since it belongs to this build.
const { execFileSync } = require("child_process");
const fs = require("fs");
const path = require("path");

function git(cwd, ...args) {
  try {
    return execFileSync("git", args, { cwd, encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] }).trim();
  } catch (e) {
    return "";
  }
}

// build-test.bat checks out origin/<branch> detached, so there's no current
// branch: use the remote branch that points at the commit, main last.
function branchOf(cwd) {
  const current = git(cwd, "branch", "--show-current");
  if (current) return current;
  const names = git(cwd, "for-each-ref", "--points-at", "HEAD", "--format=%(refname:lstrip=3)", "refs/remotes/origin")
    .split(/\r?\n/).filter((n) => n && n !== "HEAD");
  return names.find((n) => n !== "main") || names[0] || "";
}

// Uncommitted changes to tracked files. By content, not `git status`: every
// Tauri build rewrites src-tauri/gen/schemas with LF line endings, which
// status lists as modified on Windows. gen/ is left out altogether, since the
// build itself writes it.
function hasChanges(cwd) {
  return git(cwd, "diff", "--numstat", "HEAD", "--", ":/", ":(top,exclude)desktop/src-tauri/gen") !== "";
}

// root: the desktop/ folder.
function buildInfo(root, env = process.env, now = new Date()) {
  const conf = JSON.parse(fs.readFileSync(path.join(root, "src-tauri", "tauri.conf.json"), "utf8"));
  // Releases are built by GitHub from a version tag, and nothing else is.
  const release = env.GITHUB_REF_TYPE === "tag";
  return {
    version: conf.version,
    kind: release ? "release" : "test",
    branch: release ? "" : branchOf(root),
    commit: git(root, "rev-parse", "--short=7", "HEAD"),
    // Uncommitted changes: the commit alone doesn't say what was built.
    changed: hasChanges(root),
    built: now.toISOString(),
  };
}

module.exports = { buildInfo };
