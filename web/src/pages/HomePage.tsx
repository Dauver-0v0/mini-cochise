import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
} from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  api,
  type Project,
  type ProjectDetail,
  type SessionRecord,
} from "../api";
import { EMPTY_WORKSPACE, useApp } from "../state";
import { Modal } from "../components/Modal";
import {
  EmptyBlock,
  ErrorBlock,
  Feedback,
  Field,
  Icon,
  LoadingBlock,
  StatusPill,
  errorMessage,
  formatDateTime,
  formatTokens,
  formatUsd,
  shortId,
  splitLines,
} from "../components/ui";

function ProjectCard({
  project,
  onView,
  onDelete,
}: {
  project: Project;
  onView: (project: Project) => void;
  onDelete: (project: Project) => void;
}) {
  return (
    <li className="project-card">
      <div className="project-card__head">
        <h3>{project.name}</h3>
        <div className="project-card__stats">
          <span>
            <Icon name="activity" size={16} /> {project.session_count} 会话
          </span>
          <span>
            <Icon name="book" size={16} /> {project.memory_count} 记忆
          </span>
          {project.usage ? (
            <span title="项目全部会话累计用量">
              <Icon name="sparkles" size={16} /> {formatTokens(project.usage.total_tokens)} Token ·{" "}
              {formatUsd(project.usage.total_cost)}
            </span>
          ) : null}
        </div>
      </div>
      {project.description ? (
        <p className="project-card__desc">{project.description}</p>
      ) : null}
      <div className="project-card__target">
        <Icon name="target" size={18} />
        <code>{project.target_url || "未设置目标（使用 P01 演示）"}</code>
      </div>
      {project.scope.length > 0 ? (
        <div className="chips">
          {project.scope.slice(0, 5).map((item) => (
            <span className="chip" key={item}>
              {item}
            </span>
          ))}
          {project.scope.length > 5 ? (
            <span className="chip chip--more">+{project.scope.length - 5}</span>
          ) : null}
        </div>
      ) : null}
      <div className="project-card__meta">
        <span>更新于 {formatDateTime(project.updated_at)}</span>
      </div>
      <div className="project-card__actions">
        <Link className="btn btn--primary" to={`/projects/${project.id}`}>
          <Icon name="layers" size={18} />
          进入项目
        </Link>
        {project.last_session_id ? (
          <Link
            className="btn"
            to={`/projects/${project.id}/sessions/${project.last_session_id}`}
          >
            <Icon name="activity" size={18} />
            继续会话
          </Link>
        ) : null}
        <button
          type="button"
          className="btn btn--ghost"
          onClick={() => onView(project)}
        >
          详情
        </button>
        <button
          type="button"
          className="btn btn--ghost btn--danger"
          onClick={() => onDelete(project)}
        >
          <Icon name="trash" size={18} />
          删除
        </button>
      </div>
    </li>
  );
}

export function HomePage() {
  const navigate = useNavigate();
  const { workspace, setWorkspace, rememberContext, lastProjectId, settings } =
    useApp();
  const [projects, setProjects] = useState<Project[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [notice, setNotice] = useState("");

  /* create form */
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [targetUrl, setTargetUrl] = useState("");
  const [scopeText, setScopeText] = useState("");
  const [instructions, setInstructions] = useState("");
  const [requireConfirm, setRequireConfirm] = useState(false);
  const [approvalTouched, setApprovalTouched] = useState(false);
  const [formError, setFormError] = useState("");
  const [creating, setCreating] = useState(false);

  /* detail modal */
  const [detailProject, setDetailProject] = useState<Project | null>(null);
  const [detail, setDetail] = useState<{
    project: ProjectDetail;
    sessions: SessionRecord[];
  } | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState("");

  /* delete modal */
  const [deleteTarget, setDeleteTarget] = useState<Project | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState("");

  const listSeqRef = useRef(0);
  const detailSeqRef = useRef(0);

  const loadProjects = useCallback(async () => {
    const seq = listSeqRef.current + 1;
    listSeqRef.current = seq;
    setLoading(true);
    setError("");
    try {
      const response = await api.listProjects();
      if (listSeqRef.current !== seq) return;
      setProjects(response.projects ?? []);
    } catch (reason) {
      if (listSeqRef.current !== seq) return;
      setError(errorMessage(reason, "加载项目列表失败"));
    } finally {
      if (listSeqRef.current === seq) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadProjects();
  }, [loadProjects]);

  /* E-01: follow settings.approval_default until the user edits the checkbox. */
  useEffect(() => {
    if (approvalTouched || !settings) return;
    setRequireConfirm(Boolean(settings.approval_default));
  }, [settings, approvalTouched]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return projects;
    return projects.filter((project) =>
      [project.name, project.description, project.target_url, project.scope.join(" ")]
        .join(" ")
        .toLowerCase()
        .includes(q),
    );
  }, [projects, query]);

  const handleCreate = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (creating) return;
    const trimmedName = name.trim();
    if (!trimmedName) {
      setFormError("请填写项目名称");
      return;
    }
    const target = targetUrl.trim();
    if (target && !/^https?:\/\//i.test(target)) {
      setFormError("目标 URL 需以 http:// 或 https:// 开头");
      return;
    }
    setCreating(true);
    setFormError("");
    try {
      const created = await api.createProject({
        name: trimmedName,
        description: description.trim(),
        target_url: target,
        scope: splitLines(scopeText),
        instructions: instructions.trim(),
        roe: {
          require_confirmation: requireConfirm,
          confirm_tools: ["run_shell"],
          notes: "",
        },
      });
      navigate(`/projects/${created.id}`);
    } catch (reason) {
      setFormError(errorMessage(reason, "创建项目失败"));
    } finally {
      setCreating(false);
    }
  };

  const openDetail = async (project: Project) => {
    const seq = detailSeqRef.current + 1;
    detailSeqRef.current = seq;
    setDetailProject(project);
    setDetail(null);
    setDetailError("");
    setDetailLoading(true);
    try {
      const [full, sessionsResponse] = await Promise.all([
        api.getProject(project.id),
        api
          .listProjectSessions(project.id)
          .catch(() => ({ sessions: [] as SessionRecord[] })),
      ]);
      /* Ignore a late response if another project detail was opened since. */
      if (detailSeqRef.current !== seq) return;
      setDetail({ project: full, sessions: sessionsResponse.sessions });
    } catch (reason) {
      if (detailSeqRef.current !== seq) return;
      setDetailError(errorMessage(reason, "读取项目详情失败"));
    } finally {
      if (detailSeqRef.current === seq) setDetailLoading(false);
    }
  };

  const confirmDelete = async () => {
    if (!deleteTarget || deleting) return;
    setDeleting(true);
    setDeleteError("");
    try {
      const removed = deleteTarget;
      await api.deleteProject(removed.id);
      setProjects((prev) => prev.filter((item) => item.id !== removed.id));
      if (workspace.projectId === removed.id || lastProjectId === removed.id) {
        rememberContext(null, null);
        setWorkspace(EMPTY_WORKSPACE);
      }
      setDeleteTarget(null);
      setNotice(`已删除项目「${removed.name}」，其会话与日志已保留。`);
    } catch (reason) {
      setDeleteError(errorMessage(reason, "删除项目失败"));
    } finally {
      setDeleting(false);
    }
  };

  return (
    <div className="page home-page">
      <header className="page-head">
        <div>
          <h1>项目</h1>
          <p className="page-sub">选择已有项目继续检测，或新建一个项目。</p>
        </div>
      </header>

      {notice ? <Feedback kind="ok">{notice}</Feedback> : null}

      <div className="home-grid">
        <section className="home-projects" aria-labelledby="projects-title">
          <div className="section-head">
            <h2 id="projects-title">
              全部项目 <span className="count">{projects.length}</span>
            </h2>
            <div className="search-box">
              <Icon name="search" size={18} />
              <input
                type="search"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="搜索项目名称、目标或范围"
                aria-label="搜索项目"
              />
            </div>
          </div>

          {loading ? (
            <LoadingBlock label="正在加载项目…" />
          ) : error ? (
            <ErrorBlock message={error} onRetry={() => void loadProjects()} />
          ) : filtered.length === 0 ? (
            <EmptyBlock
              icon="folder"
              title={projects.length === 0 ? "还没有项目" : "没有匹配的项目"}
              detail={
                projects.length === 0
                  ? "填写项目信息，创建后即可进入工作区开始检测。"
                  : "换个关键词，或清空搜索查看全部项目。"
              }
            >
              {projects.length > 0 ? (
                <button
                  type="button"
                  className="btn"
                  onClick={() => setQuery("")}
                >
                  清空搜索
                </button>
              ) : null}
            </EmptyBlock>
          ) : (
            <ul className="project-list">
              {filtered.map((project) => (
                <ProjectCard
                  key={project.id}
                  project={project}
                  onView={(item) => void openDetail(item)}
                  onDelete={(item) => {
                    setDeleteError("");
                    setDeleteTarget(item);
                  }}
                />
              ))}
            </ul>
          )}
        </section>

        <aside className="home-create" aria-labelledby="create-title">
          <form className="card create-card" onSubmit={handleCreate} noValidate>
            <h2 id="create-title">新建项目</h2>
            <p className="card__sub">创建后将直接进入项目工作区。</p>
            <Field label="项目名称" htmlFor="project-name" required>
              <input
                id="project-name"
                type="text"
                value={name}
                onChange={(event) => setName(event.target.value)}
                placeholder="例如：内部靶场 A / 客户官网复测"
                autoComplete="off"
                required
              />
            </Field>
            <Field
              label="目标 URL"
              htmlFor="project-target"
              hint="留空时遵循默认会话模式；填写后使用实时检测。"
            >
              <input
                id="project-target"
                type="url"
                value={targetUrl}
                onChange={(event) => setTargetUrl(event.target.value)}
                placeholder="http://192.168.1.10:8080/"
              />
            </Field>
            <Field label="检测范围" htmlFor="project-scope" hint="每行一个，例如 https://example.com 或 example.com:8080">
              <textarea
                id="project-scope"
                rows={3}
                value={scopeText}
                onChange={(event) => setScopeText(event.target.value)}
                placeholder={"http://192.168.1.10:8080/\n192.168.1.10"}
              />
            </Field>
            <Field label="检测指令" htmlFor="project-instructions" hint="告诉 Agent 要检测什么、关注什么、产出什么。">
              <textarea
                id="project-instructions"
                rows={3}
                value={instructions}
                onChange={(event) => setInstructions(event.target.value)}
                placeholder="例如：识别开放服务与登录入口，验证弱口令与常见 Web 漏洞，输出带证据的报告。"
              />
            </Field>
            <Field label="项目描述（可选）" htmlFor="project-desc">
              <input
                id="project-desc"
                type="text"
                value={description}
                onChange={(event) => setDescription(event.target.value)}
                placeholder="一句话备注这个项目的用途"
              />
            </Field>
            <label className="checkbox-field" htmlFor="project-approval">
              <input
                id="project-approval"
                type="checkbox"
                checked={requireConfirm}
                onChange={(event) => {
                  setApprovalTouched(true);
                  setRequireConfirm(event.target.checked);
                }}
              />
              <span>
                <strong>开启工具审批</strong>
                <small>执行 run_shell 等需确认的工具前，会在对话中请求允许。</small>
              </span>
            </label>
            {formError ? (
              <p className="form-error" role="alert">
                {formError}
              </p>
            ) : null}
            <button
              type="submit"
              className="btn btn--primary btn--block btn--lg"
              disabled={creating}
              aria-busy={creating}
            >
              <Icon name={creating ? "refresh" : "plus"} size={20} />
              {creating ? "正在创建…" : "创建并进入项目"}
            </button>
          </form>
        </aside>
      </div>

      <Modal
        open={Boolean(detailProject)}
        title={detailProject?.name ?? "项目详情"}
        subtitle="项目配置与会话一览"
        size="lg"
        onClose={() => setDetailProject(null)}
      >
        {detailLoading ? (
          <LoadingBlock label="正在读取项目详情…" />
        ) : detailError ? (
          <ErrorBlock
            message={detailError}
            onRetry={() => {
              if (detailProject) void openDetail(detailProject);
            }}
          />
        ) : detail ? (
          <div className="project-detail">
            <div className="info-grid">
              <div>
                <span>目标 URL</span>
                <code>{detail.project.target_url || "未设置（P01 演示）"}</code>
              </div>
              <div>
                <span>创建时间</span>
                <strong>{formatDateTime(detail.project.created_at)}</strong>
              </div>
              <div>
                <span>更新时间</span>
                <strong>{formatDateTime(detail.project.updated_at)}</strong>
              </div>
              <div>
                <span>会话 / 记忆</span>
                <strong>
                  {detail.project.session_count} 个会话 · {detail.project.memory_count} 条记忆
                </strong>
              </div>
              {detail.project.usage ? (
                <div>
                  <span>累计用量</span>
                  <strong>
                    {formatTokens(detail.project.usage.total_tokens)} Token ·{" "}
                    {formatUsd(detail.project.usage.total_cost)} ·{" "}
                    {detail.project.usage.session_count} 会话
                  </strong>
                </div>
              ) : null}
              <div>
                <span>项目预算上限</span>
                <strong>
                  Token{" "}
                  {detail.project.budget_tokens && detail.project.budget_tokens > 0
                    ? formatTokens(detail.project.budget_tokens)
                    : "不限"}{" "}
                  · 费用{" "}
                  {detail.project.budget_cost && detail.project.budget_cost > 0
                    ? formatUsd(detail.project.budget_cost)
                    : "不限"}
                </strong>
              </div>
            </div>
            {detail.project.description ? (
              <p className="project-detail__text">{detail.project.description}</p>
            ) : null}
            <div className="detail-block">
              <h3>检测范围</h3>
              {detail.project.scope.length ? (
                <div className="chips">
                  {detail.project.scope.map((item) => (
                    <span className="chip" key={item}>
                      {item}
                    </span>
                  ))}
                </div>
              ) : (
                <p className="muted">未设置范围。</p>
              )}
            </div>
            <div className="detail-block">
              <h3>检测指令</h3>
              <p className="pre-text">
                {detail.project.instructions || "未填写检测指令。"}
              </p>
            </div>
            <div className="detail-block">
              <h3>工具审批（RoE）</h3>
              <p>
                {detail.project.roe?.require_confirmation ? "已开启" : "未开启"}
                {detail.project.roe?.confirm_tools?.length
                  ? ` · 确认工具：${detail.project.roe.confirm_tools.join("、")}`
                  : ""}
              </p>
              {detail.project.roe?.notes ? (
                <p className="pre-text">{detail.project.roe.notes}</p>
              ) : null}
            </div>
            <div className="detail-block">
              <h3>项目会话</h3>
              {detail.sessions.length === 0 ? (
                <p className="muted">该项目还没有会话。</p>
              ) : (
                <ul className="simple-list">
                  {detail.sessions.map((session) => (
                    <li key={session.id}>
                      <Link
                        className="simple-list__link"
                        to={`/projects/${detail.project.id}/sessions/${session.id}`}
                        onClick={() => setDetailProject(null)}
                      >
                        <span>
                          <strong>{session.task_title || session.task_id}</strong>
                          <small>
                            {shortId(session.id)} · {formatDateTime(session.created_at)}
                          </small>
                        </span>
                        <StatusPill status={session.status} />
                      </Link>
                    </li>
                  ))}
                </ul>
              )}
            </div>
            <div className="modal-inline-actions">
              <Link
                className="btn btn--primary"
                to={`/projects/${detail.project.id}`}
                onClick={() => setDetailProject(null)}
              >
                进入项目
              </Link>
              {detail.project.last_session_id ? (
                <Link
                  className="btn"
                  to={`/projects/${detail.project.id}/sessions/${detail.project.last_session_id}`}
                  onClick={() => setDetailProject(null)}
                >
                  继续最近会话
                </Link>
              ) : null}
            </div>
          </div>
        ) : null}
      </Modal>

      <Modal
        open={Boolean(deleteTarget)}
        title="删除项目"
        size="sm"
        onClose={() => setDeleteTarget(null)}
        footer={
          <>
            <button
              type="button"
              className="btn btn--ghost"
              onClick={() => setDeleteTarget(null)}
              disabled={deleting}
            >
              取消
            </button>
            <button
              type="button"
              className="btn btn--danger-solid"
              onClick={() => void confirmDelete()}
              disabled={deleting}
            >
              {deleting ? "正在删除…" : "确认删除"}
            </button>
          </>
        }
      >
        <p>
          确认删除项目 <strong>「{deleteTarget?.name}」</strong> 吗？
        </p>
        <p className="muted">
          删除后项目入口、跨会话记忆管理与 RoE 配置将移除；项目内的历史会话与日志仍会保留。
        </p>
        {deleteError ? (
          <p className="form-error" role="alert">
            {deleteError}
          </p>
        ) : null}
      </Modal>
    </div>
  );
}
