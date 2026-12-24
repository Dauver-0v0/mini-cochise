import {
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type FormEvent,
} from "react";
import {
  api,
  type McpServer,
  type PermissionMode,
  type ReasoningEffort,
  type SessionRecord,
  type Skill,
} from "../api";
import {
  DEFAULT_PERMISSION_MODE,
  PERMISSION_MODE_META,
  mcpToolFullName,
} from "../labels";
import { useApp } from "../state";
import { Modal } from "./Modal";
import { Field, Icon, TermEn, errorMessage } from "./ui";

export interface NewSessionModalProps {
  open: boolean;
  project: { id: string; name?: string | null; target_url?: string | null } | null;
  onClose: () => void;
  onCreated: (session: SessionRecord) => void;
}

const REASONING_OPTIONS: Array<{ value: ReasoningEffort; label: string }> = [
  { value: "auto", label: "自动" },
  { value: "low", label: "低" },
  { value: "medium", label: "中" },
  { value: "high", label: "高" },
];

const PERMISSION_OPTIONS: Array<{
  value: PermissionMode;
  title: string;
  en: string;
  desc: string;
  tag?: string;
}> = [
  {
    value: "qa",
    title: "仅问答",
    en: "Read-only Q&A",
    desc: "只读，不调用工具",
  },
  {
    value: "sandbox",
    title: "沙箱",
    en: "Sandbox",
    desc: "高风险工具需审批",
    tag: "默认",
  },
  {
    value: "full",
    title: "完全权限",
    en: "Full access",
    desc: "跳过审批，仍受 scope/白名单/容器隔离约束",
  },
];

const EMPTY_FORM = {
  title: "",
  instructions: "",
  reasoning: "auto" as ReasoningEffort,
  teamEnabled: false,
  permission: DEFAULT_PERMISSION_MODE as PermissionMode,
};

/** 0.6.2: base built-ins sent together with any selected plugin/MCP tool. */
const DEFAULT_ALLOWED_TOOLS = ["run_shell", "read_file", "http_request"];

interface ExtensionOption {
  /** Name passed in `allowed_tools` (plugin name or composed MCP tool name). */
  id: string;
  kind: "plugin" | "mcp";
  label: string;
  detail: string;
}

/**
 * Shared "新建会话" dialog used by the sidebar and the project workspace.
 * Every open starts from a blank form so a previous session's instructions are
 * never reused or copied into a new session.
 */
export function NewSessionModal({
  open,
  project,
  onClose,
  onCreated,
}: NewSessionModalProps) {
  const formId = useId();
  const { settings } = useApp();
  const [title, setTitle] = useState(EMPTY_FORM.title);
  const [instructions, setInstructions] = useState(EMPTY_FORM.instructions);
  const [reasoning, setReasoning] = useState<ReasoningEffort>(EMPTY_FORM.reasoning);
  const [teamEnabled, setTeamEnabled] = useState(EMPTY_FORM.teamEnabled);
  const [permission, setPermission] = useState<PermissionMode>(EMPTY_FORM.permission);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  /* 0.6.2: optional skills + plugin/MCP tools */
  const [skills, setSkills] = useState<Skill[]>([]);
  const [extensions, setExtensions] = useState<ExtensionOption[]>([]);
  const [optionsLoading, setOptionsLoading] = useState(false);
  const [optionsError, setOptionsError] = useState("");
  const [selectedSkills, setSelectedSkills] = useState<string[]>([]);
  const [selectedTools, setSelectedTools] = useState<string[]>([]);

  /* Only the latest open request may populate the options lists (a slow
     response from a previous open must not overwrite a fresh form). */
  const optionsSeqRef = useRef(0);
  const loadOptions = useCallback(async () => {
    const seq = optionsSeqRef.current + 1;
    optionsSeqRef.current = seq;
    setOptionsLoading(true);
    setOptionsError("");
    let skillsError = "";
    let toolsError = "";

    const skillsPromise = api.listSkills().then(
      (response) =>
        (response.skills ?? []).filter((skill) => skill.enabled) as Skill[],
      (reason: unknown) => {
        skillsError = errorMessage(reason, "读取技能列表失败");
        return [] as Skill[];
      },
    );

    const toolsPromise: Promise<ExtensionOption[]> = api
      .getToolsWithExternal()
      .then(async (response) => {
        const extensions: ExtensionOption[] = [];
        const seen = new Set<string>();
        const plugins = response.groups?.plugins ?? response.external_tools ?? [];
        for (const plugin of plugins) {
          if (!plugin.enabled) continue;
          const name = (plugin.name || plugin.id || "").trim();
          if (!name || seen.has(name)) continue;
          seen.add(name);
          extensions.push({
            id: name,
            kind: "plugin",
            label: plugin.name || name,
            detail: plugin.repo_url || plugin.id,
          });
        }
        let servers: McpServer[] = [];
        if (Array.isArray(response.groups?.mcp)) {
          servers = response.groups.mcp;
        } else {
          // Compatibility: older /api/tools without groups.mcp.
          servers = await api
            .listMcpServers()
            .then((value) => value.servers ?? [])
            .catch(() => [] as McpServer[]);
        }
        const toolIds = new Set(extensions.map((item) => item.id));
        for (const server of servers) {
          if (!server.enabled) continue;
          for (const tool of server.tools ?? []) {
            if (!tool.name) continue;
            const id = mcpToolFullName(server.id, tool.name);
            if (toolIds.has(id)) continue;
            toolIds.add(id);
            extensions.push({
              id,
              kind: "mcp",
              label: `${server.name} · ${tool.name}`,
              detail: tool.description || id,
            });
          }
        }
        return extensions;
      })
      .catch((reason: unknown) => {
        toolsError = errorMessage(reason, "读取工具列表失败");
        return [] as ExtensionOption[];
      });

    const [nextSkills, nextExtensions] = await Promise.all([
      skillsPromise,
      toolsPromise,
    ]);
    if (optionsSeqRef.current !== seq) return;
    setSkills(nextSkills);
    setExtensions(nextExtensions);
    setOptionsError([skillsError, toolsError].filter(Boolean).join("；"));
    setOptionsLoading(false);
  }, []);

  useEffect(() => {
    if (!open) return;
    setTitle(EMPTY_FORM.title);
    setInstructions(EMPTY_FORM.instructions);
    setReasoning(EMPTY_FORM.reasoning);
    setTeamEnabled(EMPTY_FORM.teamEnabled);
    setPermission(EMPTY_FORM.permission);
    setSubmitting(false);
    setError("");
    setSelectedSkills([]);
    setSelectedTools([]);
    setSkills([]);
    setExtensions([]);
    setOptionsLoading(false);
    setOptionsError("");
    void loadOptions();
  }, [open, project?.id, loadOptions]);

  if (!open || !project) return null;

  const hasTarget = Boolean(project.target_url && project.target_url.trim());
  // Projects with a target always run live; target-less projects follow the
  // configured default_mode (0.6.1).
  const mode: "live" | "mock" = hasTarget
    ? "live"
    : settings?.default_mode === "live"
      ? "live"
      : "mock";
  const isQa = permission === "qa";
  const meta = PERMISSION_MODE_META[permission];
  const modeLabel = mode === "live" ? "实时检测" : "模拟演示";

  const handlePermissionChange = (next: PermissionMode) => {
    setPermission(next);
    if (next === "qa") {
      setTeamEnabled(false);
      // Q&A sessions never call tools; drop any pending tool selection.
      setSelectedTools([]);
    }
    setError("");
  };

  const toggleSkill = (skillId: string, checked: boolean) => {
    setSelectedSkills((previous) =>
      checked
        ? previous.includes(skillId)
          ? previous
          : [...previous, skillId]
        : previous.filter((id) => id !== skillId),
    );
    setError("");
  };

  const toggleTool = (toolId: string, checked: boolean) => {
    setSelectedTools((previous) =>
      checked
        ? previous.includes(toolId)
          ? previous
          : [...previous, toolId]
        : previous.filter((id) => id !== toolId),
    );
    setError("");
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submitting) return;
    const trimmed = instructions.trim();
    if (!isQa && !trimmed) {
      setError("请填写首条检测指令");
      return;
    }
    setSubmitting(true);
    setError("");
    try {
      const payload: Parameters<typeof api.createSession>[0] = {
        project_id: project.id,
        task_id: "P01",
        mode,
        permission_mode: permission,
        title: title.trim() || undefined,
        reasoning_effort: reasoning,
      };
      if (selectedSkills.length > 0) {
        payload.skill_ids = selectedSkills;
      }
      if (isQa) {
        // Read-only Q&A never starts a run or a team; only optional context is sent.
        if (trimmed) payload.instructions = trimmed;
      } else {
        payload.instructions = trimmed;
        payload.team_enabled = teamEnabled;
        // 0.6.2: only send allowed_tools when extra plugin/MCP tools are
        // selected; otherwise the backend default built-ins apply unchanged.
        if (selectedTools.length > 0) {
          const allowed: string[] = [...DEFAULT_ALLOWED_TOOLS];
          for (const tool of selectedTools) {
            if (!allowed.includes(tool)) allowed.push(tool);
          }
          payload.allowed_tools = allowed;
        }
      }
      const created = await api.createSession(payload);
      onCreated(created);
    } catch (reason) {
      setError(errorMessage(reason, "新建会话失败"));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Modal
      open={open}
      title="新建会话"
      subtitle={
        project.name
          ? `${project.name} · ${modeLabel} · ${meta.label}`
          : `${modeLabel}会话 · ${meta.label}`
      }
      size="md"
      onClose={() => {
        if (!submitting) onClose();
      }}
      footer={
        <>
          <button
            type="button"
            className="btn btn--ghost"
            onClick={onClose}
            disabled={submitting}
          >
            取消
          </button>
          <button
            type="submit"
            form={formId}
            className="btn btn--primary"
            disabled={submitting}
            aria-busy={submitting}
          >
            <Icon name={submitting ? "refresh" : isQa ? "send" : "plus"} size={18} />
            {submitting
              ? "正在创建…"
              : isQa
                ? "创建并提问"
                : "创建并开始检测"}
          </button>
        </>
      }
    >
      <form id={formId} className="form-stack" onSubmit={handleSubmit} noValidate>
        <Field
          label="会话标题（可选）"
          htmlFor={`${formId}-title`}
          hint={
            isQa
              ? "留空则使用问题内容或“只读问答”作为标题。"
              : "留空则使用首条指令或默认任务标题。"
          }
        >
          <input
            id={`${formId}-title`}
            type="text"
            value={title}
            maxLength={120}
            onChange={(event) => setTitle(event.target.value)}
            placeholder={isQa ? "例如：项目发现梳理" : "例如：登录入口弱口令复测"}
            autoComplete="off"
            disabled={submitting}
          />
        </Field>
        <Field
          label={isQa ? "初始问题 / 上下文（可选）" : "首条检测指令"}
          htmlFor={`${formId}-instructions`}
          required={!isQa}
          hint={
            isQa
              ? "仅作为首条消息保存，不会自动触发回答；可在会话中继续提问。"
              : "每次新建都需要重新填写；不会预填或复用上一个会话的指令。"
          }
        >
          <textarea
            id={`${formId}-instructions`}
            data-autofocus
            rows={5}
            value={instructions}
            onChange={(event) => setInstructions(event.target.value)}
            placeholder={
              isQa
                ? "例如：总结这个项目目前的高风险发现"
                : "例如：先做一轮侦察，识别开放服务与登录入口，再验证常见 Web 漏洞并保留证据。"
            }
            disabled={submitting}
            required={!isQa}
          />
        </Field>

        <fieldset className="field field--fieldset">
          <legend className="field__label">
            执行权限 <span className="field__req" aria-hidden="true">*</span>
          </legend>
          <div className="permission-cards">
            {PERMISSION_OPTIONS.map((option) => {
              const optionMeta = PERMISSION_MODE_META[option.value];
              const checked = permission === option.value;
              return (
                <label
                  key={option.value}
                  className={`permission-card permission-card--${optionMeta.tone}${
                    checked ? " is-active" : ""
                  }`}
                >
                  <input
                    type="radio"
                    name={`${formId}-permission`}
                    value={option.value}
                    checked={checked}
                    onChange={() => handlePermissionChange(option.value)}
                    disabled={submitting}
                  />
                  <span className="permission-card__body">
                    <span className="permission-card__head">
                      <strong>{option.title}</strong>
                      {option.tag ? (
                        <span className="pill pill--accent">{option.tag}</span>
                      ) : null}
                      <TermEn>{option.en}</TermEn>
                    </span>
                    <small className="permission-card__desc">{option.desc}</small>
                  </span>
                </label>
              );
            })}
          </div>
          <p className="field__hint">
            {meta.hint}{" "}
            {permission === "qa"
              ? "仅问答为只读会话，创建后不可切换权限。"
              : "创建后可在会话中随时切换沙箱 / 完全权限。"}
          </p>
          {permission === "full" ? (
            <p className="permission-note permission-note--warn" role="note">
              <Icon name="alert" size={16} />
              将跳过 run_shell 等工具的逐次审批；检测范围与工具白名单保持不变，范围外请求仍会被拒绝。
            </p>
          ) : null}
          {isQa ? (
            <p className="permission-note" role="note">
              <Icon name="book" size={16} />
              仅问答不运行规划器、执行器或团队会诊，可在创建后反复提问。
            </p>
          ) : null}
        </fieldset>

        <Field label="推理等级" htmlFor={`${formId}-reasoning`}>
          <select
            id={`${formId}-reasoning`}
            value={reasoning}
            onChange={(event) =>
              setReasoning(event.target.value as ReasoningEffort)
            }
            disabled={submitting}
          >
            {REASONING_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </Field>

        <fieldset className="field field--fieldset">
          <legend className="field__label">技能（可选）</legend>
          <p className="field__hint">
            勾选已启用的技能，把它们的说明与清单注入本会话的规划 / 执行上下文；仅问答会话也可用技能辅助回答。默认不选。
          </p>
          {optionsLoading ? (
            <p className="muted">正在读取技能选项…</p>
          ) : skills.length === 0 ? (
            <p className="muted">没有已启用的技能。可在「工具与扩展 → 技能」新增或启用。</p>
          ) : (
            <div className="choice-grid">
              {skills.map((skill) => {
                const checked = selectedSkills.includes(skill.id);
                return (
                  <label
                    key={skill.id}
                    className={`choice-item${checked ? " is-checked" : ""}`}
                  >
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={(event) => toggleSkill(skill.id, event.target.checked)}
                      disabled={submitting}
                    />
                    <span className="choice-item__body">
                      <span className="choice-item__title">
                        <strong>{skill.name}</strong>
                        {skill.builtin ? <span className="pill">内置</span> : null}
                        {skill.tags?.length ? (
                          <span className="choice-item__tags">{skill.tags.join(" · ")}</span>
                        ) : null}
                      </span>
                      {skill.description ? (
                        <small className="choice-item__desc">{skill.description}</small>
                      ) : null}
                    </span>
                  </label>
                );
              })}
            </div>
          )}
        </fieldset>

        <fieldset className="field field--fieldset">
          <legend className="field__label">附加工具（插件 / MCP，可选）</legend>
          {isQa ? (
            <p className="field__hint">
              仅问答会话只读回答，不调用任何工具，因此不附加插件 / MCP 工具。
            </p>
          ) : (
            <>
              <p className="field__hint">
                默认不选（仅使用默认内置工具）。勾选后会以 run_shell、read_file、http_request
                加所选插件 / MCP 工具作为本会话的 allowed_tools；这些工具仍受权限模式与项目 RoE 约束。
              </p>
              {optionsLoading ? (
                <p className="muted">正在读取插件与 MCP 工具…</p>
              ) : extensions.length === 0 ? (
                <p className="muted">
                  没有已启用的插件或 MCP 工具可附加。可在「工具与扩展」中启用插件 / MCP 服务器。
                </p>
              ) : (
                <div className="choice-grid">
                  {extensions.map((option) => {
                    const checked = selectedTools.includes(option.id);
                    return (
                      <label
                        key={`${option.kind}:${option.id}`}
                        className={`choice-item${checked ? " is-checked" : ""}`}
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={(event) => toggleTool(option.id, event.target.checked)}
                          disabled={submitting}
                        />
                        <span className="choice-item__body">
                          <span className="choice-item__title">
                            <strong>{option.label}</strong>
                            <span className="pill">
                              {option.kind === "mcp" ? "MCP" : "插件"}
                            </span>
                          </span>
                          <small className="choice-item__desc">
                            <code>{option.id}</code>
                            {option.detail && option.detail !== option.id
                              ? ` · ${option.detail}`
                              : ""}
                          </small>
                        </span>
                      </label>
                    );
                  })}
                </div>
              )}
            </>
          )}
        </fieldset>
        {optionsError ? (
          <p className="field__hint text-warn" role="status">
            部分可选项未能读取：{optionsError}。仍可继续创建会话（按默认内置工具）。
          </p>
        ) : null}

        {isQa ? (
          <p className="muted permission-team-note">
            团队协作已关闭：仅问答会话不会启动智能体团队会诊。
          </p>
        ) : (
          <label className="checkbox-field" htmlFor={`${formId}-team`}>
            <input
              id={`${formId}-team`}
              type="checkbox"
              checked={teamEnabled}
              onChange={(event) => setTeamEnabled(event.target.checked)}
              disabled={submitting}
            />
            <span>
              <strong>
                启用智能体团队协作 <TermEn>Agent Team</TermEn>
              </strong>
              <small>
                规划器第一轮前并行运行侦察员 / 渗透测试员 / 复核员三个专家角色，综合会诊后写入知识库与规划上下文（仅实时会话调用真实团队模型；模拟会话使用内置简报）。
              </small>
            </span>
          </label>
        )}
        {error ? (
          <p className="form-error" role="alert">
            {error}
          </p>
        ) : null}
      </form>
    </Modal>
  );
}
