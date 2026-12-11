import { spawn } from "node:child_process";
import { once } from "node:events";
import { createServer } from "node:http";
import { fileURLToPath } from "node:url";

const app = fileURLToPath(new URL("../", import.meta.url));
const next = fileURLToPath(new URL("../node_modules/next/dist/bin/next", import.meta.url));
const host = "127.0.0.1";
const port = "3217";

// Read-only fixture responses for the existing Command Center shell and Agents index.
const responses = new Map([
  ["/auth/me", { role: "founder" }],
  ["/approvals", []],
  ["/system", { pause: { paused: false }, model_mode: "mock" }],
  ["/agents", [{
    key: "director", name: "Central AI Director", department: "Direction",
    role: "Coordinate the founder's requests and report results.",
    model_provider: "mock", model_id: "", status: "active",
  }]],
  ["/tasks", []],
  ["/budget", { month_by_agent: [] }],
]);

const api = createServer((request, response) => {
  const path = request.url?.split("?", 1)[0];
  if (request.method !== "GET") {
    response.writeHead(405, { Allow: "GET" }).end();
  } else if (path === "/events") {
    response.writeHead(204).end();
  } else if (responses.has(path)) {
    response.writeHead(200, { "Content-Type": "application/json", "Cache-Control": "no-store" });
    response.end(JSON.stringify(responses.get(path)));
  } else {
    response.writeHead(404).end();
  }
});

api.listen(0, host);
await once(api, "listening");

try {
  const server = spawn(process.execPath, [next, "dev", "--hostname", host, "--port", port], {
    cwd: app,
    env: { ...process.env, AICO_API_URL: `http://${host}:${api.address().port}`, NEXT_TELEMETRY_DISABLED: "1" },
    stdio: "inherit",
  });
  console.log(`Open http://${host}:${port}/agents for the read-only fixture preview.`);
  const [code] = await once(server, "exit");
  process.exitCode = code ?? 1;
} finally {
  api.closeAllConnections();
  api.close();
}
