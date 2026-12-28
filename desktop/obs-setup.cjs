const fs = require("node:fs");
const path = require("node:path");
const crypto = require("node:crypto");
const { Readable, Transform } = require("node:stream");
const { pipeline } = require("node:stream/promises");

const OBS = Object.freeze({
  name: "OBS-Studio-33.0.3-Windows-x64-Installer.exe",
  url: "https://github.com/obsproject/obs-studio/releases/download/33.0.3/OBS-Studio-33.0.3-Windows-x64-Installer.exe",
  sha256: "700be33c01468c2a1e43820bbcc49ba914f570f0f82250022bb680fba43b2a67",
  size: 193809816
});

async function matchesFile(file, spec) {
  try {
    if ((await fs.promises.stat(file)).size !== spec.size) return false;
    const hash = crypto.createHash("sha256");
    for await (const chunk of fs.createReadStream(file)) hash.update(chunk);
    return hash.digest("hex") === spec.sha256;
  } catch (_) { return false; }
}

async function downloadInstaller(directory, fetchFile, progress = () => {}, spec = OBS) {
  await fs.promises.mkdir(directory, { recursive: true });
  const file = path.join(directory, spec.name);
  if (await matchesFile(file, spec)) return file;
  const partial = file + ".part";
  try {
    const response = await fetchFile(spec.url);
    if (!response.ok || !response.body) throw new Error("OBS download failed (HTTP " + response.status + ").");
    const hash = crypto.createHash("sha256");
    let received = 0;
    let percent = -1;
    const meter = new Transform({
      transform(chunk, _encoding, done) {
        received += chunk.length;
        if (received > spec.size) return done(new Error("OBS download exceeded the expected size."));
        hash.update(chunk);
        const next = Math.floor(received * 100 / spec.size);
        if (next !== percent) { percent = next; progress(next); }
        done(null, chunk);
      }
    });
    await pipeline(Readable.fromWeb(response.body), meter, fs.createWriteStream(partial));
    if (received !== spec.size || hash.digest("hex") !== spec.sha256)
      throw new Error("OBS download did not match the expected checksum.");
    await fs.promises.rm(file, { force: true });
    await fs.promises.rename(partial, file);
    return file;
  } catch (error) {
    await fs.promises.rm(partial, { force: true }).catch(() => {});
    throw error;
  }
}

module.exports = { OBS, downloadInstaller, matchesFile };
