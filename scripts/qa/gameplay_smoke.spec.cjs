#!/usr/bin/env node

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const http = require("node:http");
const { spawn } = require("node:child_process");
const { chromium } = require("playwright");

const REPO_ROOT = path.resolve(__dirname, "..", "..");
const DEFAULT_CONFIG = "scripts/qa/gameplay_smoke.config.json";
const DEFAULT_OUTPUT_ROOT = path.join("output", "playwright", "gameplay-smoke");

function resolveFromRepo(inputPath) {
  if (!inputPath) {
    return REPO_ROOT;
  }
  return path.isAbsolute(inputPath) ? inputPath : path.resolve(REPO_ROOT, inputPath);
}

function loadSmokeConfig() {
  const configPath = resolveFromRepo(process.env.GAMEPLAY_SMOKE_CONFIG || DEFAULT_CONFIG);
  const raw = fs.readFileSync(configPath, "utf8");
  const config = JSON.parse(raw);
  return { config, configPath };
}

function getByPath(value, dotPath) {
  if (!dotPath) {
    return value;
  }
  return dotPath.split(".").reduce((current, segment) => {
    if (current === undefined || current === null) {
      return undefined;
    }
    if (/^\d+$/.test(segment)) {
      return current[Number(segment)];
    }
    return current[segment];
  }, value);
}

function compareValues(actual, assertion) {
  if (Object.prototype.hasOwnProperty.call(assertion, "equals")) {
    assert.deepStrictEqual(actual, assertion.equals);
    return;
  }
  if (Object.prototype.hasOwnProperty.call(assertion, "notEquals")) {
    assert.notDeepStrictEqual(actual, assertion.notEquals);
    return;
  }
  if (Object.prototype.hasOwnProperty.call(assertion, "includes")) {
    assert.ok(
      String(actual).includes(assertion.includes),
      `expected ${JSON.stringify(actual)} to include ${JSON.stringify(assertion.includes)}`,
    );
    return;
  }
  throw new Error(`unsupported assertion for path ${assertion.path || "<root>"}`);
}

function runAssertions(state, assertions, label) {
  for (const assertion of assertions || []) {
    const actual = getByPath(state, assertion.path);
    try {
      compareValues(actual, assertion);
    } catch (error) {
      throw new Error(`${label} assertion failed at ${assertion.path || "<root>"}: ${error.message}`);
    }
  }
}

function contentTypeFor(filePath) {
  const ext = path.extname(filePath).toLowerCase();
  switch (ext) {
    case ".css":
      return "text/css; charset=utf-8";
    case ".html":
      return "text/html; charset=utf-8";
    case ".js":
      return "text/javascript; charset=utf-8";
    case ".json":
      return "application/json; charset=utf-8";
    case ".png":
      return "image/png";
    default:
      return "application/octet-stream";
  }
}

async function startStaticApp(appConfig) {
  const rootDir = resolveFromRepo(appConfig.rootDir);
  const entry = (appConfig.entry || "index.html").replace(/^\/+/, "");

  const server = http.createServer((request, response) => {
    const requestUrl = new URL(request.url || "/", "http://127.0.0.1");
    const requestedPath = requestUrl.pathname === "/" ? `/${entry}` : requestUrl.pathname;
    const candidate = path.resolve(rootDir, `.${decodeURIComponent(requestedPath)}`);

    if (!candidate.startsWith(rootDir + path.sep) && candidate !== rootDir) {
      response.writeHead(403);
      response.end("forbidden");
      return;
    }

    let filePath = candidate;
    if (fs.existsSync(filePath) && fs.statSync(filePath).isDirectory()) {
      filePath = path.join(filePath, "index.html");
    }
    if (!fs.existsSync(filePath)) {
      response.writeHead(404);
      response.end("not found");
      return;
    }

    response.writeHead(200, { "Content-Type": contentTypeFor(filePath) });
    fs.createReadStream(filePath).pipe(response);
  });

  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address();
  return {
    describe: `static server ${rootDir}`,
    stop: async () =>
      new Promise((resolve, reject) => {
        server.close((error) => (error ? reject(error) : resolve()));
      }),
    url: `http://127.0.0.1:${port}/${entry}`,
  };
}

async function waitForUrl(url, timeoutMs, processHandle) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (processHandle && processHandle.exitCode !== null) {
      throw new Error(`smoke app exited early with code ${processHandle.exitCode}`);
    }
    try {
      const response = await fetch(url, { redirect: "manual" });
      if (response.ok || response.status === 304) {
        return;
      }
    } catch (error) {
      // Retry until the timeout expires.
    }
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  throw new Error(`timed out waiting for ${url}`);
}

async function stopChildProcess(child) {
  if (!child || child.exitCode !== null) {
    return;
  }
  child.kill("SIGTERM");
  await new Promise((resolve) => {
    const timer = setTimeout(() => {
      if (child.exitCode === null) {
        child.kill("SIGKILL");
      }
    }, 2_000);
    child.once("exit", () => {
      clearTimeout(timer);
      resolve();
    });
  });
}

async function startCommandApp(appConfig) {
  const command = appConfig.command;
  if (!command) {
    throw new Error("command app config requires app.command");
  }

  const child = spawn(command, {
    cwd: resolveFromRepo(appConfig.cwd || "."),
    env: { ...process.env, ...(appConfig.env || {}) },
    shell: true,
    stdio: ["ignore", "pipe", "pipe"],
  });
  let output = "";
  child.stdout.on("data", (chunk) => {
    output += chunk.toString();
  });
  child.stderr.on("data", (chunk) => {
    output += chunk.toString();
  });

  const url = appConfig.url || appConfig.readyUrl;
  if (!url) {
    await stopChildProcess(child);
    throw new Error("command app config requires app.url or app.readyUrl");
  }

  try {
    await waitForUrl(url, appConfig.startupTimeoutMs || 30_000, child);
  } catch (error) {
    await stopChildProcess(child);
    throw new Error(`${error.message}\n\nProcess output:\n${output}`.trim());
  }

  return {
    describe: `command app ${command}`,
    stop: async () => {
      await stopChildProcess(child);
    },
    url: appConfig.url || appConfig.readyUrl,
  };
}

async function startUrlApp(appConfig) {
  const url = appConfig.url;
  if (!url) {
    throw new Error("url app config requires app.url");
  }
  await waitForUrl(url, appConfig.startupTimeoutMs || 10_000);
  return {
    describe: `existing url ${url}`,
    stop: async () => {},
    url,
  };
}

async function startApp(config) {
  const type = config.app && config.app.type;
  switch (type) {
    case "command":
      return startCommandApp(config.app);
    case "static":
      return startStaticApp(config.app);
    case "url":
      return startUrlApp(config.app);
    default:
      throw new Error(`unsupported app.type ${type || "<missing>"}`);
  }
}

function outputRoot() {
  return resolveFromRepo(process.env.GAMEPLAY_SMOKE_OUTPUT_DIR || DEFAULT_OUTPUT_ROOT);
}

function createArtifactDir() {
  const timestamp = new Date().toISOString().replace(/[:.]/g, "-");
  const dirPath = path.join(outputRoot(), timestamp);
  fs.mkdirSync(dirPath, { recursive: true });
  return dirPath;
}

async function readRenderedState(page) {
  const rendered = await page.evaluate(() => {
    if (typeof window.render_game_to_text !== "function") {
      throw new Error("window.render_game_to_text is not defined");
    }
    return window.render_game_to_text();
  });

  if (typeof rendered === "string") {
    return JSON.parse(rendered);
  }
  if (rendered && typeof rendered === "object") {
    return rendered;
  }
  throw new Error("render_game_to_text must return a JSON string or object");
}

async function applyAction(page, action) {
  switch (action.type) {
    case "advanceTime":
      await page.evaluate((ms) => {
        if (typeof window.advanceTime !== "function") {
          throw new Error("window.advanceTime is not defined");
        }
        window.advanceTime(ms);
      }, action.ms);
      return;
    case "click":
      await page.click(action.selector);
      return;
    case "press":
      await page.keyboard.press(action.key);
      return;
    default:
      throw new Error(`unsupported smoke action ${action.type}`);
  }
}

async function runSmoke() {
  const { config: smokeConfig, configPath: smokeConfigPath } = loadSmokeConfig();
  const artifactDir = createArtifactDir();
  const consoleErrors = [];
  let runtime;
  let browser;
  let context;
  let page;

  try {
    runtime = await startApp(smokeConfig);
    browser = await chromium.launch({ headless: process.env.GAMEPLAY_SMOKE_HEADED !== "1" });
    context = await browser.newContext({
      viewport: smokeConfig.viewport || {
        height: 900,
        width: 1440,
      },
    });
    page = await context.newPage();

    page.on("console", (message) => {
      if (message.type() === "error") {
        consoleErrors.push(`[console] ${message.text()}`);
      }
    });
    page.on("pageerror", (error) => {
      consoleErrors.push(`[pageerror] ${error.message}`);
    });

    await page.goto(runtime.url, { waitUntil: "networkidle" });
    await page.waitForSelector(smokeConfig.ready.selector, {
      timeout: smokeConfig.ready.timeoutMs || 15_000,
    });

    const readyVisible = await page.locator(smokeConfig.ready.selector).isVisible();
    assert.equal(readyVisible, true, `expected ${smokeConfig.ready.selector} to be visible`);

    const hookStatus = await page.evaluate(() => ({
      advanceTime: typeof window.advanceTime === "function",
      renderGameToText: typeof window.render_game_to_text === "function",
    }));
    assert.equal(hookStatus.renderGameToText, true, "window.render_game_to_text must be defined");
    assert.equal(hookStatus.advanceTime, true, "window.advanceTime must be defined");

    const beforeState = await readRenderedState(page);
    runAssertions(beforeState, smokeConfig.assertions && smokeConfig.assertions.before, "before");

    if (smokeConfig.start && smokeConfig.start.selector) {
      await page.click(smokeConfig.start.selector);
    }
    if (smokeConfig.start && smokeConfig.start.key) {
      await page.keyboard.press(smokeConfig.start.key);
    }
    if (smokeConfig.start && smokeConfig.start.advanceTimeMs) {
      await applyAction(page, { ms: smokeConfig.start.advanceTimeMs, type: "advanceTime" });
    }

    for (const action of smokeConfig.inputs || []) {
      await applyAction(page, action);
    }

    const afterState = await readRenderedState(page);
    runAssertions(afterState, smokeConfig.assertions && smokeConfig.assertions.after, "after");

    for (const changedPath of (smokeConfig.assertions && smokeConfig.assertions.changePaths) || []) {
      assert.notDeepStrictEqual(
        getByPath(afterState, changedPath),
        getByPath(beforeState, changedPath),
        `expected ${changedPath} to change during gameplay smoke`,
      );
    }

    const screenshotSelector = smokeConfig.captureSelector || smokeConfig.ready.selector;
    const screenshotPath = path.join(artifactDir, "gameplay-smoke.png");
    await page.locator(screenshotSelector).screenshot({ path: screenshotPath });
    fs.writeFileSync(path.join(artifactDir, "state-before.json"), JSON.stringify(beforeState, null, 2));
    fs.writeFileSync(path.join(artifactDir, "state-after.json"), JSON.stringify(afterState, null, 2));
    fs.writeFileSync(
      path.join(artifactDir, "metadata.json"),
      JSON.stringify(
        {
          app: runtime.describe,
          artifactDir: path.relative(REPO_ROOT, artifactDir),
          configPath: path.relative(REPO_ROOT, smokeConfigPath),
          consoleErrors,
        },
        null,
        2,
      ),
    );

    if (consoleErrors.length > 0) {
      throw new Error(`browser console errors detected:\n${consoleErrors.join("\n")}`);
    }

    console.log(`gameplay smoke passed`);
    console.log(`config: ${path.relative(REPO_ROOT, smokeConfigPath)}`);
    console.log(`app: ${runtime.describe}`);
    console.log(`artifacts: ${path.relative(REPO_ROOT, artifactDir)}`);
  } finally {
    if (context) {
      await context.close();
    }
    if (browser) {
      await browser.close();
    }
    if (runtime) {
      await runtime.stop();
    }
  }
}

runSmoke().catch((error) => {
  console.error(error.stack || error.message);
  process.exit(1);
});
