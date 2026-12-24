import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ChangeEvent,
  type FormEvent,
  type KeyboardEvent,
} from "react";
import {
  api,
  type ControlFileContent,
  type ControlFileEntry,
  type ControlFileList,
  type ControlHost,
} from "../api";
import { Icon, errorMessage } from "./ui";

const MAX_UPLOAD_BYTES = 2 * 1024 * 1024;
const PREVIEW_LIMIT_BYTES = 512 * 1024;
const DOWNLOAD_LIMIT_BYTES = 2 * 1024 * 1024;

function formatBytes(value: number): string {
  if (!Number.isFinite(value) || value <= 0) return "—";
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(value < 10240 ? 1 : 0)} KB`;
  return `${(value / (1024 * 1024)).toFixed(2)} MB`;
}

function formatModified(epoch: number): string {
  if (!epoch) return "—";
  const date = new Date(epoch * 1000);
  if (Number.isNaN(date.getTime())) return "—";
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function parentPath(path: string): string {
  if (!path || path === "/") return "/";
  const trimmed = path.replace(/\/+$/, "");
  const index = trimmed.lastIndexOf("/");
  return index <= 0 ? "/" : trimmed.slice(0, index);
}

function joinPath(dir: string, name: string): string {
  return dir === "/" ? `/${name}` : `${dir.replace(/\/+$/, "")}/${name}`;
}

function bytesToBase64(bytes: Uint8Array): string {
  let binary = "";
  const chunk = 0x8000;
  for (let offset = 0; offset < bytes.length; offset += chunk) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + chunk));
  }
  return btoa(binary);
}

function base64ToBytes(value: string): Uint8Array {
  const binary = atob(value);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
  return bytes;
}

export interface ControlFileManagerProps {
  sessionId: string;
  host: ControlHost;
}

interface PreviewState {
  entry: ControlFileEntry;
  data: ControlFileContent;
  text: string;
  dirty: boolean;
}

export function ControlFileManager({ sessionId, host }: ControlFileManagerProps) {
  const [path, setPath] = useState(host.root || "/");
  const [pathInput, setPathInput] = useState(host.root || "/");
  const [listing, setListing] = useState<ControlFileList | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [selected, setSelected] = useState<ControlFileEntry | null>(null);
  const [preview, setPreview] = useState<PreviewState | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [busyAction, setBusyAction] = useState("");
  const [newFolderOpen, setNewFolderOpen] = useState(false);
  const [newFolderName, setNewFolderName] = useState("");
  const fileInputRef = useRef<HTMLInputElement>(null);
  const reqRef = useRef(0);

  const load = useCallback(
    async (targetPath: string) => {
      const requestId = ++reqRef.current;
      setLoading(true);
      setError("");
      try {
        const result = await api.listControlFiles(sessionId, host.id, targetPath);
        if (reqRef.current !== requestId) return;
        setListing(result);
        setPath(result.path);
        setPathInput(result.path);
        setSelected(null);
      } catch (reason) {
        if (reqRef.current !== requestId) return;
        setError(errorMessage(reason, "读取目录失败"));
      } finally {
        if (reqRef.current === requestId) setLoading(false);
      }
    },
    [sessionId, host.id],
  );

  useEffect(() => {
    reqRef.current += 1;
    setListing(null);
    setPreview(null);
    setSelected(null);
    setError("");
    setNotice("");
    setNewFolderOpen(false);
    setNewFolderName("");
    setPath(host.root || "/");
    setPathInput(host.root || "/");
    void load(host.root || "/");
  }, [host.id, host.root, load]);

  const openFile = useCallback(
    async (entry: ControlFileEntry) => {
      if (entry.type === "dir") {
        setPreview(null);
        void load(entry.path);
        return;
      }
      setPreviewLoading(true);
      setError("");
      setNotice("");
      try {
        const data = await api.readControlFile(
          sessionId,
          host.id,
          entry.path,
          PREVIEW_LIMIT_BYTES,
        );
        setPreview({
          entry,
          data,
          text: data.encoding === "utf-8" ? data.content : "",
          dirty: false,
        });
      } catch (reason) {
        setError(errorMessage(reason, "读取文件失败"));
      } finally {
        setPreviewLoading(false);
      }
    },
    [sessionId, host.id, load],
  );

  const handleUpload = async (event: ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(event.target.files ?? []);
    event.target.value = "";
    if (files.length === 0 || busyAction) return;
    setBusyAction("upload");
    setError("");
    setNotice("");
    try {
      let uploaded = 0;
      for (const file of files) {
        if (file.size > MAX_UPLOAD_BYTES) {
          throw new Error(`「${file.name}」超过 2 MB 上限`);
        }
        const bytes = new Uint8Array(await file.arrayBuffer());
        const target = joinPath(path, file.name);
        try {
          await api.uploadControlFile(sessionId, host.id, {
            path: target,
            content_base64: bytesToBase64(bytes),
            overwrite: false,
          });
        } catch (reason) {
          const message = errorMessage(reason, "上传失败");
          if (message.includes("已存在") && window.confirm(`目标文件「${target}」已存在，是否覆盖？`)) {
            await api.uploadControlFile(sessionId, host.id, {
              path: target,
              content_base64: bytesToBase64(bytes),
              overwrite: true,
            });
          } else {
            throw new Error(message);
          }
        }
        uploaded += 1;
      }
      setNotice(`已上传 ${uploaded} 个文件到 ${path}`);
      await load(path);
    } catch (reason) {
      setError(errorMessage(reason, "上传失败"));
    } finally {
      setBusyAction("");
    }
  };

  const handleDownload = async (entry: ControlFileEntry) => {
    if (entry.type === "dir" || busyAction) return;
    setBusyAction("download");
    setError("");
    setNotice("");
    try {
      const data = await api.readControlFile(
        sessionId,
        host.id,
        entry.path,
        DOWNLOAD_LIMIT_BYTES,
      );
      if (data.truncated) {
        throw new Error(`文件 ${formatBytes(data.size)} 超过 2 MB 下载上限`);
      }
      const bytes =
        data.encoding === "base64"
          ? base64ToBytes(data.content)
          : new TextEncoder().encode(data.content);
      const blob = new Blob([bytes instanceof Uint8Array ? new Uint8Array(bytes) : bytes], {
        type: "application/octet-stream",
      });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = entry.name;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 2000);
      setNotice(`已下载 ${entry.name}（${formatBytes(bytes.length)}）`);
    } catch (reason) {
      setError(errorMessage(reason, "下载失败"));
    } finally {
      setBusyAction("");
    }
  };

  const handleSave = async () => {
    if (!preview || preview.data.encoding !== "utf-8" || preview.data.truncated || busyAction) return;
    setBusyAction("save");
    setError("");
    setNotice("");
    try {
      const bytes = new TextEncoder().encode(preview.text);
      if (bytes.length > MAX_UPLOAD_BYTES) throw new Error("内容超过 2 MB 保存上限");
      await api.uploadControlFile(sessionId, host.id, {
        path: preview.entry.path,
        content_base64: bytesToBase64(bytes),
        overwrite: true,
      });
      setNotice(`已保存 ${preview.entry.path}（${formatBytes(bytes.length)}）`);
      setPreview((current) =>
        current ? { ...current, dirty: false, data: { ...current.data, size: bytes.length } } : current,
      );
      await load(path);
      setSelected(null);
    } catch (reason) {
      setError(errorMessage(reason, "保存失败"));
    } finally {
      setBusyAction("");
    }
  };

  const handleMkdir = async (event: FormEvent) => {
    event.preventDefault();
    const name = newFolderName.trim();
    if (!name || busyAction) return;
    setBusyAction("mkdir");
    setError("");
    try {
      const target = joinPath(path, name);
      await api.mkdirControl(sessionId, host.id, target);
      setNewFolderOpen(false);
      setNewFolderName("");
      setNotice(`已创建目录 ${target}`);
      await load(path);
    } catch (reason) {
      setError(errorMessage(reason, "新建目录失败"));
    } finally {
      setBusyAction("");
    }
  };

  const handleDelete = async () => {
    if (!selected || busyAction) return;
    if (!window.confirm(`确认删除 ${selected.path}？目录仅在为空时可删除。`)) return;
    setBusyAction("delete");
    setError("");
    setNotice("");
    try {
      await api.deleteControlFile(sessionId, host.id, selected.path);
      if (preview?.entry.path === selected.path) setPreview(null);
      setNotice(`已删除 ${selected.path}`);
      await load(path);
    } catch (reason) {
      setError(errorMessage(reason, "删除失败"));
    } finally {
      setBusyAction("");
    }
  };

  const handleRename = async () => {
    if (!selected || busyAction) return;
    const next = window.prompt("新的文件名", selected.name);
    if (!next || next.trim() === selected.name) return;
    const name = next.trim();
    if (name.includes("/")) {
      setError("新名称不能包含 /");
      return;
    }
    setBusyAction("rename");
    setError("");
    setNotice("");
    try {
      const result = await api.renameControlFile(
        sessionId,
        host.id,
        selected.path,
        joinPath(path, name),
      );
      if (preview?.entry.path === selected.path) setPreview(null);
      setNotice(`已重命名为 ${result.new_path}`);
      await load(path);
    } catch (reason) {
      setError(errorMessage(reason, "重命名失败"));
    } finally {
      setBusyAction("");
    }
  };

  const entries = listing?.entries ?? [];
  const atRoot = path === (host.root || "/");
  const previewOpen = Boolean(preview);
  const canDownload = Boolean((preview?.entry ?? selected) && (preview?.entry ?? selected)?.type !== "dir");
  const headerLabel = useMemo(
    () => (host.kind === "attacker" ? "攻击机会话工作区" : `${host.address} 文件系统`),
    [host.kind, host.address],
  );

  return (
    <div className={`ctl-files${previewOpen ? " has-preview" : ""}`}>
      <div className="ctl-files__main">
        <div className="ctl-files__toolbar">
          <button
            type="button"
            className="ctl-file-btn"
            onClick={() => void load(parentPath(path))}
            disabled={atRoot || loading || Boolean(busyAction)}
            title="上级目录"
            aria-label="上级目录"
          >
            <Icon name="arrowUp" size={16} />
          </button>
          <form
            className="ctl-files__path"
            onSubmit={(event) => {
              event.preventDefault();
              void load(pathInput.trim() || host.root || "/");
            }}
          >
            <Icon name="folder" size={15} aria-hidden="true" />
            <input
              value={pathInput}
              onChange={(event) => setPathInput(event.target.value)}
              aria-label="当前目录路径"
              spellCheck={false}
              autoComplete="off"
            />
            <button type="submit" className="btn btn--ghost btn--sm" disabled={loading}>
              前往
            </button>
          </form>
          <button
            type="button"
            className="ctl-file-btn ctl-file-btn--text"
            onClick={() => void load(path)}
            disabled={loading || Boolean(busyAction)}
            title="刷新目录"
          >
            <Icon name="refresh" size={15} />
            刷新
          </button>
        </div>

        <div className="ctl-files__actions">
          <button
            type="button"
            className="ctl-file-btn ctl-file-btn--text"
            onClick={() => setNewFolderOpen((open) => !open)}
            disabled={Boolean(busyAction)}
          >
            <Icon name="plus" size={15} />
            新建目录
          </button>
          <button
            type="button"
            className="ctl-file-btn ctl-file-btn--text ctl-file-btn--primary"
            onClick={() => fileInputRef.current?.click()}
            disabled={Boolean(busyAction) || loading}
          >
            <Icon name="upload" size={15} />
            {busyAction === "upload" ? "上传中…" : "上传"}
          </button>
          <input
            ref={fileInputRef}
            type="file"
            multiple
            className="sr-only"
            onChange={(event) => void handleUpload(event)}
            aria-label="选择要上传的文件"
          />
          <button
            type="button"
            className="ctl-file-btn ctl-file-btn--text"
            onClick={() => selected && void handleDownload(selected)}
            disabled={!canDownload || Boolean(busyAction)}
          >
            <Icon name="download" size={15} />
            {busyAction === "download" ? "下载中…" : "下载"}
          </button>
          <button
            type="button"
            className="ctl-file-btn ctl-file-btn--text"
            onClick={() => selected && void openFile(selected)}
            disabled={!selected || selected.type === "dir" || previewLoading || Boolean(busyAction)}
          >
            <Icon name="edit" size={15} />
            查看 / 编辑
          </button>
          <button
            type="button"
            className="ctl-file-btn ctl-file-btn--text"
            onClick={() => void handleRename()}
            disabled={!selected || Boolean(busyAction)}
          >
            重命名
          </button>
          <button
            type="button"
            className="ctl-file-btn ctl-file-btn--text ctl-file-btn--danger"
            onClick={() => void handleDelete()}
            disabled={!selected || Boolean(busyAction)}
          >
            <Icon name="trash" size={15} />
            {busyAction === "delete" ? "删除中…" : "删除"}
          </button>
          <span className="ctl-files__count">
            {listing ? `${entries.length} 项 · ${headerLabel}` : headerLabel}
          </span>
        </div>

        {newFolderOpen ? (
          <form className="ctl-files__newdir" onSubmit={(event) => void handleMkdir(event)}>
            <label htmlFor={`new-dir-${host.id}`}>新目录名称</label>
            <input
              id={`new-dir-${host.id}`}
              value={newFolderName}
              onChange={(event) => setNewFolderName(event.target.value)}
              placeholder="例如 uploads"
              autoFocus
              disabled={Boolean(busyAction)}
            />
            <button
              type="submit"
              className="btn btn--primary btn--sm"
              disabled={!newFolderName.trim() || Boolean(busyAction)}
            >
              创建
            </button>
            <button
              type="button"
              className="btn btn--ghost btn--sm"
              onClick={() => {
                setNewFolderOpen(false);
                setNewFolderName("");
              }}
            >
              取消
            </button>
          </form>
        ) : null}

        {error ? (
          <div className="ctl-files__alert ctl-files__alert--error" role="alert">
            {error}
          </div>
        ) : null}
        {notice ? (
          <div className="ctl-files__alert ctl-files__alert--ok" role="status">
            {notice}
          </div>
        ) : null}

        <div className="ctl-files__tablewrap">
          <table className="ctl-files-table">
            <thead>
              <tr>
                <th>名称</th>
                <th>大小</th>
                <th>修改时间</th>
                <th>权限</th>
              </tr>
            </thead>
            <tbody>
              {loading && !listing ? (
                <tr>
                  <td colSpan={4} className="ctl-files__empty">
                    <span className="spinner" aria-hidden="true" />
                    正在读取目录…
                  </td>
                </tr>
              ) : entries.length === 0 && listing ? (
                <tr>
                  <td colSpan={4} className="ctl-files__empty">
                    空目录 — 可上传文件或新建目录。
                  </td>
                </tr>
              ) : (
                entries.map((entry) => {
                  const active = selected?.path === entry.path;
                  return (
                    <tr
                      key={entry.path}
                      className={`${active ? "is-selected " : ""}${entry.type === "dir" ? "is-dir" : ""}`}
                      aria-selected={active}
                      tabIndex={0}
                      onClick={() => {
                        if (entry.type === "dir") void openFile(entry);
                        else setSelected(entry);
                      }}
                      onDoubleClick={() => {
                        if (entry.type !== "dir") void openFile(entry);
                      }}
                      onKeyDown={(event: KeyboardEvent<HTMLTableRowElement>) => {
                        if (event.key === "Enter") {
                          event.preventDefault();
                          if (entry.type === "dir") void openFile(entry);
                          else void openFile(entry);
                        } else if (event.key === " ") {
                          event.preventDefault();
                          setSelected(entry);
                        }
                      }}
                    >
                      <td>
                        <span className={`ctl-file-name ctl-file-name--${entry.type}`}>
                          <Icon
                            name={entry.type === "dir" ? "folder" : entry.type === "link" ? "link" : "file"}
                            size={17}
                            aria-hidden="true"
                          />
                          <span title={entry.path}>{entry.name}</span>
                          {entry.type === "link" ? <em>link</em> : null}
                        </span>
                      </td>
                      <td className="ctl-files-num">{entry.type === "dir" ? "—" : formatBytes(entry.size)}</td>
                      <td>{formatModified(entry.modified)}</td>
                      <td className="ctl-files-mono">{entry.mode || "—"}</td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
          {loading && listing ? (
            <div className="ctl-files__loading" role="status">
              <span className="spinner" aria-hidden="true" /> 正在刷新…
            </div>
          ) : null}
          {previewLoading ? (
            <div className="ctl-files__loading" role="status">
              <span className="spinner" aria-hidden="true" /> 正在读取文件…
            </div>
          ) : null}
        </div>
      </div>

      {preview ? (
        <section className="ctl-file-preview" aria-label={`文件预览：${preview.entry.name}`}>
          <header className="ctl-file-preview__head">
            <div>
              <strong title={preview.entry.path}>{preview.entry.name}</strong>
              <span>
                {formatBytes(preview.data.size)} · {preview.data.encoding === "utf-8" ? "文本" : "二进制"}
              </span>
            </div>
            <button
              type="button"
              className="icon-btn icon-btn--sm"
              onClick={() => setPreview(null)}
              aria-label="关闭文件预览"
              title="关闭"
            >
              <Icon name="close" size={16} />
            </button>
          </header>
          <div className="ctl-file-preview__body">
            {preview.data.encoding === "utf-8" ? (
              <textarea
                value={preview.text}
                onChange={(event) =>
                  setPreview((current) =>
                    current ? { ...current, text: event.target.value, dirty: true } : current,
                  )
                }
                spellCheck={false}
                readOnly={preview.data.truncated || Boolean(busyAction)}
                aria-label="文件内容"
              />
            ) : (
              <div className="ctl-file-preview__binary">
                <Icon name="file" size={26} />
                <strong>二进制文件</strong>
                <p>内容以 Base64 传输，不在此处按文本编辑。可下载到本地处理。</p>
              </div>
            )}
          </div>
          {preview.data.truncated ? (
            <p className="ctl-file-preview__note">
              仅预览前 {formatBytes(preview.data.read_bytes)}；为避免覆盖完整文件，已禁用保存，可下载或使用命令行处理。
            </p>
          ) : null}
          <footer className="ctl-file-preview__foot">
            <span>
              {preview.dirty
                ? "有未保存修改"
                : preview.data.encoding === "utf-8"
                  ? preview.data.truncated
                    ? "预览已截断 · 保存已锁定"
                    : "内容已加载 · 编辑后可保存"
                  : "二进制传输模式"}
            </span>
            {preview.data.encoding === "utf-8" ? (
              <button
                type="button"
                className="btn btn--primary btn--sm"
                onClick={() => void handleSave()}
                disabled={
                  !preview.dirty ||
                  preview.data.truncated ||
                  Boolean(busyAction)
                }
              >
                {busyAction === "save" ? "保存中…" : "保存修改"}
              </button>
            ) : null}
          </footer>
        </section>
      ) : null}
    </div>
  );
}
