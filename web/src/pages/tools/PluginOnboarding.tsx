import type { FormEvent, Ref } from "react";
import type { OnboardingJob } from "../../api";
import { Feedback, Icon, formatDateTime } from "../../components/ui";
import { jobStatusLabel, onboardingStageLabel } from "../../labels";
import { OnboardingProgress } from "./OnboardingProgress";
import { CatalogIcon } from "./CatalogUI";
import { jobTone } from "./toolsShared";

export function PluginOnboarding({
  repoUrl,
  onRepoUrlChange,
  repoInputRef,
  starting,
  onSubmit,
  jobs,
  jobsError,
  selectedJobId,
  onToggleJob,
  onEnable,
  onRetry,
  retryingJobId,
  toolBusy,
}: {
  repoUrl: string;
  onRepoUrlChange: (value: string) => void;
  repoInputRef: Ref<HTMLInputElement>;
  starting: boolean;
  onSubmit: (event: FormEvent<HTMLFormElement>) => void;
  jobs: OnboardingJob[];
  jobsError: string;
  selectedJobId: string | null;
  onToggleJob: (jobId: string | null) => void;
  onEnable: (toolId: string) => void;
  onRetry: (jobId: string) => void;
  retryingJobId: string;
  toolBusy: Record<string, string>;
}) {
  return (
    <>
      <section className="tools-surface plugins-add" aria-labelledby="github-title">
        <div className="plugins-add__intro">
          <CatalogIcon name="link" tone="violet" size={22} />
          <div className="plugins-add__copy">
            <h2 id="github-title">添加插件</h2>
            <p>从公开 GitHub 仓库接入，自动构建并检查可用性。</p>
          </div>
        </div>
        <form className="github-form" onSubmit={onSubmit} noValidate>
          <label className="sr-only" htmlFor="repo-url">
            GitHub 仓库 URL
          </label>
          <input
            ref={repoInputRef}
            id="repo-url"
            type="url"
            value={repoUrl}
            onChange={(event) => onRepoUrlChange(event.target.value)}
            placeholder="https://github.com/owner/repo"
            disabled={starting}
          />
          <button
            type="submit"
            className="btn btn--primary"
            disabled={starting || !repoUrl.trim()}
            aria-busy={starting}
          >
            <Icon name={starting ? "refresh" : "plus"} size={18} />
            {starting ? "正在提交…" : "接入仓库"}
          </button>
        </form>
      </section>

      <section
        className="tools-surface jobs-panel"
        aria-labelledby="onboarding-jobs-title"
      >
        <div className="jobs-panel__head">
          <h2 id="onboarding-jobs-title">
            最近接入任务 <span className="count">{jobs.length}</span>
          </h2>
        </div>
        {jobsError ? <Feedback kind="error">{jobsError}</Feedback> : null}
        {jobs.length === 0 ? (
          <p className="jobs-panel__empty">
            {jobsError
              ? "暂时读不到接入任务。"
              : "还没有接入任务，提交仓库地址后会在这里显示进度。"}
          </p>
        ) : (
          <ul className="job-list">
            {jobs.map((job) => {
              const active = job.id === selectedJobId;
              const progress = Math.max(0, Math.min(100, job.progress ?? 0));
              const repoLabel =
                job.owner && job.repo
                  ? `${job.owner}/${job.repo}`
                  : job.repo || job.repo_url || "未知仓库";
              return (
                <li
                  key={job.id}
                  className={`job-item job-item--${job.status}${
                    active ? " is-active" : ""
                  }`}
                >
                  <button
                    type="button"
                    className="job-row"
                    onClick={() => onToggleJob(active ? null : job.id)}
                    aria-expanded={active}
                    title={active ? "收起任务详情" : "查看任务详情"}
                  >
                    <span className="job-row__repo">
                      <strong>{repoLabel}</strong>
                      <small>{job.repo_url}</small>
                    </span>
                    <span
                      className={`pill ${jobTone(job.status)}`}
                      title={`status: ${job.status}`}
                    >
                      {jobStatusLabel(job.status)}
                    </span>
                    <span
                      className="job-row__stage"
                      title={`stage: ${job.stage}`}
                    >
                      {onboardingStageLabel(job.stage)} · {progress}%
                    </span>
                    <span className="job-row__time muted">
                      {formatDateTime(job.started_at)}
                    </span>
                    <span className="job-row__chevron" aria-hidden="true">
                      <Icon name="chevron" size={16} />
                    </span>
                  </button>
                  {active ? (
                    <OnboardingProgress
                      job={job}
                      onEnable={onEnable}
                      onRetry={onRetry}
                      busy={Boolean(job.manifest && toolBusy[job.manifest.id])}
                      retrying={retryingJobId === job.id}
                    />
                  ) : null}
                </li>
              );
            })}
          </ul>
        )}
      </section>
    </>
  );
}
