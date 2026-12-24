import type { OnboardingJob } from "../../api";
import { Icon, formatDuration, shortId } from "../../components/ui";
import { onboardingStageLabel } from "../../labels";

const STAGES = ["fetching", "cloning", "detecting", "building", "healthcheck", "ready"];

export function OnboardingProgress({
  job,
  onEnable,
  onRetry,
  busy,
  retrying,
}: {
  job: OnboardingJob;
  onEnable: (toolId: string) => void;
  onRetry: (jobId: string) => void;
  busy: boolean;
  retrying: boolean;
}) {
  const finished = job.status === "completed" || job.stage === "ready";
  const stageIndex = STAGES.indexOf(job.stage);
  const current =
    finished || job.stage === "failed"
      ? STAGES.length
      : stageIndex >= 0
        ? stageIndex
        : 0;
  const progress = Math.max(0, Math.min(100, job.progress ?? 0));
  return (
    <div className="onboarding" aria-label="接入进度">
      <div className="onboarding__head">
        <span className="onboarding__task">任务 {shortId(job.id, 8)}</span>
        <span className="onboarding__elapsed">
          已用时 {formatDuration(job.elapsed_s)}
        </span>
      </div>
      <div className="onboarding__steps" aria-label="接入阶段">
        {STAGES.map((stage, index) => {
          const state =
            index < current
              ? "is-done"
              : index === current
                ? job.status === "failed"
                  ? "is-failed"
                  : "is-active"
                : "";
          return (
            <span
              key={stage}
              className={`onboarding-step ${state}`}
              title={stage}
            >
              {index < current ? "✓ " : ""}
              {onboardingStageLabel(stage)}
            </span>
          );
        })}
      </div>
      <div
        className="progress"
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={progress}
        aria-label="接入进度"
      >
        <span style={{ width: `${progress}%` }} />
      </div>
      {job.error ? (
        <p className="form-error" role="alert">
          {job.error}
        </p>
      ) : null}
      <div className="onboarding__actions">
        {job.manifest?.ready_to_enable && !job.manifest.enabled ? (
          <button
            type="button"
            className="btn btn--primary"
            onClick={() => onEnable(job.manifest!.id)}
            disabled={busy}
            aria-busy={busy}
          >
            <Icon name="check" size={18} />
            {busy ? "正在启用…" : "启用该插件"}
          </button>
        ) : null}
        {job.status === "failed" ? (
          <button
            type="button"
            className="btn"
            onClick={() => onRetry(job.id)}
            disabled={retrying}
            aria-busy={retrying}
          >
            <Icon name="retry" size={18} />
            {retrying ? "正在重试…" : "重试接入"}
          </button>
        ) : null}
      </div>
      {job.logs?.length ? (
        <div className="onboarding__logs" aria-label="接入日志">
          {job.logs.slice(-8).map((line, index) => (
            <code key={`${index}-${line}`}>{line}</code>
          ))}
        </div>
      ) : null}
    </div>
  );
}
