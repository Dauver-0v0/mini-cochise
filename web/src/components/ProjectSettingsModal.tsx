import {
  useEffect,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";
import {
  api,
  type MemoryItem,
  type Project,
  type ProjectDetail,
} from "../api";
import { Modal } from "./Modal";
import {
  Feedback,
  Icon,
  errorMessage,
  formatClock,
  formatDateTime,
  formatTokens,
  formatUsd,
  splitLines,
  splitTags,
} from "./ui";

type TabId = "basic" | "roe" | "memory";

const TABS: Array<{ id: TabId; label: string }> = [
  { id: "basic", label: "基本信息" },
  { id: "roe", label: "RoE 与工具审批" },
  { id: "memory", label: "跨会话记忆" },
];

interface ProjectForm {
  name: string;
  description: string;
  target_url: string;
  scopeText: string;
  instructions: string;
  requireConfirmation: boolean;
  confirmToolsText: string;
  roeNotes: string;
  /* 0.6.2 project budget (0 = unlimited) */
  budgetTokens: string;
  budgetCost: string;
}

function formFromProject(project: Project): ProjectForm {
  return {
    name: project.name ?? "",
    description: project.description ?? "",
    target_url: project.target_url ?? "",
    scopeText: (project.scope ?? []).join("\n"),
    instructions: project.instructions ?? "",
    requireConfirmation: Boolean(project.roe?.require_confirmation),
    confirmToolsText: (project.roe?.confirm_tools ?? ["run_shell"]).join("\n"),
    roeNotes: project.roe?.notes ?? "",
    budgetTokens: String(project.budget_tokens ?? 0),
    budgetCost: String(project.budget_cost ?? 0),
  };
}

export function ProjectSettingsModal({
  open,
  project,
  onClose,
  onProjectUpdated,
  onRefresh,
}: {
  open: boolean;
  project: ProjectDetail;
  onClose: () => void;
  onProjectUpdated: (project: Project) => void | Promise<void>;
  onRefresh: () => void;
}) {
  const [tab, setTab] = useState<TabId>("basic");
  const [form, setForm] = useState<ProjectForm>(() => formFromProject(project));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState("");

  const [memory, setMemory] = useState<MemoryItem[]>(project.memory ?? []);
  const [memText, setMemText] = useState("");
  const [memTags, setMemTags] = useState("");
  const [memBusy, setMemBusy] = useState(false);
  const [memError, setMemError] = useState("");
  const [deletingId, setDeletingId] = useState("");

  useEffect(() => {
    if (!open) return;
    setTab("basic");
    setForm(formFromProject(project));
    setMemory(project.memory ?? []);
    setError("");
    setSaved("");
    setMemError("");
    setMemText("");
    setMemTags("");
    // Reset only when the dialog opens or the project identity changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, project.id]);

  useEffect(() => {
    if (!open) return;
    setMemory((previous) => {
      const next = project.memory ?? [];
      return JSON.stringify(previous) === JSON.stringify(next) ? previous : next;
    });
  }, [open, project.memory]);

  const update = <K extends keyof ProjectForm>(key: K, value: ProjectForm[K]) => {
    setForm((previous) => ({ ...previous, [key]: value }));
    setSaved("");
  };

  /* ←/→/Home/End tab switching, matching the other tablists in the app. */
  const handleTabKeyDown = (
    event: ReactKeyboardEvent<HTMLButtonElement>,
    index: number,
  ) => {
    let nextIndex: number | null = null;
    if (event.key === "ArrowRight") nextIndex = (index + 1) % TABS.length;
    else if (event.key === "ArrowLeft") {
      nextIndex = (index - 1 + TABS.length) % TABS.length;
    } else if (event.key === "Home") nextIndex = 0;
    else if (event.key === "End") nextIndex = TABS.length - 1;
    if (nextIndex === null) return;
    event.preventDefault();
    const next = TABS[nextIndex];
    setTab(next.id);
    document.getElementById(`project-tab-${next.id}`)?.focus();
  };

  const handleSave = async () => {
    if (saving) return;
    const name = form.name.trim();
    if (!name) {
      setError("请填写项目名称");
      return;
    }
    const target = form.target_url.trim();
    if (target && !/^https?:\/\//i.test(target)) {
      setError("目标 URL 需以 http:// 或 https:// 开头");
      return;
    }
    const budgetTokens = Number(form.budgetTokens.trim() || "0");
    if (
      !Number.isFinite(budgetTokens) ||
      !Number.isInteger(budgetTokens) ||
      budgetTokens < 0
    ) {
      setError("项目 Token 上限需为不小于 0 的整数（0 = 不限）");
      return;
    }
    const budgetCost = Number(form.budgetCost.trim() || "0");
    if (!Number.isFinite(budgetCost) || budgetCost < 0) {
      setError("项目费用上限需为不小于 0 的数字（USD，0 = 不限）");
      return;
    }
    setSaving(true);
    setError("");
    setSaved("");
    try {
      const updated = await api.updateProject(project.id, {
        name,
        description: form.description.trim(),
        target_url: target,
        scope: splitLines(form.scopeText),
        instructions: form.instructions.trim(),
        roe: {
          require_confirmation: form.requireConfirmation,
          confirm_tools: splitLines(form.confirmToolsText),
          notes: form.roeNotes.trim(),
        },
        budget_tokens: budgetTokens,
        budget_cost: budgetCost,
      });
      await onProjectUpdated(updated);
      onRefresh();
      setSaved(`已保存 ${formatClock(new Date())}`);
    } catch (reason) {
      setError(errorMessage(reason, "保存项目设置失败"));
    } finally {
      setSaving(false);
    }
  };

  const addMemory = async () => {
    const text = memText.trim();
    if (!text || memBusy) return;
    setMemBusy(true);
    setMemError("");
    try {
      const item = await api.addProjectMemory(project.id, {
        text,
        tags: splitTags(memTags),
      });
      setMemory((previous) => [...previous, item]);
      setMemText("");
      setMemTags("");
      onRefresh();
    } catch (reason) {
      setMemError(errorMessage(reason, "添加记忆失败"));
    } finally {
      setMemBusy(false);
    }
  };

  const removeMemory = async (memoryId: string) => {
    if (deletingId) return;
    setDeletingId(memoryId);
    setMemError("");
    try {
      await api.deleteProjectMemory(project.id, memoryId);
      setMemory((previous) => previous.filter((item) => item.id !== memoryId));
      onRefresh();
    } catch (reason) {
      setMemError(errorMessage(reason, "删除记忆失败"));
    } finally {
      setDeletingId("");
    }
  };

  const footer =
    tab === "memory" ? (
      <button type="button" className="btn btn--ghost" onClick={onClose}>
        关闭
      </button>
    ) : (
      <>
        <button
          type="button"
          className="btn btn--ghost"
          onClick={onClose}
          disabled={saving}
        >
          取消
        </button>
        <button
          type="button"
          className="btn btn--primary"
          onClick={() => void handleSave()}
          disabled={saving}
          aria-busy={saving}
        >
          <Icon name={saving ? "refresh" : "check"} size={18} />
          {saving ? "正在保存…" : "保存项目设置"}
        </button>
      </>
    );

  const usage = project.usage;
  const budgetTokensValue =
    typeof project.budget_tokens === "number" ? project.budget_tokens : 0;
  const budgetCostValue =
    typeof project.budget_cost === "number" ? project.budget_cost : 0;

  return (
    <Modal
      open={open}
      title="项目设置"
      subtitle={project.name}
      size="lg"
      onClose={() => {
        if (!saving) onClose();
      }}
      footer={footer}
    >
      <div className="tabs" role="tablist" aria-label="项目设置分区">
        {TABS.map((item, index) => (
          <button
            key={item.id}
            type="button"
            role="tab"
            id={`project-tab-${item.id}`}
            aria-selected={tab === item.id}
            aria-controls={`project-panel-${item.id}`}
            tabIndex={tab === item.id ? 0 : -1}
            className={`tab${tab === item.id ? " is-active" : ""}`}
            onClick={() => setTab(item.id)}
            onKeyDown={(event) => handleTabKeyDown(event, index)}
          >
            {item.label}
          </button>
        ))}
      </div>

      {tab === "basic" ? (
        <div
          className="tab-panel"
          role="tabpanel"
          id="project-panel-basic"
          aria-labelledby="project-tab-basic"
        >
          <div className="detail-block project-usage" aria-label="项目累计用量">
            <h3>累计用量与项目预算</h3>
            {usage ? (
              <div className="info-grid info-grid--four">
                <div>
                  <span>累计 Token</span>
                  <strong>{formatTokens(usage.total_tokens)}</strong>
                </div>
                <div>
                  <span>累计费用</span>
                  <strong>{formatUsd(usage.total_cost)}</strong>
                </div>
                <div>
                  <span>会话数</span>
                  <strong>
                    {usage.session_count}
                    {typeof usage.running_sessions === "number" &&
                    usage.running_sessions > 0
                      ? ` · ${usage.running_sessions} 运行中`
                      : ""}
                  </strong>
                </div>
                <div>
                  <span>当前上限</span>
                  <strong>
                    Token {budgetTokensValue > 0 ? formatTokens(budgetTokensValue) : "不限"} ·
                    费用 {budgetCostValue > 0 ? formatUsd(budgetCostValue) : "不限"}
                  </strong>
                </div>
              </div>
            ) : (
              <p className="muted">
                当前后端未返回项目累计用量（旧版响应）；保存预算后仍会生效。
              </p>
            )}
            <p className="field__hint">
              项目累计用量按该项目全部会话的 Token 与费用汇总。达到或超过任一上限后，新的可执行会话（非「仅问答」）会被拒绝；「仅问答」会话不受预算限制。
            </p>
          </div>
          <div className="field">
            <label className="field__label" htmlFor="ps-name">
              项目名称 <span className="field__req">*</span>
            </label>
            <input
              id="ps-name"
              type="text"
              value={form.name}
              onChange={(event) => update("name", event.target.value)}
              data-autofocus
            />
          </div>
          <div className="field">
            <label className="field__label" htmlFor="ps-desc">
              项目描述
            </label>
            <input
              id="ps-desc"
              type="text"
              value={form.description}
              onChange={(event) => update("description", event.target.value)}
              placeholder="一句话备注项目用途"
            />
          </div>
          <div className="field">
            <label className="field__label" htmlFor="ps-target">
              目标 URL
            </label>
            <input
              id="ps-target"
              type="url"
              value={form.target_url}
              onChange={(event) => update("target_url", event.target.value)}
              placeholder="留空则使用 P01 模拟演示"
            />
            <p className="field__hint">
              保存后新建的会话会使用新的目标；已创建的会话保持原有目标与记录。
            </p>
          </div>
          <div className="field">
            <label className="field__label" htmlFor="ps-scope">
              检测范围 scope
            </label>
            <textarea
              id="ps-scope"
              rows={4}
              value={form.scopeText}
              onChange={(event) => update("scopeText", event.target.value)}
              placeholder={"每行一个，例如：\nhttp://192.168.1.10:8080/\n192.168.1.10"}
            />
          </div>
          <div className="field">
            <label className="field__label" htmlFor="ps-instructions">
              检测指令
            </label>
            <textarea
              id="ps-instructions"
              rows={4}
              value={form.instructions}
              onChange={(event) => update("instructions", event.target.value)}
              placeholder="告诉 Agent 要检测什么、关注什么、产出什么"
            />
          </div>
          <div className="field">
            <label className="field__label" htmlFor="ps-budget-tokens">
              项目 Token 上限
            </label>
            <input
              id="ps-budget-tokens"
              type="number"
              min={0}
              step={1}
              inputMode="numeric"
              value={form.budgetTokens}
              onChange={(event) => update("budgetTokens", event.target.value)}
              placeholder="0"
            />
            <p className="field__hint">
              0 = 不限。项目全部会话累计 Token 达到该值后，将阻止新的可执行会话启动/续跑；运行中会话的单次运行 Token 上限也会收敛到剩余额度。
            </p>
          </div>
          <div className="field">
            <label className="field__label" htmlFor="ps-budget-cost">
              项目费用上限（USD）
            </label>
            <input
              id="ps-budget-cost"
              type="number"
              min={0}
              step="0.01"
              inputMode="decimal"
              value={form.budgetCost}
              onChange={(event) => update("budgetCost", event.target.value)}
              placeholder="0"
            />
            <p className="field__hint">
              0 = 不限。项目全部会话累计费用（美元）达到该值后，将阻止新的可执行会话启动/续跑。
            </p>
          </div>
          {saved ? <Feedback kind="ok">{saved}</Feedback> : null}
          {error ? <Feedback kind="error">{error}</Feedback> : null}
        </div>
      ) : null}

      {tab === "roe" ? (
        <div
          className="tab-panel"
          role="tabpanel"
          id="project-panel-roe"
          aria-labelledby="project-tab-roe"
        >
          <label className="checkbox-field" htmlFor="ps-require">
            <input
              id="ps-require"
              type="checkbox"
              checked={form.requireConfirmation}
              onChange={(event) =>
                update("requireConfirmation", event.target.checked)
              }
            />
            <span>
              <strong>执行工具前需要人工审批（沙箱模式）</strong>
              <small>
                开启后，项目内的沙箱会话在调用下方确认列表中的工具前会发出审批卡片，等待允许 / 拒绝；完全权限会话跳过人工审批。
              </small>
            </span>
          </label>
          <div className="field">
            <label className="field__label" htmlFor="ps-confirm-tools">
              需要审批的工具（每行一个，仅沙箱模式生效）
            </label>
            <textarea
              id="ps-confirm-tools"
              rows={3}
              value={form.confirmToolsText}
              onChange={(event) => update("confirmToolsText", event.target.value)}
              placeholder={"run_shell"}
            />
            <p className="field__hint">
              常用值：run_shell（执行命令）、read_file（读取文件）、http_request（发送 HTTP
              请求）、submit_proof（提交验证结果）或外部插件名。会话停止时会自动解除阻塞。
            </p>
          </div>
          <div className="field">
            <label className="field__label" htmlFor="ps-roe-notes">
              RoE 备注（写入报告，不自动约束工具）
            </label>
            <textarea
              id="ps-roe-notes"
              rows={3}
              value={form.roeNotes}
              onChange={(event) => update("roeNotes", event.target.value)}
              placeholder="例如：本次测试背景、客户沟通备注或报告说明。此备注只写入检测报告，不会自动拦截或约束工具调用。"
            />
            <p className="field__hint">
              备注只随报告保存，不参与工具审批或范围拦截；需要强制限制请使用上方审批工具列表与项目检测范围
              scope。
            </p>
          </div>
          {saved ? <Feedback kind="ok">{saved}</Feedback> : null}
          {error ? <Feedback kind="error">{error}</Feedback> : null}
        </div>
      ) : null}

      {tab === "memory" ? (
        <div
          className="tab-panel"
          role="tabpanel"
          id="project-panel-memory"
          aria-labelledby="project-tab-memory"
        >
          <p className="muted">
            跨会话记忆会在会话结束时由 Agent 自动写入摘要（去重）；同项目的新会话会自动带入这些记忆，也可以在这里手工增删。
          </p>
          <div className="memory-add">
            <div className="field">
              <label className="field__label" htmlFor="ps-mem-text">
                新增记忆
              </label>
              <textarea
                id="ps-mem-text"
                rows={2}
                value={memText}
                onChange={(event) => setMemText(event.target.value)}
                placeholder="例如：/admin 登录入口存在速率限制，测试时每次间隔 2 秒。"
                disabled={memBusy}
              />
            </div>
            <div className="memory-add__row">
              <div className="field">
                <label className="field__label" htmlFor="ps-mem-tags">
                  标签（逗号分隔）
                </label>
                <input
                  id="ps-mem-tags"
                  type="text"
                  value={memTags}
                  onChange={(event) => setMemTags(event.target.value)}
                  placeholder="auth, rate-limit"
                  disabled={memBusy}
                />
              </div>
              <button
                type="button"
                className="btn btn--primary"
                onClick={() => void addMemory()}
                disabled={memBusy || !memText.trim()}
              >
                <Icon name="plus" size={18} />
                {memBusy ? "正在添加…" : "添加记忆"}
              </button>
            </div>
          </div>
          {memError ? <Feedback kind="error">{memError}</Feedback> : null}
          {memory.length === 0 ? (
            <p className="muted memory-empty">当前项目还没有跨会话记忆。</p>
          ) : (
            <ul className="memory-list">
              {memory.map((item) => (
                <li key={item.id} className="memory-item">
                  <div className="memory-item__body">
                    <p>{item.text}</p>
                    <div className="memory-item__meta">
                      {item.tags.map((tag) => (
                        <span className="chip" key={tag}>
                          {tag}
                        </span>
                      ))}
                      <span className="muted">
                        {formatDateTime(item.created_at)}
                        {item.source_session_id
                          ? ` · 来源会话 ${item.source_session_id.slice(0, 8)}`
                          : " · 手工添加"}
                      </span>
                    </div>
                  </div>
                  <button
                    type="button"
                    className="btn btn--ghost btn--danger btn--sm"
                    onClick={() => void removeMemory(item.id)}
                    disabled={deletingId === item.id}
                    aria-label={`删除记忆：${item.text.slice(0, 24)}`}
                  >
                    <Icon name="trash" size={16} />
                    {deletingId === item.id ? "删除中…" : "删除"}
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      ) : null}
    </Modal>
  );
}
