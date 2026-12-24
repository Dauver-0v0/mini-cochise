/**
 * Shared helpers for the Tools page (MCP server / import dialogs).
 * Extracted from ToolsPage.tsx to keep the page component focused on state.
 */
import type {
  McpConnection,
  McpRuntime,
  McpServer,
  McpTemplate,
  McpTransport,
} from "../../api";
import { splitLines } from "../../components/ui";

export const MCP_JSON_PLACEHOLDER = `{
  "mcpServers": {
    "filesystem": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "[ALLOWED_DIR]"]
    }
  }
}`;

/** Parse `KEY=VALUE` lines for MCP env; values keep everything after the first `=`. */
export function parseEnvLines(text: string): { env: Record<string, string>; error?: string } {
  const env: Record<string, string> = {};
  for (const line of splitLines(text)) {
    const index = line.indexOf("=");
    if (index <= 0) {
      return { env, error: `环境变量需为 KEY=VALUE（每行一个）：${line}` };
    }
    const key = line.slice(0, index).trim();
    const value = line.slice(index + 1);
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(key)) {
      return { env, error: `环境变量名不合法：${key}` };
    }
    env[key] = value;
  }
  return { env };
}

/** Parse `KEY=VALUE` lines for MCP HTTP headers; values keep everything after the first `=`. */
export function parseHeaderLines(text: string): {
  headers: Record<string, string>;
  error?: string;
} {
  const headers: Record<string, string> = {};
  for (const line of splitLines(text)) {
    const index = line.indexOf("=");
    if (index <= 0) {
      return { headers, error: `HTTP Header 需为 KEY=VALUE（每行一个）：${line}` };
    }
    const key = line.slice(0, index).trim();
    const value = line.slice(index + 1);
    if (key.length > 128 || !/^[A-Za-z0-9!#$%&'*+.^_`|~-]+$/.test(key)) {
      return { headers, error: `Header 名不合法：${key}` };
    }
    if (/[\r\n\0]/.test(value)) {
      return { headers, error: `Header 值不得包含换行或 NUL：${key}` };
    }
    headers[key] = value;
  }
  return { headers };
}

/** Cap long stderr / connection logs before rendering them in a <pre>. */
export function truncateLog(text: string, max = 8000): string {
  if (!text) return "";
  if (text.length <= max) return text;
  return `${text.slice(0, max)}\n…（已截断，共 ${text.length} 字符）`;
}

export function formatServerInfo(info: unknown): string {
  if (info === null || info === undefined) return "—";
  if (typeof info === "string") return info.trim() || "—";
  if (typeof info === "object") {
    const record = info as Record<string, unknown>;
    const name = typeof record.name === "string" ? record.name : "";
    const version = typeof record.version === "string" ? record.version : "";
    if (name && version) return `${name} ${version}`;
    if (name) return name;
    if (version) return version;
    try {
      return JSON.stringify(info);
    } catch {
      return String(info);
    }
  }
  return String(info);
}

export function schemaText(schema: unknown): string {
  if (!schema || typeof schema !== "object") {
    return JSON.stringify({ type: "object" }, null, 2);
  }
  try {
    return JSON.stringify(schema, null, 2);
  } catch {
    return String(schema);
  }
}

export function serverTransport(server: McpServer): McpTransport {
  return server.transport === "http" ? "http" : "stdio";
}

export function serverRuntime(server: McpServer): McpRuntime {
  return server.runtime === "host" ? "host" : "container";
}

export const EMPTY_MCP_CONNECTION: McpConnection = {
  state: "stopped",
  restarts: 0,
  last_error: "",
  latency_ms: null,
  active_connections: 0,
};

/** Convert a backend template into the `{"mcpServers": {...}}` JSON shown in the import box. */
export function templateImportText(template: McpTemplate): string {
  const config = template.config;
  let root: Record<string, unknown>;
  if (config && typeof config === "object" && !Array.isArray(config)) {
    const obj = config as Record<string, unknown>;
    if (
      obj.mcpServers &&
      typeof obj.mcpServers === "object" &&
      !Array.isArray(obj.mcpServers)
    ) {
      root = { mcpServers: obj.mcpServers };
    } else if (typeof obj.command === "string" || typeof obj.url === "string") {
      // Single-server shorthand: wrap it under the template id as the server name.
      const name = (template.id || template.name || "server").trim() || "server";
      root = { mcpServers: { [name]: obj } };
    } else {
      root = { mcpServers: obj };
    }
  } else {
    root = { mcpServers: {} };
  }
  return JSON.stringify(root, null, 2);
}

export function jobTone(status: string): string {
  if (status === "failed") return "pill--bad";
  if (status === "completed") return "pill--ok";
  return "pill--warn";
}
