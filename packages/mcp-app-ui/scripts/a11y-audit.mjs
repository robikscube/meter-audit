import { readFileSync, existsSync, statSync } from "node:fs";
import { createServer } from "node:http";
import { extname, join, resolve } from "node:path";
import axe from "axe-core";
import { chromium } from "playwright-core";

const STATIC_DIR = resolve("storybook-static");
const HOST_THEMES = ["claude-light", "claude-dark", "vscode-dark", "chatgpt-light"];

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".mjs": "application/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".woff2": "font/woff2",
  ".map": "application/json",
};

function findBrowserExecutable() {
  const candidates = [
    "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
    "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
    "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
  ];
  for (const c of candidates) {
    if (existsSync(c)) return c;
  }
  return undefined;
}

function startStaticServer(dir) {
  return new Promise((res, rej) => {
    const server = createServer((req, resp) => {
      const reqPath = (req.url ?? "/").split("?")[0] || "/";
      const safeRel = reqPath.replace(/^\/+/, "").replace(/\.\./g, "");
      let filePath = join(dir, safeRel || "index.html");
      if (!existsSync(filePath) || statSync(filePath).isDirectory()) {
        filePath = join(dir, "index.html");
      }
      const ext = extname(filePath);
      resp.writeHead(200, { "Content-Type": MIME[ext] ?? "application/octet-stream" });
      resp.end(readFileSync(filePath));
    });
    server.on("error", rej);
    server.listen(0, "127.0.0.1", () => {
      const addr = server.address();
      res({ server, port: addr.port });
    });
  });
}

async function main() {
  const indexJson = JSON.parse(readFileSync(join(STATIC_DIR, "index.json"), "utf8"));
  const stories = Object.values(indexJson.entries).filter((e) => e.type === "story");

  const { server, port } = await startStaticServer(STATIC_DIR);
  const executablePath = findBrowserExecutable();
  const browser = await chromium.launch({
    headless: true,
    executablePath,
    args: ["--no-sandbox", "--disable-gpu"],
  });

  const violations = [];
  let checks = 0;

  try {
    const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
    const page = await context.newPage();

    for (const story of stories) {
      for (const theme of HOST_THEMES) {
        const url = `http://127.0.0.1:${port}/iframe.html?id=${encodeURIComponent(story.id)}&viewMode=story&globals=hostTheme:${theme}`;
        await page.goto(url, { waitUntil: "domcontentloaded" });
        await page.waitForSelector("#storybook-root > *", { timeout: 10000 });
        await page.waitForTimeout(120);

        await page.addScriptTag({ content: axe.source });
        const result = await page.evaluate(async () => {
          return await window.axe.run(document.body, {
            runOnly: {
              type: "tag",
              values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"],
            },
          });
        });

        checks += 1;
        const severe = result.violations.filter(
          (v) => v.impact === "critical" || v.impact === "serious",
        );
        if (severe.length > 0) {
          violations.push({
            story: story.id,
            theme,
            issues: severe.map((v) => ({
              id: v.id,
              impact: v.impact,
              help: v.help,
              nodes: v.nodes.slice(0, 3).map((n) => `${n.target.join(" ")} :: ${n.failureSummary ?? ""}`),
            })),
          });
        }
      }
    }
    await context.close();
  } finally {
    await browser.close();
    server.close();
  }

  console.log(
    `\nA11y Audit Summary: ${stories.length} stories x ${HOST_THEMES.length} host themes = ${checks} checks`,
  );
  if (violations.length > 0) {
    console.error(`FAIL: ${violations.length} story/theme combinations have critical/serious violations:\n`);
    for (const item of violations) {
      console.error(`- [${item.theme}] ${item.story}`);
      for (const issue of item.issues) {
        console.error(`    ${issue.impact.toUpperCase()} ${issue.id}: ${issue.help}`);
        for (const n of issue.nodes) {
          console.error(`      -> ${n.replace(/\s+/g, " ").trim()}`);
        }
      }
    }
    process.exit(1);
  }
  console.log("PASS: 0 critical, 0 serious violations across all stories and all 4 host themes.");
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
