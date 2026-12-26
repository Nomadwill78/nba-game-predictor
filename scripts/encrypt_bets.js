// Encrypts the bet tracker data so only someone with the password can read it.
// The repo and the site are public, so bet_history.json is never committed in
// plain text: scripts/paper_bets.py pipes it here and this writes
// bet_history.enc.json. tracker.html asks for the password and decrypts it in
// the browser with the same settings (PBKDF2-SHA256 -> AES-256-GCM).
//
// Usage: TRACKER_PASSWORD=... node scripts/encrypt_bets.js OUT_FILE < plain.json
// Prints "unchanged" (and leaves the file alone) when only generated_at differs,
// so the two-hourly fetcher doesn't commit a new file every run.
const crypto = require("crypto");
const fs = require("fs");

const ITERATIONS = 600000;

function deriveKey(password, salt, iterations) {
  return crypto.pbkdf2Sync(Buffer.from(password, "utf8"), salt, iterations, 32, "sha256");
}

function encrypt(plainText, password) {
  const salt = crypto.randomBytes(16), iv = crypto.randomBytes(12);
  const cipher = crypto.createCipheriv("aes-256-gcm", deriveKey(password, salt, ITERATIONS), iv);
  const body = Buffer.concat([cipher.update(plainText, "utf8"), cipher.final(), cipher.getAuthTag()]);
  return { v: 1, kdf: "PBKDF2-SHA256", iterations: ITERATIONS, cipher: "AES-256-GCM",
           salt: salt.toString("base64"), iv: iv.toString("base64"), data: body.toString("base64") };
}

function decrypt(doc, password) {
  const salt = Buffer.from(doc.salt, "base64"), iv = Buffer.from(doc.iv, "base64");
  const body = Buffer.from(doc.data, "base64");
  const decipher = crypto.createDecipheriv("aes-256-gcm", deriveKey(password, salt, doc.iterations), iv);
  decipher.setAuthTag(body.subarray(body.length - 16));
  return Buffer.concat([decipher.update(body.subarray(0, body.length - 16)), decipher.final()]).toString("utf8");
}

function withoutTimestamp(text) {
  const d = JSON.parse(text);
  delete d.generated_at;
  return JSON.stringify(d);
}

module.exports = { encrypt, decrypt, ITERATIONS };

if (require.main === module) {
  const out = process.argv[2], password = process.env.TRACKER_PASSWORD || "";
  if (!out || !password) { console.error("Usage: TRACKER_PASSWORD=... node encrypt_bets.js OUT_FILE < plain.json"); process.exit(2); }
  const plain = fs.readFileSync(0, "utf8");
  try {
    const old = JSON.parse(fs.readFileSync(out, "utf8"));
    if (withoutTimestamp(decrypt(old, password)) === withoutTimestamp(plain)) { console.log("unchanged"); process.exit(0); }
  } catch (_) { /* no file yet, or the password changed: write a new one */ }
  fs.writeFileSync(out, JSON.stringify(encrypt(plain, password)) + "\n");
  console.log("written");
}
