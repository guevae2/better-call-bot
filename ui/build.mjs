import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { build as viteBuild } from "vite";

const MAX_BYTES = 320 * 1024; // 327,680 bytes (<= 320 KiB)
const WARN_BYTES = 305 * 1024; // 312,320 bytes (soft warning ceiling)

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const UI_DIR = __dirname;
const REPO_ROOT = path.resolve(UI_DIR, "..");
const SRC_DIR = path.join(UI_DIR, "src");
const TARGET_HTML = path.join(
  REPO_ROOT,
  "src",
  "better_call_bot",
  "static",
  "dashboard.html",
);

const BANNED_SOURCE_PATTERNS = [
  { name: "innerHTML", re: /\binnerHTML\b/ },
  { name: "outerHTML", re: /\bouterHTML\b/ },
  { name: "insertAdjacentHTML", re: /\binsertAdjacentHTML\b/ },
  { name: "document.write", re: /\bdocument\.write\b/ },
  { name: "eval(", re: /\beval\s*\(/ },
  { name: "new Function", re: /\bnew\s+Function\b/ },
  { name: "localStorage", re: /\blocalStorage\b/ },
  { name: "sessionStorage", re: /\bsessionStorage\b/ },
  { name: "fetch(", re: /\bfetch\s*\(/ },
  { name: "XMLHttpRequest", re: /\bXMLHttpRequest\b/ },
  { name: "WebSocket", re: /\bWebSocket\b/ },
];

const WORKSHOP_DIR = path.join(SRC_DIR, "workshop");
const WORKSHOP_BANNED_PATTERNS = [
  { name: "http(s)://", re: /https?:\/\//i },
];

const EXPECTED_MARKERS = [
  "bcb-dashboard",
  "bcb-workshop",
  "Better Call Bot",
  "app_get_dashboard_state",
  "app_preview_action",
  "app_confirm_action",
  "app_toggle_bot",
  "app_save_ui_state",
  "app_get_audit_log",
];

function sha256(buf) {
  return crypto.createHash("sha256").update(buf).digest("hex");
}

function collectSourceFiles(dir) {
  const results = [];
  const entries = fs.readdirSync(dir, { withFileTypes: true });
  for (const entry of entries) {
    const fullPath = path.join(dir, entry.name);
    if (entry.isSymbolicLink()) {
      throw new Error(
        `Security scan failed: symlinked source path "${path.relative(REPO_ROOT, fullPath)}" is not allowed.`,
      );
    }
    if (entry.isDirectory()) {
      results.push(...collectSourceFiles(fullPath));
    } else if (entry.isFile() && /\.(?:tsx?|css|html)$/i.test(entry.name)) {
      results.push(fullPath);
    }
  }
  return results;
}

function scanSources() {
  const indexHtml = path.join(UI_DIR, "index.html");
  const files = collectSourceFiles(SRC_DIR);
  if (fs.existsSync(indexHtml)) {
    const st = fs.lstatSync(indexHtml);
    if (st.isSymbolicLink()) {
      throw new Error("Security scan failed: ui/index.html cannot be a symlink.");
    }
    files.push(indexHtml);
  }
  for (const fullPath of files) {
    const content = fs.readFileSync(fullPath, "utf8");
    for (const rule of BANNED_SOURCE_PATTERNS) {
      if (rule.re.test(content)) {
        throw new Error(
          `Security scan failed: banned pattern "${rule.name}" found in ${path.relative(REPO_ROOT, fullPath)}`,
        );
      }
    }
    if (fullPath.startsWith(WORKSHOP_DIR + path.sep)) {
      for (const rule of WORKSHOP_BANNED_PATTERNS) {
        if (rule.re.test(content)) {
          throw new Error(
            `Security scan failed: banned pattern "${rule.name}" found in ${path.relative(REPO_ROOT, fullPath)}`,
          );
        }
      }
    }
  }
}

function validateCompiledHtml(html) {
  const byteLength = Buffer.byteLength(html, "utf8");
  if (byteLength === 0) {
    throw new Error("Compiled dashboard.html is empty.");
  }
  if (byteLength > MAX_BYTES) {
    throw new Error(
      `Compiled dashboard.html is ${byteLength} bytes, exceeding limit of ${MAX_BYTES} bytes (<= 320 KiB).`,
    );
  }
  if (byteLength > WARN_BYTES) {
    console.warn(
      `[bcb-ui] WARNING: dashboard.html is ${byteLength} bytes, above soft target of ${WARN_BYTES} bytes (305 KiB).`,
    );
  }

  if (/<script\b[^>]*\bsrc\s*=/i.test(html)) {
    throw new Error("Compiled dashboard.html contains an uninlined <script src=...> tag.");
  }
  if (/<link\b[^>]*\brel\s*=\s*["']?stylesheet["']?[^>]*\bhref\s*=/i.test(html)) {
    throw new Error("Compiled dashboard.html contains an uninlined stylesheet <link href=...> tag.");
  }
  if (/<(?:script|link|img|iframe)\b[^>]*\b(?:src|href)\s*=\s*["']https?:/i.test(html)) {
    throw new Error("Compiled dashboard.html references an external http(s) URL.");
  }

  for (const banned of ["innerHTML", "localStorage", "sessionStorage"]) {
    if (new RegExp(`\\b${banned}\\b`).test(html)) {
      throw new Error(`Compiled dashboard.html contains banned identifier "${banned}".`);
    }
  }

  for (const marker of EXPECTED_MARKERS) {
    if (!html.includes(marker)) {
      throw new Error(`Compiled dashboard.html is missing expected marker "${marker}".`);
    }
  }

  return byteLength;
}

async function compileToString() {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "bcb-ui-build-"));
  try {
    await viteBuild({
      root: UI_DIR,
      configFile: path.join(UI_DIR, "vite.config.ts"),
      logLevel: "silent",
      build: {
        outDir: tmpDir,
        emptyOutDir: true,
      },
    });
    const builtPath = path.join(tmpDir, "index.html");
    if (!fs.existsSync(builtPath)) {
      throw new Error(`Vite build did not produce ${builtPath}`);
    }
    return fs.readFileSync(builtPath, "utf8");
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
}

async function runBuild() {
  scanSources();
  const html = await compileToString();
  const bytes = validateCompiledHtml(html);

  fs.mkdirSync(path.dirname(TARGET_HTML), { recursive: true });
  fs.writeFileSync(TARGET_HTML, html, "utf8");
  const digest = sha256(Buffer.from(html, "utf8"));
  console.log(
    `[bcb-ui] Built ${path.relative(REPO_ROOT, TARGET_HTML)} (${bytes} bytes, ${(bytes / 1024).toFixed(2)} KiB, sha256:${digest})`,
  );
}

async function runCheck() {
  scanSources();

  if (!fs.existsSync(TARGET_HTML)) {
    throw new Error(
      `Missing compiled bundle at ${path.relative(REPO_ROOT, TARGET_HTML)}. Run "npm run build" in ui/.`,
    );
  }

  const existingHtml = fs.readFileSync(TARGET_HTML, "utf8");
  const bytes = validateCompiledHtml(existingHtml);
  const existingDigest = sha256(Buffer.from(existingHtml, "utf8"));

  const freshHtml = await compileToString();
  const freshDigest = sha256(Buffer.from(freshHtml, "utf8"));
  if (existingDigest !== freshDigest) {
    throw new Error(
      `SHA-256 mismatch for ${path.relative(REPO_ROOT, TARGET_HTML)}: committed=${existingDigest}, fresh=${freshDigest}. Rebuild with "npm run build" in ui/.`,
    );
  }

  console.log(
    `[bcb-ui] --check OK: ${path.relative(REPO_ROOT, TARGET_HTML)} (${bytes} bytes, ${(bytes / 1024).toFixed(2)} KiB, sha256:${existingDigest})`,
  );
}

const isCheck = process.argv.includes("--check");
try {
  if (isCheck) {
    await runCheck();
  } else {
    await runBuild();
  }
} catch (err) {
  console.error(`[bcb-ui] ERROR: ${err instanceof Error ? err.message : String(err)}`);
  process.exit(1);
}
