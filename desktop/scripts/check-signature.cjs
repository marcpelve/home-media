// Would an installed Home Media accept this update? Does the same check as the
// app's updater (tauri-plugin-updater, verify_signature): the file and its
// .sig against the `pubkey` in a tauri.conf.json.
//
//   node scripts/check-signature.cjs <tauri.conf.json>
//       only: is its pubkey a usable key?
//   node scripts/check-signature.cjs <tauri.conf.json> <file> [version]
//       checks <file> with <file>.sig, and the version it was signed for
//
// The .pub file of a new key works in place of tauri.conf.json.
//
// release.yml runs it with the tauri.conf.json of the version that is out now:
// that is the key the installed apps have. AGENTS.md, "Changing the signing key".
const crypto = require("crypto");
const fs = require("fs");

const fail = (msg) => { console.error("ERROR: " + msg); process.exit(1); };
const id = (bytes) => Buffer.from(bytes).reverse().toString("hex").toUpperCase();
// Both files are a small text (minisign's format) in base64.
const lines = (text) => Buffer.from(text.trim(), "base64").toString("utf8").split(/\r?\n/);

function publicKey(confFile) {
  const text = fs.readFileSync(confFile, "utf8");
  const pubkey = confFile.endsWith(".pub") ? text : JSON.parse(text).plugins?.updater?.pubkey || "";
  const raw = Buffer.from(lines(pubkey)[1] || "", "base64"); // "Ed", 8 bytes id, 32 bytes key
  if (raw.length !== 42 || raw.toString("latin1", 0, 2) !== "Ed")
    fail(`the pubkey in ${confFile} is not a key: it must be the whole text of the .pub file`);
  const der = Buffer.concat([Buffer.from("302a300506032b6570032100", "hex"), raw.subarray(10)]);
  return { id: id(raw.subarray(2, 10)), key: crypto.createPublicKey({ key: der, format: "der", type: "spki" }) };
}

const [conf, file, version] = process.argv.slice(2);
if (!conf) fail("usage: node scripts/check-signature.cjs <tauri.conf.json> [<file> [version]]");
const pub = publicKey(conf);
console.log(`public key ${pub.id} (${conf})`);
if (file) {
  // comment / "ED", 8 bytes id, 64 bytes signature / trusted comment / its signature
  const [, sigLine = "", comment = "", commentSig = ""] = lines(fs.readFileSync(file + ".sig", "utf8"));
  const sig = Buffer.from(sigLine, "base64");
  if (sig.length !== 74) fail(`${file}.sig is not a signature`);
  const signer = id(sig.subarray(2, 10));
  if (signer !== pub.id)
    fail(`signed with key ${signer}, but installed apps only accept key ${pub.id}: they would refuse this update`);
  const data = fs.readFileSync(file);
  // "ED" signs the BLAKE2b hash of the file, the older "Ed" the file itself.
  const message = sig.toString("latin1", 0, 2) === "ED" ? crypto.createHash("blake2b512").update(data).digest() : data;
  if (!crypto.verify(null, message, pub.key, sig.subarray(10))) fail(`the signature does not fit ${file}`);
  const trusted = comment.replace(/^trusted comment: /, "");
  if (!crypto.verify(null, Buffer.concat([sig.subarray(10), Buffer.from(trusted)]), pub.key, Buffer.from(commentSig, "base64")))
    fail(`the comment in ${file}.sig was changed`);
  const signedFor = trusted.split("\t").find((f) => f.startsWith("version:"))?.slice("version:".length);
  if (version && signedFor !== version) fail(`signed for version ${signedFor || "(none)"}, not ${version}`);
  console.log(`signature OK: ${file} (${trusted.replace(/\t/g, ", ")})`);
}
