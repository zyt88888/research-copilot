import { spawn } from "node:child_process";
import { closeSync, mkdirSync, mkdtempSync, openSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { basename, dirname, join, resolve } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath } from "node:url";

const self = fileURLToPath(import.meta.url);
const web = resolve(dirname(self), "..");
const repo = resolve(web, "..");
const host = "127.0.0.1";
const webPort = 3100;
const backendPort = Number(process.env.PW_BACKEND_PORT || 18083);
const origin = `http://${host}:${webPort}`;
const backendOrigin = `http://${host}:${backendPort}`;

async function serveNext() {
  // The programmatic server listens in this process; no npm/cmd/next-dev wrapper.
  const next = (await import("next")).default;
  const tsconfigPath = join(process.env.NEXT_DIST_DIR, "tsconfig.json");
  mkdirSync(join(web, process.env.NEXT_DIST_DIR), { recursive: true });
  writeFileSync(join(web, tsconfigPath), JSON.stringify({
    extends: "../../../tsconfig.json", include: ["../../../next-env.d.ts", "../../../**/*.ts", "../../../**/*.tsx"],
  }));
  const app = next({ dev: true, dir: web, hostname: host, port: webPort });
  try {
    await app.prepare();
    const server = createServer(app.getRequestHandler());
    server.once("error", error => { console.error(error); process.exitCode = 1; void app.close(); });
    server.listen(webPort, host);
  } catch (error) {
    await app.close();
    throw error;
  }
}

function checkPort(port) {
  return new Promise((resolvePort, reject) => {
    const probe = createServer();
    probe.once("error", reject);
    probe.listen(port, host, () => probe.close(error => error ? reject(error) : resolvePort()));
  });
}

function launch(command, args, cwd, env, stdio) {
  const child = spawn(command, args, { cwd, env, shell: false, windowsHide: true, stdio });
  const state = { child, result: null };
  state.done = new Promise(resolveExit => {
    const finish = result => { state.result = result; resolveExit(result); };
    child.once("error", error => finish({ error, code: 1 }));
    child.once("exit", (code, signal) => finish({ code, signal }));
  });
  return state;
}

async function waitReady(child, url, seconds) {
  const deadline = Date.now() + seconds * 1000;
  while (Date.now() < deadline) {
    if (child.result) throw new Error(`Service exited before ${url}`, { cause: child.result.error });
    try {
      const response = await fetch(url, { signal: AbortSignal.timeout(3000), redirect: "manual" });
      const ready = response.ok;
      await response.body?.cancel();
      if (ready && !child.result) return;
    } catch { /* service startup is still in progress */ }
    await delay(300);
  }
  throw new Error(`Service not ready in ${seconds}s: ${url}`);
}

async function waitExit(state, ms) {
  const timer = new AbortController();
  try {
    return await Promise.race([state.done, delay(ms, null, { signal: timer.signal, ref: false })]);
  } finally { timer.abort(); }
}

async function stop(state) {
  if (!state || state.result) return;
  state.child.kill("SIGTERM");
  if (await waitExit(state, 4000)) return;
  state.child.kill("SIGKILL");
  if (!await waitExit(state, 4000)) throw new Error(`PID ${state.child.pid} did not exit`);
}

async function run() {
  if (!Number.isInteger(backendPort) || backendPort < 1024 || backendPort > 65535 || backendPort === webPort)
    throw new Error("PW_BACKEND_PORT must be a valid port different from 3100");
  await Promise.all([checkPort(webPort), checkPort(backendPort)]);
  const parent = join(repo, "data", "pw");
  mkdirSync(parent, { recursive: true });
  const runDir = mkdtempSync(join(parent, "compat-"));
  console.log(`Test artifacts: ${runDir}`);
  const data = join(runDir, "db");
  const distDir = `.next/cache/${basename(runDir)}`;
  const env = { ...process.env,
    NEXT_DIST_DIR: distDir, PW_TS_CONFIG: `${distDir}/tsconfig.json`,
    PW_EXTERNAL_SERVERS: "1", PW_DATA_DIR: data, PW_AUTH_STATE: join(runDir, "auth.json"),
    PW_OUTPUT_DIR: join(runDir, "results"), DATA_DIR: data, DB_PATH: join(data, "app.db"),
    DATABASE_URL: "", LLM_API_KEY: "", EMBEDDING_API_KEY: "", EMBEDDING_PROVIDER: "hash",
    OAUTH_DEMO_ENABLED: "1", COOKIE_SECURE: "0", NEXT_TELEMETRY_DISABLED: "1",
    CORS_ORIGINS: origin, FRONTEND_ORIGIN: origin, BACKEND_INTERNAL: backendOrigin,
  };
  for (const key of Object.keys(env)) if (/^(https?|all)_proxy$/i.test(key)) delete env[key];
  const startService = (name, command, args, cwd) => {
    const fd = openSync(join(runDir, `${name}.log`), "wx");
    try { return launch(command, args, cwd, env, ["ignore", fd, fd]); }
    finally { closeSync(fd); }
  };
  let backend, frontend, tests;
  let interrupted = 0;
  const onInt = () => { interrupted = 130; tests?.child.kill("SIGINT"); frontend?.child.kill(); backend?.child.kill(); };
  const onTerm = () => { interrupted = 143; tests?.child.kill("SIGTERM"); frontend?.child.kill(); backend?.child.kill(); };
  process.once("SIGINT", onInt);
  process.once("SIGTERM", onTerm);
  try {
    backend = startService("backend", env.PYTHON || "python", ["-m", "uvicorn", "app.main:app", "--host", host, "--port", String(backendPort)], join(repo, "backend"));
    await waitReady(backend, `${backendOrigin}/api/health`, 120);
    if (interrupted) return interrupted;
    frontend = startService("frontend", process.execPath, [self, "--serve-next"], web);
    await waitReady(frontend, `${origin}/login`, 180);
    if (interrupted) return interrupted;
    tests = launch(process.execPath, [join(web, "node_modules", "playwright", "cli.js"), "test", "--global-timeout=420000", ...process.argv.slice(2)], web, env, "inherit");
    const result = await waitExit(tests, 435000);
    if (!result) throw new Error("Playwright did not exit within 435s");
    if (result.error) throw result.error;
    return interrupted || result.code || (result.signal ? 1 : 0);
  } catch (error) {
    if (interrupted) return interrupted;
    throw error;
  } finally {
    try {
      const stopped = await Promise.allSettled([stop(tests), stop(frontend), stop(backend)]);
      for (const result of stopped) if (result.status === "rejected") throw result.reason;
      await Promise.all([checkPort(webPort), checkPort(backendPort)]);
      console.log("Test services stopped; ports released.");
    } finally {
      process.removeListener("SIGINT", onInt);
      process.removeListener("SIGTERM", onTerm);
    }
  }
}

try {
  if (process.argv[2] === "--serve-next") await serveNext();
  else process.exitCode = await run();
} catch (error) {
  console.error(error);
  process.exitCode = 1;
}
