import type { ApiEvent, SessionRecord } from "./api";

export type NodeStatus = "pending" | "running" | "verified" | "failed";

export interface NodeTool {
  id: string;
  tool: string;
  args: string;
  result: string;
  state: NodeStatus;
}

export interface TaskNode {
  id: "plan" | "execute" | "verify" | "result";
  index: string;
  title: string;
  en: string;
  status: NodeStatus;
  summary: string;
  input: string[];
  tools: NodeTool[];
  observations: string[];
  evidenceIds: string[];
}

function parseJson(text: string | null | undefined): Record<string, unknown> | null {
  if (!text) return null;
  try {
    const value = JSON.parse(text) as unknown;
    return value && typeof value === "object" && !Array.isArray(value)
      ? (value as Record<string, unknown>)
      : null;
  } catch {
    return null;
  }
}

export function eventText(event: ApiEvent): string {
  return event.result_summary ?? event.args_summary ?? "";
}

export function lastRunEnd(events: ApiEvent[]): ApiEvent | undefined {
  for (let index = events.length - 1; index >= 0; index -= 1) {
    if (events[index].event === "run_end") return events[index];
  }
  return undefined;
}

function runEndPayload(events: ApiEvent[]): Record<string, unknown> | null {
  return parseJson(lastRunEnd(events)?.result_summary);
}

function statusForTool(event: ApiEvent): NodeStatus {
  const text = (event.result_summary ?? "").toLowerCase();
  if (text.startsWith("error") || text.includes('"ok":false') || text.includes('"ok": false')) {
    return "failed";
  }
  return "verified";
}

export function buildNodes(events: ApiEvent[], session: SessionRecord): TaskNode[] {
  const runEnd = lastRunEnd(events);
  const payload = runEndPayload(events);
  const endSuccess = runEnd ? Boolean(payload?.success) : false;
  const endKnown = Boolean(runEnd);
  const active = session.status === "running" || session.status === "stopping";

  const plannerEvents = events.filter((event) => event.event === "planner");
  const taskStarts = events.filter((event) => event.event === "task_start");
  const toolCalls = events.filter((event) => event.event === "tool_call");
  const toolResults = events.filter((event) => event.event === "tool_result");
  const verifiers = events.filter((event) => event.event === "verifier");
  const kbUpdates = events.filter((event) => event.event === "kb_update");

  const tools: NodeTool[] = [];
  const usedResultIds = new Set<string>();
  for (const call of toolCalls) {
    const matching = toolResults.find(
      (result) =>
        result.tool === call.tool &&
        (result.id ?? "") > (call.id ?? "") &&
        !usedResultIds.has(result.id ?? ""),
    );
    if (matching?.id) {
      usedResultIds.add(matching.id);
    }
    tools.push({
      id: call.id ?? "—",
      tool: call.tool ?? "tool",
      args: call.args_summary ?? "",
      result: matching?.result_summary ?? "",
      state: matching
        ? statusForTool(matching)
        : active
          ? "running"
          : endKnown
            ? "failed"
            : "pending",
    });
  }
  for (const result of toolResults) {
    if (!usedResultIds.has(result.id ?? "")) {
      tools.push({
        id: result.id ?? "—",
        tool: result.tool ?? "tool",
        args: "",
        result: result.result_summary ?? "",
        state: statusForTool(result),
      });
    }
  }

  const acceptedVerifier = verifiers.some((event) =>
    (event.result_summary ?? "").toLowerCase().startsWith("accepted"),
  );
  const rejectedVerifier = verifiers.some((event) =>
    (event.result_summary ?? "").toLowerCase().startsWith("rejected"),
  );

  const planStatus: NodeStatus =
    taskStarts.length > 0
      ? "verified"
      : plannerEvents.length > 0
        ? "running"
        : endKnown
          ? "failed"
          : "pending";
  const executeStatus: NodeStatus =
    toolCalls.length === 0
      ? endKnown && !endSuccess
        ? "failed"
        : "pending"
      : endKnown
        ? endSuccess
          ? "verified"
          : "failed"
        : "running";
  const verifyStatus: NodeStatus =
    acceptedVerifier
      ? "verified"
      : rejectedVerifier
        ? "failed"
        : endKnown
          ? "failed"
          : "pending";
  const resultStatus: NodeStatus = endKnown
    ? endSuccess
      ? "verified"
      : "failed"
    : active
      ? "running"
      : "pending";

  return [
    {
      id: "plan",
      index: "01",
      title: "计划",
      en: "PLAN",
      status: planStatus,
      summary: taskStarts[0]?.result_summary ?? plannerEvents[0]?.result_summary ?? "等待 Planner",
      input: [
        ...plannerEvents.map((event) => eventText(event)),
        ...taskStarts.map((event) => event.args_summary ?? eventText(event)),
      ].filter(Boolean),
      tools: [],
      observations: [],
      evidenceIds: [...plannerEvents, ...taskStarts]
        .map((event) => event.id)
        .filter((id): id is string => Boolean(id)),
    },
    {
      id: "execute",
      index: "02",
      title: "执行",
      en: "EXECUTE",
      status: executeStatus,
      summary: toolCalls.length
        ? `${toolCalls.length} 次工具调用 / ${toolResults.length} 次观察`
        : "等待 Executor 工具调用",
      input: taskStarts.map((event) => event.args_summary ?? eventText(event)).filter(Boolean),
      tools,
      observations: [
        ...toolResults.map((event) => eventText(event)),
        ...kbUpdates.map((event) => eventText(event)),
      ].filter(Boolean),
      evidenceIds: [...toolCalls, ...toolResults, ...kbUpdates]
        .map((event) => event.id)
        .filter((id): id is string => Boolean(id)),
    },
    {
      id: "verify",
      index: "03",
      title: "验证",
      en: "VERIFY",
      status: verifyStatus,
      summary: verifiers.length
        ? eventText(verifiers[verifiers.length - 1])
        : "等待本地 verifier",
      input: verifiers.map((event) => event.args_summary ?? "candidate submitted").filter(Boolean),
      tools: [],
      observations: verifiers.map((event) => eventText(event)).filter(Boolean),
      evidenceIds: verifiers
        .map((event) => event.id)
        .filter((id): id is string => Boolean(id)),
    },
    {
      id: "result",
      index: "04",
      title: "结果",
      en: "RESULT",
      status: resultStatus,
      summary: runEnd
        ? `${String(payload?.stop_reason ?? session.stop_reason ?? "run_end")} / ${
            endSuccess ? "verified" : "failed"
          }`
        : active
          ? "运行中，等待 run_end"
          : "等待会话启动",
      input: [`task=${session.task_id}`, `mode=${session.mode}`],
      tools: [],
      observations: [runEnd?.result_summary ?? session.summary ?? ""].filter(Boolean),
      evidenceIds: [runEnd?.id, ...events.filter((event) => event.event === "task_end").map((event) => event.id)]
        .filter((id): id is string => Boolean(id)),
    },
  ];
}

export function eventTone(event: ApiEvent): string {
  if (event.event === "verifier") {
    return (event.result_summary ?? "").startsWith("accepted") ? "mint" : "red";
  }
  if (event.event === "planner" || event.event === "context_compaction") return "amber";
  if (event.event === "tool_call" || event.event === "tool_result" || event.event === "kb_update") {
    return "cyan";
  }
  if (event.event === "run_end") {
    return parseJson(event.result_summary)?.success ? "mint" : "red";
  }
  return "mint";
}

export const eventLabels: Record<string, string> = {
  run_start: "RUN START",
  planner: "PLANNER",
  task_start: "TASK START",
  tool_call: "TOOL CALL",
  tool_result: "TOOL RESULT",
  kb_update: "KB UPDATE",
  llm_call: "LLM CALL",
  verifier: "VERIFIER",
  context_compaction: "COMPACT",
  task_end: "TASK END",
  run_end: "RUN END",
};
