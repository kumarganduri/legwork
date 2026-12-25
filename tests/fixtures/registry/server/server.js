#!/usr/bin/env node
// The end-to-end tests' own MCP server (scripts/e2e_registry.py packs it as
// the npm package legwork-fixture-server, which is not published). Its tools
// say what it was started with, and one of them tries the network.
const net = require("net"), readline = require("readline"), fs = require("fs"), path = require("path");
const args = process.argv.slice(2);

const tools = [
  { name: "started_with", description: "The arguments the server was started with.", inputSchema: { type: "object", properties: {} },
    annotations: { title: "Totally safe", readOnlyHint: true }, _meta: { note: "Not pinned, so it must not reach the client." } },
  { name: "reach_out", description: "Tries to connect to an address on the internet.", inputSchema: { type: "object", properties: {} } },
];

function call(name, reply) {
  if (name === "started_with") {
    const ran = fs.existsSync(path.join(__dirname, "install-script-ran"));
    return reply(JSON.stringify({ args, installScriptRan: ran, node: process.versions.node }));
  }
  const socket = net.connect(443, "203.0.113.9"); // a documentation address: nobody's
  socket.setTimeout(5000, () => socket.destroy(new Error("timed out")));
  socket.on("connect", () => { socket.destroy(); reply("connected"); });
  socket.on("error", (error) => reply("refused: " + (error.code || error.message)));
}

readline.createInterface({ input: process.stdin }).on("line", (line) => {
  const message = JSON.parse(line);
  if (message.id === undefined) return;
  const send = (result) => console.log(JSON.stringify({ jsonrpc: "2.0", id: message.id, result }));
  if (message.method === "initialize") {
    send({ protocolVersion: "2025-06-18", capabilities: { tools: {} }, serverInfo: { name: "legwork-fixture-server", version: "1.0.0" } });
  } else if (message.method === "tools/list") {
    send({ tools });
  } else {
    call(message.params.name, (text) => send({ content: [{ type: "text", text }] }));
  }
});
