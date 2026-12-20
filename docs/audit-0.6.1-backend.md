# Mini Cochise 0.6.1 后端审计报告（只读审计）

> 审计对象：`src/mini_cochise/**`、`tests/**`，并对照 `web/src/**` 的调用点与 `docs/0.6.0-api-contract.md`。
> 审计方式：逐文件读码 + 只读脚本验证（不改仓库代码、不发真实网络请求、不输出任何密钥）。
> 基线：`python -m pytest -q -m "not docker"` → **191 passed, 1 deselected**（0.6.0 测试全绿，下文问题均为测试未覆盖的真实缺口）。
> 结论标记：P0 = 立即阻断；P1 = 0.6.1 必须修；P2 = 0.6.1 尽量修 / 有明确绕过；P3 = 可延后。

---

## 0. 结论速览

| 主题 | 结论 | 最高优先级 |
|---|---|---|
| A 项目数据布局 | 推荐 **混合布局**：项目自有可变数据放 `projects/<id>/`，全局设置/派生索引（资产库、知识、记录查询）留在 `data_dir` 根。0.6.1 不搞一次性大搬迁：**单一路径解析 + 双读回退 + 懒迁移/显式迁移 + 导出**。 | P1（先修双根分裂、工具 workspace 不隔离、跨数据目录日志混读） |
| B 工具分类 | 现阶段真实存在的只有「内置工具」与「GitHub 外部工具」，后者本质就是**插件**。MCP / 技能在代码里**完全不存在**（全仓 grep `mcp|skill` 零命中）。0.6.1 只做「内置 / 插件」两类的最小分类与字段补齐；MCP、技能只能以 `supported:false` 显示或干脆不展示，不得提供启用/开关。 | P1（Planner 用外部工具越过任务白名单，见 D-02） |
| C 权限模式 | 三模式可行，但必须做成**独立字段 `permission_mode`**（与 `mode=mock/live` 正交），并在服务端设唯一强制点。现有代码有 3 个洞：`run_shell` 完全不受 scope 约束；recon 绕过审批；外部插件 scope 只做 URL 正则。不修这三点，「沙箱」就是名义上的。 | P1 |
| D 其他问题 | 共 22 条（D-01…D-22）：**P1×3**（D-01 CORS/无来源校验、D-02 Planner 外部工具越权、D-03 跨数据目录日志混读）、**P2×13**（D-04…D-16）、**P3×6**（D-17…D-22）；另有 C.3 的 recon 绕过审批、`run_shell` 无 scope、外部插件 scope 弱校验 3 项 P1 级权限洞。**无已确认的 P0**。 | P1 / P2 |

---

## A. 项目数据布局：分项目目录 vs 统一目录

### A.1 现状（代码证据）

1. **一个 `data_dir` 两个根**：
   - `storage_paths.py:112-116`：`SESSION_LOG_DIR = DATA_DIR/"sessions"`，`ASSET_REGISTRY_PATH = DATA_DIR/"assets.sqlite3"`，`UI_SETTINGS_PATH = DATA_DIR/"ui_settings.json"`，`LAB_LOG_PATH = DATA_DIR/"lab.jsonl"`。
   - `sessions.py:225-232`：`SessionManager(log_dir=…, data_dir=None)` 时 `self.data_dir = self.log_dir.parent / "workspace"`；`sessions.py:243-245` 用它构造 `ProjectStore`、`SettingsStore`、`SessionStore`。
   - `api.py:1120-1124` 创建默认 manager 时**不传 `data_dir`** → 于是默认 `logs/` 根下散落 `assets.sqlite3 / ui_settings.json / lab.jsonl / sessions/*.jsonl`，而 `projects/、sessions/*.json(meta)、reports/、settings.json、secrets.json` 在 `logs/workspace/`。`docs/0.6.0-api-contract.md:59-62` 把这个结构写进了契约，但它不是一个「数据目录」而像两个。
   - 实际磁盘已验证：`logs/assets.sqlite3`、`logs/ui_settings.json` 与 `logs/workspace/{projects,sessions,reports,settings.json,secrets.json}` 并存。
2. **会话跨项目混放**：`SessionStore`（`session_store.py:12-50`）在单一 `sessions/` 目录按 `<session_id>.json` 平铺；`project_id` 只是 meta 里的一个字段（`sessions.py:379`），启动时 `load_all()` 全量读取全部 JSON（`session_store.py:33-40`），`snapshots(project_id=…)` 靠内存过滤（`sessions.py:562-574`）。事件 JSONL 又在另一个平铺目录 `data_dir/sessions/<sid>.jsonl`（`sessions.py:262,494`）。报告平铺在 `data_dir/workspace/reports/<key>.md|json`（`reporting.py:651-659`）。运行期目录 `<data_dir>/sessions/<sid>/kb.json` 由 `controller.py:695` 创建。
3. **工具 workspace 根本不按项目隔离**：`lab.py:21` 的 `ATTACKER_WORKSPACE = PROJECT_ROOT/"lab"/"attacker"/"workspace"` 是全局唯一目录，`sessions.py:1235-1241` 每个实时会话都把它交给 `ToolRegistry.for_task(workspace_dir=ATTACKER_WORKSPACE)`；`ToolRegistry.read_file`（`registry.py:272-326`）直接读该宿主目录，`run_shell`（`registry.py:213-270`）在 attacker 容器里对同一挂载读写。两个项目的并发会话可以互相读到/覆盖对方文件。
4. **派生数据全局混放、无项目维度**：`AssetRegistry` 的 sqlite schema 没有 `project_id`/`engagement_id` 维度（`assets.py:126-142`）；`_knowledge()` 直接 `DATA_DIR.glob("**/kb.json")` 混所有项目（`api.py:932-940`）；`custom_asset_inputs()` 遍历全部内存会话（`sessions.py:1686-1713`）。同时证据路径被硬编码为 `"workspace/sessions/{sid}.json"`（`sessions.py:1517-1520,1708-1709`），与真实 `data_dir/workspace/sessions/…` 只在默认布局下偶然一致。
5. **切换数据目录不搬数据**：`storage_paths.update_storage_setting`（`storage_paths.py:139-188`）只写 `configs/storage.json`，重启后指向新目录，旧数据原地不动，也没有任何提示或迁移工具。`storage_info()`（`storage_paths.py:119-136`）只报告 `restart_required`。

### A.2 两种方案对比

| 维度 | 统一目录（现状） | 每项目一个目录 |
|---|---|---|
| 隔离 | 弱：只能靠 `project_id` 过滤；工具 workspace 完全不隔离；删除/导出靠扫描 | 强：目录边界即隔离边界；可为每个项目挂独立 workspace（`ToolRegistry` 构造器已支持 `workspace_dir`，`registry.py:99,111`） |
| 备份/迁移 | 一个根整体拷贝即可；但「只备份/迁移一个项目」做不到，会话、报告、kb 分散在三处 | 拷贝/压缩一个 `projects/<pid>/` 即可带走该项目全部（meta、jsonl、kb、报告）；前提：派生索引可重建 |
| 跨项目查询（records/failures/knowledge/assets） | 直接扫描一个目录，最简单 | 需聚合遍历 `projects/*/`；在本地单用户规模（几十项目、几百会话）下可接受，或另建全局派生索引 |
| 删除项目 | 现状是只删 `projects/<id>.json`（`projects.py:221-230`），会话/报告/资产全部残留；`api.py:1767-1772` 仅返回 `{deleted:true}` | 天然 = 删除/移入回收站一个目录；但**必须同时决定**会话与派生索引的归属（见 A.3） |
| Windows 路径 | 路径短、简单 | 每层多 `projects/<id>/sessions/`，`sess-YYYYMMDD-HHMMSS-xxxxxx.jsonl` 名字长，叠加用户把 `data_dir` 指到深层目录时可能触碰 260 字符上限；同时需要校验 id 里的 `:`、保留名（`CON/NUL/…`），现有 `SessionStore._safe_id`（`session_store.py:19-20`）与 `ProjectStore._path`（`projects.py:97-100`）只拦了 `/ \ ..` |
| 现有数据兼容 | 基线，零成本 | 需要旧布局只读回退 + 迁移；现有 `load_all()` 一次读全量，加回退后要去重（同 id 两处并存时按 `updated_at` 取新） |
| 并发写入 | 单文件 `atomic_write_*`（`storage.py:60-88`）+ 进程内锁；但项目 JSON 被多个会话线程同时 `add_memory_if_absent`（`sessions.py:1483-1492`）+ 用户编辑；跨进程无锁 | 项目目录可加独立文件锁；项目内 `project.json` 仍是多会话写入热点，需与现在相同的串行化；会话自身文件天然互不干扰 |

**结论**：从「隔离、按项目备份/迁移、删除项目」三个核心诉求看，**每项目一个文件夹更好**；从「跨项目查询、现有代码复杂度」看，保持统一的全局**派生索引**更好。所以推荐**混合**而不是二选一。

### A.3 0.6.1 可落地方案（不搞大重写）

**目标布局（v2）**

```
<data_dir>/
  settings.json  secrets.json  ui_settings.json  assets.sqlite3  lab.jsonl   # 全局，不变
  projects/<project_id>/
      project.json                       # 现 projects/<id>.json 原样搬入
      sessions/<session_id>.json         # 会话 meta（原 workspace/sessions/<sid>.json）
      sessions/<session_id>.jsonl        # 事件流（原 sessions/<sid>.jsonl）
      sessions/<session_id>/kb.json      # run_dir（原 sessions/<sid>/）
      reports/<session_id>.md|.json
  sessions/<sid>…                        # 无项目归属的会话，保持旧路径
  reports/…                              # 无项目归属的报告，保持旧路径
  _layout.json                           # {"version":2,"migrated":{...},"updated_at":...}
  _trash/<project_id>-<ts>/              # 删除项目时整目录移入（可恢复）
```

**0.6.1 最小改动清单**

1. **先消灭双根（必须）**：新增 `layout.py` 作为唯一路径解析器（`session_meta_path/log_path/run_dir/report_path/project_path`）；`SessionManager` 构造时显式接收 `data_dir`（由 `storage_paths.DATA_DIR` 派生），`api.create_app` 传入；`sessions.py`/`reporting.py`/`api.py` 不再各自拼 `"workspace"`。顺手把硬编码证据路径 `"workspace/sessions/{sid}.json"` 改为 `layout` 计算出的相对路径。
2. **双读回退**：`SessionStore.load_all()` 依次扫 v2 `projects/*/sessions/*.json` → 无项目 `sessions/*.json` → 旧 `workspace/sessions/*.json`，按 `id` 去重（优先 `updated_at` 较新者）；`_log_files`/`_trace_records`/`_find_log` 同样先查 v2 再查旧路径，**并且只扫当前 `data_dir`**（见 D-03，`api.py:308-328` 现在无条件混入 `PROJECT_ROOT/logs/eval/*`）。
3. **写入策略**：有 `project_id` 的会话新写入一律进 v2；无项目的会话继续写旧路径（不制造第三种位置）。旧会话保持原地只读，读时照常工作。
4. **迁移方式（推荐「懒迁移 + 显式全量」，不做启动自动搬）**：
   - 懒迁移：首次读到某旧会话/某项目时，在其所属项目目录上加文件锁（`<project_dir>/.lock`，创建失败视为忙碌跳过），按 `copy → fsync → os.replace → 校验字节数 → 删旧` 顺序迁该项目全部文件，写 `_layout.json` 标记；任何一步失败则保持旧位置并继续只读，不半搬。
   - 显式：`POST /api/storage/migrate {dry_run: bool}` + CLI `mini_cochise storage migrate --dry-run`；返回 `{projects, sessions, files, bytes, conflicts[]}`，`dry_run=true` 只报告。迁移前把 `logs/workspace` 与 `logs` 根下旧文件列进报告，便于用户先备份。
   - 导出：`GET /api/projects/{id}/export` 打 zip（project.json + 该项目 sessions/reports），不依赖迁移是否完成。
   - 回滚：迁移期间旧文件在 `copy+校验` 通过后才删除；`_layout.json` 记录每个 session 的原路径，失败可人工回退。
5. **删除项目语义（二选一并写进契约）**：推荐「把 `projects/<pid>/` 整目录移入 `_trash/`，会话随之不可见但可恢复」；若产品坚持现状文案「会话与日志已保留」（`web/src/pages/HomePage.tsx:240`），则删除时把会话移到 `sessions/`（无项目）并把 meta 的 `project_id` 置空，同时前端在 `getProject` 404 时回退到 `/sessions/:id`（现状见 D-08）。无论哪种，当前「只删一个 json、会话变孤儿」必须改。
6. **并发**：会话级写入沿用 `atomic_write_*` + `state.lock`；项目级 `project.json` 的读-改-写在 `ProjectStore._lock` 外再加项目目录文件锁；`project_memory` 写入保持串行。单后端进程作为前提写进文档，启动时用锁文件阻止两个后端同时指向同一 `data_dir`。
7. **Windows**：id 统一正则校验（拒绝 `:`、空白、`<>"|?*`、结尾点/空格、`CON/NUL/PRN/AUX/COM1…`），`project_relative` 继续输出 posix 相对路径；迁移测试覆盖「深层 `data_dir` + 长 session id」的路径长度与 `\\?\` 前缀决策（超过 240 字符时启用）。
8. **派生索引**：`assets.sqlite3` 增加 `project_id` 列（`AssetRegistry` 写入时带上会话所属项目），查询 API 支持 `?project_id=`；`_knowledge` 仍全局但每条带 `project_id`，可按需过滤；`records/failures` 是查询视图不落盘，迁移后自动跟随。
9. **工具 workspace 隔离（必须）**：live 会话创建会话专属目录（如 `sessions/<sid>/workspace` 或 `projects/<pid>/workspace/<sid>`），作为 `ToolRegistry.for_task(workspace_dir=…)` 传入，并同步容器侧挂载；`ATTACKER_WORKSPACE` 仅作旧数据兼容的回退。否则 A 的「按项目隔离」在数据层做了、执行层仍是所有会话共享一个 `/workspace`。

**验收测试（A）**

- 新建两个项目各建 mock/live 会话 → 断言文件落在各自 `projects/<id>/sessions/`，旧 `sessions/` 不再新增项目会话。
- 预置旧布局（`workspace/projects/*.json`、`workspace/sessions/*.json`、`sessions/*.jsonl`）→ 启动后 `GET /api/projects`、`GET /api/sessions/{id}`、`GET /api/sessions/{id}/report` 全部可读；懒迁移一次后旧路径不再被写。
- `delete_project` 后：`GET /api/projects/{pid}` 404；按所选语义断言会话「可恢复」或「已迁到无项目目录且 `/sessions/:id` 可打开」。
- 两个会话并发写同一项目 memory → 最终两份都在（无丢写）；两个进程同时启动同一 `data_dir` → 第二个报错退出。
- `data_dir` 指向深层临时目录（总长度 > 240）建会话 → 成功。
- 旧 `logs/eval/*.jsonl` 存在时切换 `data_dir` → `/api/records` 不再出现旧目录会话（对应 D-03）。

---

## B. 工具分类：插件 / MCP / 技能

### B.1 现状能力盘点（代码证据）

全仓 `grep -i "mcp|skill|skills"` 在 `src/mini_cochise` 下 **0 命中** —— MCP 与技能都不是「半成品」，而是**不存在**。

| 能力 | 内置工具 | GitHub 外部工具（= 插件） | MCP | 技能 |
|---|---|---|---|---|
| 注册 | 硬编码 `TOOL_NAMES`（`registry.py:32`）+ 停用表 `disabled_builtin_tools`（`settings_store.py:31-36,513-546`） | `tools_cache/registry.json` 持久化 `ToolManifest`（`tool_onboarding.py:47-73,648-670,715-719`） | 无 | 无 |
| 状态机 | 仅 enabled/disabled | `ToolStatus = metadata_only/building/ready/needs_adapter/failed` + `enabled` + `healthcheck_passed` + `ready_to_enable`（`tool_onboarding.py:27-29,60-63`） | 无 | 无 |
| 元数据 | 无 schema，靠方法签名 | `adapter_type`（`dockerfile/go_cli/python_cli/node_cli/http_api/prebuilt_image/unknown`，`tool_onboarding.py:31-39`）、`capabilities`、`entrypoint`、`args_schema`（按 adapter 静态生成，`_args_schema_for` 401-441）、`timeout_s`、`network`（恒为 `"none"`，1047） | 无 | 无 |
| 执行 | `ToolRegistry` 方法（`registry.py:213-483`） | `registry.call → _call_external`：CLI 类一律 `docker run --network container:<attacker>`（`registry.py:540-648`），`http_api` 起容器 + attacker 内 curl（650-789）；`args` 必须是 `arguments` 字符串数组（511-526） | 无 | 无 |
| Planner | `task.allowed_tools`（`planner.py:103-127,158-181`） | `enabled_tools() → planner_capabilities()`（`tool_onboarding.py:778-817`）→ `controller.py:520-523` 传给 `planner.plan` → `planner._validate_spec_tools` | 无 | 无 |
| Executor | `spec.allowed_tools` + `tools.available_tools`（`executor.py:242-248`） | 同左；`available_tools` 追加 enabled 的 `manifest.name` 与 `manifest.id`（`registry.py:180-188`） | 无 | 无 |
| 审批 | 按 `tool` 名匹配 `roe.confirm_tools`（`sessions.py:877-934`） | 同左 | 无 | 无 |
| 前端 | 「内置工具」卡（`web/src/pages/ToolsPage.tsx:409-493`） | 「外部工具」卡 + GitHub 接入/启用/删除（`ToolsPage.tsx:494-690`） | 无 | 无 |

### B.2 缺口（对照 planner / executor / team / onboarding）

- **插件没有「一个插件多个工具」的概念**：一个仓库只能产出一个 `ToolManifest`、一个 `entrypoint`；`capabilities` 只是字符串标签，不参与任何校验。真实 MCP server 或技能包通常是一组能力，现有模型装不下。
- **插件的 `network` 字段是摆设**：`ToolManifest.network` 恒为 `"none"`（`tool_onboarding.py:1047`），`ToolRegistry._call_external` 从不读取它（`registry.py:540-648` 无引用），一律 `--network container:attacker`。UI 上展示的「网络」与实际执行不符。
- **插件的 scope 校验很弱**：`_check_external_scope`（`registry.py:533-538`）只在 argv 里正则找 `https?://…`；传 `host`、`host:port`、裸 IP、域名的 CLI 参数完全绕过。沙箱模式下这等于没有边界。
- **Planner 越权**：`_validate_spec_tools` 把**所有** enabled 外部工具名并入允许集合（`planner.py:164`），不检查是否在 `task.allowed_tools`（D-02）。
- **启用/删除按名字查找有歧义**：`enable` 用 `id or name` 取第一个（`tool_onboarding.py:871-880`），`_find_tool` 同理（901-906）；同一仓库二次接入会得到 `slug@job` 的第二个 id 但 `name` 相同，同名工具同时启用时 `resolve_enabled` 返回 None（786-798），调用时报「不可用」。
- **删除会误删共享缓存**：见 D-11。`remove` 只清理了注册与缓存文件，但同一 clone/build 目录可能被多个 `ToolManifest` 共用（`tool_onboarding.py:859-869,1260-1263,1317`）。
- **接入构建阶段仍会执行仓库代码**：`docker build` 默认走 bridge 网络（`tool_onboarding.py:1398-1406`），仓库 Dockerfile 的 `RUN` 指令会联网；`go build`/`node build` 也一样（1320-1345、1438-1450）。这是「接入即信任仓库」的设计，需要在 UI/文档里写明，并考虑构建阶段 `--network none`（需要依赖缓存时说明）。
- **Team 与工具无关**：`run_team_consultation`（`team.py:402-565`）只用 LLM 产出简报，不碰工具，也没有「团队角色可见哪些工具」的概念；三成员都用 `planner` 角色模型（`team.py:437-442`）。
- **没有「技能」的落点**：Planner/Executor 的系统提示是固定读文件（`planner.py:19-20,72-92`；`executor.py:27-32,168-184`），没有任何「按任务/项目追加指令包」的机制；`executor._validate_call`（`executor.py:242-248`）会把任何不在 `spec.allowed_tools`/`available_tools` 的名字当非法工具，所以技能也不能伪装成工具塞进 `allowed_tools`。

### B.3 0.6.1 最小可行分类（不伪装未实现能力）

**结论**：不要在 0.6.1 引入 MCP / 技能的交互入口与开关。把现有两类做成显式分类，把另外两类只作为「不支持」的事实告诉前端。

1. **数据模型（增量、向后兼容）**
   - `ToolManifest` 增加 `kind: Literal["plugin"] = "plugin"`（默认值保证旧 `tools_cache/registry.json` 直接可读）。
   - API `/api/tools` 保留 `tools` / `external_tools` / `planner_tools` 三个旧字段不变（0.6.0 契约），新增：
     ```ts
     {
       groups: {
         builtin: ToolInfo[],            // 现有 tools，逐项加 kind:"builtin"
         plugins: ExternalTool[],        // 现有 external_tools，逐项加 kind:"plugin"
       },
       unsupported: ["mcp", "skill"]     // 仅声明，不含任何可启用项
     }
     ```
   - `ToolRegistry` / `settings_store.BUILTIN_TOOL_NAMES` 不加入任何 MCP/技能名字，避免 `set_disabled_builtin_tools`（`settings_store.py:517-533`）把不存在的东西当内置工具校验。
2. **UI 建议**
   - ToolsPage 分两区：「内置工具」「插件（GitHub 外部工具）」；文案统一「插件」而不是含糊的「外部工具」。
   - 页面底部一行说明：「MCP 与技能：0.6.1 未支持，暂无可用条目」——**不带开关、不带空列表卡片可点击、不带启用/删除按钮**。不要出现 `mcp_servers: []` 这类看起来像已接好的字段。
3. **顺手修掉的插件缺口**（不改分类也能做）
   - 白名单：Planner 的允许集合必须严格等于 `task.allowed_tools ∩ 可用工具`（外部工具能否用由会话创建时是否写入 `task.allowed_tools` 决定，`api.py:1062-1077`），修 D-02。
   - 外部工具 scope：`_check_external_scope` 对 argv 中的裸 host/IP、`host:port` 也做 `is_url_in_scope` 检查（或至少检查 `scope` 里的主机集合），修 B.2；做不到就让「插件」在沙箱模式下必须审批。
   - 把 `manifest.network` 接上或从 UI/模型里删掉，别展示一个不生效的字段。
4. **将来（0.6.2 之后）**
   - MCP：新增 `kind:"mcp"`、`mcp_servers` 配置、`tools/list` 发现、`mcp__<server>__<tool>` 命名空间、连接生命周期与健康检查、`ToolRegistry.call` 分发；审批仍按工具名走 `confirm_tools`，scope 在 MCP 客户端层做。
   - 技能：独立 `SkillManifest{id,name,description,instructions,applies_to}` 与加载器，注入 Planner/Executor 系统提示或 KB，不进 `allowed_tools`、不进 `TOOL_NAMES`。

**验收测试（B）**：旧 `registry.json` 反序列化默认 `kind=plugin`；`/api/tools` 新字段存在且 `unsupported` 不含任何可启用条目；Planner 无法把不在 `task.allowed_tools` 的已启用插件放入 `spec.allowed_tools`（应报 `allowed_tools contains tools outside the task manifest`）；新建会话不传 `allowed_tools` 时不会自动获得插件；`planner_tools` 中不出现 `mcp*`/`skill*` 条目。

---

## C. 权限模式：仅问答 / 沙箱 / 完全权限

### C.1 现有链路盘点（三模式要挂接的点）

| 环节 | 代码位置 | 现行行为 | 备注 |
|---|---|---|---|
| 会话创建 | `api.py:93-109,1212-1308`；`sessions.py:415-549` | `CreateSessionRequest{mode: mock\|live, target_url, instructions, scope, allowed_tools, max_steps, project_id, recon, recon_enabled, title, team_enabled, reasoning_effort}`；custom 目标强制 `mode=live`（`api.py:1033-1034`）；`allowed_tools` 只在 custom 分支被过滤（1059-1077） | 完全没有权限字段 |
| 会话启动 | `sessions.py:1145-1263` | `mode=="mock"` → `_run_mock`（1275-1419，不建 registry、不调 `tools.call`，只发事件）；否则 `_run_live` 建 `ToolRegistry.for_task` + `run_task` | 「模式」与「权限」现在是同一个 `mode` 字段，必须拆开 |
| 问答 | `api.py:1419-1426`；`sessions.py:1618-1669` | 只拿会话报告 + `client.complete`，**不绑定任何工具**；模型不可用时降级 `deterministic_answer`（`reporting.py:662-715`） | 已天然满足「仅问答不调工具」 |
| RoE | `projects.py:18-33,189-219`；`api.py:1227-1233,1729-1745`；`sessions.py:510,877-934` | `RoePolicy{require_confirmation, confirm_tools(default ["run_shell"]), notes}`；建项目时若 `settings.approval_default()` 为真则默认 `require_confirmation=true`；会话创建时把项目 RoE 复制为快照 `state.roe` | 项目改 RoE 不影响已建会话 |
| 审批 | `sessions.py:839-934`；`executor.py:586-615`；`api.py:1428-1454` | 仅 `executor` 在每次工具调用前调 `confirmation_callback`；`require_confirmation` 为真且 `tool in confirm_tools` 才阻塞等待（超时 600s / stop → deny）；结果写入 `state.approvals` 并持久化 | `_run_recon` **不经过**回调（见 C.3） |
| ToolRegistry | `registry.py:94-193,485-509` | `disabled_builtin_tools` 过滤 `available_tools` 与 `call`；scope 只在 `http_request`（352-353）和外部 URL 正则（533-538）生效；**`run_shell` 没有任何 scope 校验**（213-270） | 见 C.3 |
| recon | `controller.py:225-253,466-470` | custom 且 `recon_enabled` 时，在团队/Planner 之前直接 `tools.http_request("HEAD"/"GET", task.entry)`，结果写 KB；失败不中断 | 不经审批（绕过 RoE） |
| team | `controller.py:310-325,471-491`；`team.py:402-565` | 仅 custom live；首位 Planner 之前并行调 3 个 LLM，只产出简报写 KB；不调用工具；不计预算门控（D-10） | 与权限模式正交 |
| mock | `sessions.py:1275-1419` | 确定性脚本事件，不调用任何真实工具/模型；custom+mock 被 API 拒绝（`api.py:1033-1034`） | 「沙箱/完全权限」只对 live 有意义 |

### C.2 三模式语义（建议作为 0.6.1 规格）

把「执行后端」`mode ∈ {mock, live}` 与「权限模式」`permission_mode ∈ {qa, sandbox, full}` **正交拆开**：

| permission_mode | 入口 | 工具/执行 | RoE/审批 | scope | team | recon |
|---|---|---|---|---|---|---|
| `qa` 仅问答 | 新建会话（可不填 `target_url`/`scope`/`allowed_tools`）或对既有会话的 follow-up | **不创建 `ToolRegistry`、不进入 controller/executor**；只做纯文本对话并写 `messages`（可复用 `sessions.ask` 的报告问答路径做 0.6.1 实现：一次 `client.complete`，system 明确「禁止调用工具」，超时/无模型走 `deterministic_answer`） | 不涉及 | 不涉及 | 强制忽略/禁止 `team_enabled` | 不运行 |
| `sandbox` 沙箱 | 需 `mode=live` + `target_url` | 工具 = `task.allowed_tools ∩ 未停用内置`；`http_request` 与外部插件 URL 必须 in-scope；**0.6.1 建议默认剔除 `run_shell`**（若要保留则必须满足 C.3 的两条：强制审批 + 文档声明 shell 无网络边界） | `roe.require_confirmation` 生效；recon 也纳入审批/固定为只读探针（C.3） | 硬约束 | 允许（LLM-only） | 允许（受 scope + 只读 HEAD/GET） |
| `full` 完全权限 | 需 `mode=live` + `target_url` | 等同 0.6.0 现行 live：允许全部未停用内置工具与显式启用的插件 | **仍受 RoE 约束**：`require_confirmation` 为真时照常审批；「完全权限」只解除模式层收紧，不解除 RoE 与 scope | **仍受 scope 硬约束**（`http_request`、外部 URL 检查）；`run_shell` 维持现状并明示不受 scope 约束 | 允许 | 允许 |

**关键定义**：最终约束 = `scope（硬） ∩ permission_mode 模式地板 ∩ RoE 审批 ∩ task.allowed_tools ∩ 已启用工具`。模式地板不可被 RoE 放宽；RoE 只能在此基础上增加审批。

**兼容与默认值**：
- 旧会话 meta 没有 `permission_mode`：读取时按 `full` 处理（等价 0.6.0 行为，避免重试/分叉旧 preset 会话突然缺 `run_shell`）；新建会话默认取 `settings.default_permission_mode`，初值建议 `sandbox`。
- `mode=mock` + `permission_mode∈{sandbox,full}`：仍走 mock 脚本（无真实工具）；`permission_mode=qa` 时忽略 mock/live，直接问答。
- 老前端（不传字段）：后端按默认值填入并写回，快照始终含 `permission_mode`。

### C.3 必须同时修的强制点（否则沙箱名不副实）

1. **recon 绕过审批（P1）**：`controller.py:225-253` 的 `_run_recon` 直接调 `self.tools.http_request`，而审批只在 `executor.py:589-615`。修法（二选一，推荐前者）：把 `self.confirmation_callback` 传进 `_run_recon`，对 `tool="http_request"` 走同一回调（被拒则记 `recon_result ok=false` 并继续）；或在合同里把 recon 定义为「scope 内只读 HEAD/GET 探针，不适用 confirm_tools」，并在 UI/文档明说。`sandbox` 模式严禁绕过。
2. **`run_shell` 无 scope（P1，设计层）**：`registry.py:213-270` 直接在 attacker 容器 `sh -lc`，可访问容器能到的一切，`is_url_in_scope` 完全不参与。0.6.1 最省事且可验证的做法：`sandbox` 模式从 allowed_tools 剔除 `run_shell`（`api.py:1059-1077` + 新的有效工具函数），`full` 模式保留并在 UI 标注「shell 不受 scope 约束」；要真正给 shell 加边界需要容器层 egress 白名单/网络策略，放到 0.6.2。
3. **外部插件 scope 正则（P1）**：`registry.py:533-538` 只查 argv 里的 `http(s)://`；`sandbox` 模式下插件要么禁止、要么对宿主/端口参数做 `is_url_in_scope` 检查并要求显式审批。
4. **Planner 越权（P1，D-02）**：见 D-02，模式过滤必须和 Planner 校验共用同一份「有效工具集」。
5. **`_run_live` 必须有唯一强制点**：在 `sessions._run_live` 构造 `ToolRegistry` 之前按 `permission_mode` 算出 `effective_tools` 并同时传给 `ToolRegistry`（停用集合 + 允许集合）与 Planner 校验能力，避免「Planner 能看到但 Executor 报不可用」（D-09 同类问题）。
6. **快照/持久化**：`_session_meta`（`sessions.py:356-406`）与 `snapshot`（576-630）加 `permission_mode`；`_state_from_meta`（259-354）读取并默认 `full`；`SessionUpdateRequest`（`api.py:111-118`）**不**允许中途改权限（改了也只在下次创建生效，避免运行中语义漂移）；`/api/settings` 暴露 `default_permission_mode`。
7. **`qa` 不得假装执行**：`qa` 会话的 `snapshot` 里 `steps_used=0`、无 `tool_call` 事件；`POST /api/sessions` 对 `qa` + `target_url`/`allowed_tools`/`team_enabled` 明确 400 或在响应里回显被忽略项（推荐 400，别静默丢弃）；`message`/`fork`/`retry` 继承 `permission_mode`；`/ask` 仍是只读问答，不因 `permission_mode=full` 而获得工具。

### C.4 测试清单（C）

- `qa`：创建不传 `target_url` 成功；不构造 `ToolRegistry`（用 spy `tools_factory` 断言未被调用）；全程无 `tool_call`/`approval_*` 事件；`team_enabled=true` 被拒或事件中无 `team_*`；带 `target_url` 返回 400；`/ask` 正常；模型不可用时返回确定性回答。
- `sandbox`：`http_request` 对 scope 外 URL 返回 tool 错误且事件里 `ok=false`；`allowed_tools` 含 `run_shell` 时被剔除（或进入强制审批）；`roe.require_confirmation=true` 时 `run_shell`/`http_request` 调用挂起并生成 `approval_required`，allow 后执行、deny 后 `approval denied`、超时 deny、stop 后 deny；recon 在 `require_confirmation` 下也产生审批（若采用方案 A）；`team_enabled` 只走 LLM、不产生工具调用。
- `full`：scope 外 `http_request` 仍被拒绝；`require_confirmation=true` 仍触发审批（证明 full 不放宽 RoE/scope）；`run_shell` 可执行（mock docker runner）。
- 持久化：写 meta 后重启（重新 `SessionManager`），`permission_mode` 保持；旧 meta 无字段 → 读出 `full`；`_state_from_meta` 不因未知字段崩溃。
- 组合：`mock` + `sandbox` 仍不执行真实工具；`fork`/`retry`/follow-up 继承 `permission_mode`（含 `qa` 不产生工具）。
- 前端：新建会话弹窗出现「仅问答/沙箱/完全权限」三选一；`qa` 不要求 `target_url`；`SessionRecord` 类型新增 `permission_mode`；运行中无权限切换控件。

---

## D. 其他真实 bug 与不合理设计

> 格式：级别｜位置｜问题｜建议修复｜验证方法。除特别注明外均为 0.6.0 引入或遗留。

### D-01（P1）本地 API 无来源校验且 CORS 全开，任意网页可跨域驱动
- **位置**：`api.py:1148-1154`（`allow_origins=["*"]`、`allow_methods=["*"]`、`allow_headers=["*"]`）；全文件无鉴权、无 `Origin`/`Host` 校验；服务只绑 `127.0.0.1`（`scripts/start.ps1:171`），但浏览器对本机的跨域请求不受此限制。
- **问题**：用户访问任意恶意网页时，该页可 `fetch("http://127.0.0.1:9167/api/…")` 并以 `*` 允许读取响应：读 `/api/settings`、`/api/providers`（base_url、模型名、key 掩码）、所有会话与报告（可能含目标资产信息），改 provider/roles、创建 live 会话触发 `run_shell` 等工具执行。利用链不需要用户点击任何东西。
- **建议**：CORS 收紧为 `http://127.0.0.1:<port>` / `http://localhost:<port>`；对非 GET 请求校验 `Origin`/`Sec-Fetch-Site`；启动时生成一次性 token（`X-MC-Token`）注入前端或在 cookie 上做 SameSite=Strict + 自定义头；至少加 `TrustedHostMiddleware`。
- **验证**：起服务后从另一源 `fetch` `POST /api/sessions` → 应被 CORS 预检或 403 拒绝；同源 UI 正常。

### D-02（P1）Planner 可把任意已启用外部工具加入 `allowed_tools`，越过任务白名单
- **位置**：`planner.py:158-172`（`allowed = set(task.allowed_tools) | set(external_names)`）、`controller.py:520-523`（总是把 `self.tools.external_capabilities()` 传给 planner）、`executor.py:242-248`。
- **证据（已用只读脚本复现）**：对 custom 任务 `allowed_tools=['run_shell']`，`Planner._validate_spec_tools(spec, task, {'ext_tool'})` 放行 `['ext_tool','finish_task']`。即：用户新建会话时没勾选的插件，只要全局处于 enabled，Planner 就能让 Executor 调用它。
- **建议**：`_validate_spec_tools` 的允许集合只能是 `set(task.allowed_tools)`（custom 再加 `finish_task`）；`external_tools` 传给 planner 的集合也先与 `task.allowed_tools` 求交；`ToolRegistry.call` 的外部分支同样以 task 的允许工具为界（不只靠 `resolve_enabled`）。
- **验证**：启用一个外部工具，创建 `allowed_tools` 不含它的会话，Planner 输出含它 → 应 `format_error` 重试并在两次后失败；`available_tools` 断言不含它。

### D-03（P1）日志/记录/回放不跟随配置的数据目录，且忽略 `manager.log_dir`
- **位置**：`api.py:308-321`（`_log_files` 无条件加入 `PROJECT_ROOT/logs/eval/formal`、`…/pilot`、`storage_paths.SESSION_LOG_DIR`）；`api.py:324-328`（`_find_log` 不传 manager）；`api.py:361-423`（`_trace_records`）、`489-521`（`_read_failures`）调用 `_log_files()`/`_trace_records()` 无参；`api.py:932-940`（`_knowledge` 用模块级 `DATA_DIR`）。
- **问题**：把 `data_dir` 切到新目录并重启后，`/api/records`、`/api/failures` 仍合并项目根 `logs/eval/*` 的旧轨迹；`/api/replay/{run_id}` 找不到 `manager.log_dir` 中的日志（测试/自定义 `log_dir` 场景直接 404）；多数据目录之间的会话视图互相污染。
- **建议**：`_log_files(manager)`、`_trace_records(manager)`、`_read_failures(manager)`、`_find_log(run_id, manager)` 统一走 manager 的 `layout`；eval/pilot 目录只在 `data_dir` 下解析，找不到就不展示；`_knowledge` 改为接受 `data_dir` 参数。
- **验证**：`DATA_DIR=A` 产生日志后切到 `B` 重启，`/api/records` 不含 A 的条目；自定义 `log_dir` 的 manager 下 `/api/replay/{id}` 返回 200。

### D-04（P2）设置页展示的预算来自 `eval.yaml`，实际运行读的是 `demo.yaml`
- **位置**：`api.py:580-582,649`（`_budgets` 读 `configs/eval.yaml`，`config_source: "configs/eval.yaml#run"`）；`sessions.py:1198-1202`（`_run_live` 读 `configs/demo.yaml`）。
- **问题**：`/api/settings.budgets` 反映的是 `eval.yaml` 的值，而 live 会话真正用的是 `demo.yaml`；用户按 UI 提示改 `eval.yaml` 不会影响执行。当前两文件数值恰好相同，掩盖了问题。
- **建议**：统一为同一个配置文件（建议 `configs/run.yaml` 或直接沿用 `demo.yaml` 并改 `config_source` 文案），`_budgets` 与 `_run_live` 都从它读取；`settings_store.budgets_overrides` 仍是最高优先级。
- **验证**：把 `eval.yaml` 的 `max_total_steps` 改成 3、`demo.yaml` 保持 25 → 设置的 `budgets` 与一次 live 运行的 `RunReport` 上界一致；反之亦然。

### D-05（P2）会话 meta 持久化存在「取快照在锁内、落盘在锁外」的丢更新竞态
- **位置**：`sessions.py:356-357`（`_session_meta` 内部加锁取快照并返回 dict）；`sessions.py:408-412`（`_persist_session` 在锁外 `session_store.save`）；所有 `_persist_session` 调用点（如 `_on_event` 1143、`update` 739、`set_review` 1615）。
- **问题**：线程 A 取到旧快照 → 线程 B 修改 `title/review/approvals` 并写入新快照 → A 把旧快照覆盖回去；磁盘上的元数据回退到旧值（内存是对的，直到下一次落盘才自愈；若 A 是最后一次写入则持久丢失）。叠加 `_persist_session` 吞掉所有异常（411-412），磁盘满/权限错误完全静默。
- **建议**：给 `SessionState` 加单调 `persist_seq`；快照时带 seq，写前比较，只有 ≥ 已落盘 seq 才写；或 `_persist_session` 全程持有 `state.lock`（写文件是毫秒级，可接受）；至少不要吞异常，记入 `state.error` 一次。
- **验证**：多线程一边循环 `_on_event` 发事件、一边高频 `update(title=...)`，结束重载 meta 断言最终 title 为最后一次设置值；并发 200 次不出现旧值。

### D-06（P2）`run_end` 的 SSE 广播早于最终 assistant 消息落盘，前端可能永久漏掉最终回复
- **位置**：`controller.py:627-648` 先 `logger.emit("run_end")` → `sessions.py:1106-1143` `_on_event` 更新状态并 `_broadcast`（`call_soon_threadsafe`）；最终消息在 `sessions.py:1188` → `1464-1493` `_finalize_session` 才 `state.messages.append(final_msg)`；前端 `web/src/pages/ProjectWorkspace.tsx:355-363` 收到 `run_end` 只 `reloadData()` 一次，随后 `379-386` 轮询因 `sessionActive=false` 停止，SSE 也被关闭。
- **问题**：`run_end` 到达浏览器后触发的 `GET /api/sessions/{id}` 若先于 `_finalize_session` 执行，返回的消息列表没有最终 assistant 回复；之后没有任何自动刷新，UI 上最终答复缺失（刷新页面才出现）。
- **建议**：把「构建并追加最终消息」移到 `run_end` 之前（controller 返回前回调，或 `_on_event` 收到 run_end 后先 finalize 再广播）；或在 `_finalize_session` 后补发一个 `assistant_message`/`session_finalized` 事件；前端收到 `run_end` 后在 300–500ms 再 reload 一次或监听终态变化触发二次刷新。
- **验证**：用慢速 `build_final_message`（monkeypatch sleep 200ms）+ TestClient SSE 读流：断言收到 run_end 后立刻 GET 也能拿到最终消息；浏览器抓包复现。

### D-07（P2）重启后遗留的 pending 审批可被「批准」但不会恢复执行；历史审批混入新运行
- **位置**：`sessions.py:259-354`（`_state_from_meta` 载入 `approvals`、`finalized=True`，`approval_waiters/decisions` 为空）；`sessions.py:839-875`（`decide_approval` 不检查运行线程/是否已 finalize）；`api.py:1437-1454`；`sessions.py:877-934`（审批持久化）。
- **问题**：运行中后端重启 → 会话以 `failed` 载入，但 `approvals` 里仍有 `status="pending"` 的项。前端仍展示审批卡片，用户点「允许」返回 200 且状态变 `allowed`，但没有任何线程在等它，工具永远不会执行；`GET /api/sessions/{id}/approvals` 也一直把旧 pending 当待办。新会话的 `approvals` 初始为空所以不混，但旧会话的 `stop()` 会把这些历史 pending 全部 `deny` 掉并产生 `approval_decision` 事件。
- **建议**：载入时把所有 `status=="pending"` 的审批改为 `expired`（reason="backend restarted"）并持久化；`decide_approval` 拒绝非运行中会话（409「session is not running」）；`stop()` 只处理当前运行期产生的审批；`approvals` 推送时过滤 `expired`。
- **验证**：造一个 pending 审批的 meta 文件 + 空运行线程，`GET /api/sessions/{id}/approvals` 不应有 pending；`POST …/approvals/{id}` 返回 409；正常运行的审批不受影响（现有 s15 审批测试仍绿）。

### D-08（P2）删除项目后其会话在 UI 中「失联」，且 `delete_project` 无级联/迁移
- **位置**：`api.py:1767-1772`、`projects.py:221-230`（只删 `projects/<id>.json`）；`sessions.py:379,437-451`（会话仍带旧 `project_id`）；前端 `web/src/pages/HomePage.tsx:240`（提示「会话与日志已保留」）对比 `web/src/pages/ProjectWorkspace.tsx:239-252,308-313`：打开会话 → 取 `loadedSession.project_id` 的 `getProject(pid)` → 404 → 整个加载 `catch` 显示「加载会话失败」，连 `/sessions/:id` 也不行（因为 `getSession` 后仍会按 `project_id` 去拉项目）；`web/src/App.tsx:29` 的路由存在但被同一逻辑拖死。
- **建议**：后端在删除项目时二选一（与 A.3 一致）：把 `project_id` 置空（会话移到无项目区）或把项目目录整体移入 `_trash/` 并同步删除/标记会话；前端 `ProjectWorkspace` 在 `getProject` 404 时降级为 `project=null` 并用 `/sessions/:id` 展示；同时清除 `reports/project-<id>.*` 或明确保留策略。
- **验证**：建项目 → 建会话 → 删项目 → 打开该会话：按所选语义能正常显示（无项目归属）或明确提示已随项目删除；`GET /api/sessions/{id}` 的 `project_id` 与语义一致。

### D-09（P2）停用内置工具时 Planner 不知情（preset 任务必然失败）；且模式/停用过滤没有单一来源
- **位置**：`planner.py:158-181`（只对照 `task.allowed_tools`，不含停用信息）；`controller.py:520-523`（只传 external_tools）；`registry.py:180-188,500-501`（停用只在 Registry 侧生效）；`executor.py:242-248`。
- **问题**：用户在设置里停用 `read_file`，随后运行 preset live 任务（`tasks/manifest.json` 里 12 个任务都允许 4 个内置工具）→ Planner 照常规划 `read_file` → Executor 两次校验失败（`tool is not ready/enabled`）→ 会话以 `error/failed` 结束，用户只看到格式错误。custom 会话通过 `api.py:1059-1077` 过滤所以没事。
- **建议**：抽出 `effective_tools(task, disabled_builtin_tools, permission_mode, enabled_external)`，同时喂给 Planner 的 `task_payload.allowed_tools` / 校验集合、`ToolRegistry.for_task` 和 `_custom_task_from_request`；Planner 的修复提示里也带上当前可用工具列表。
- **验证**：停用 `read_file` 后跑 preset mock 之外的单测（fake LLM 计划 read_file）→ 应直接 `format_error` 并提示可用工具；再跑 live（mock docker）→ 规划阶段就不产出 `read_file`。

### D-10（P2）预算门控存在旁路：团队会诊、压缩调用不检查剩余预算；默认压缩阈值 100 tokens 导致几乎每轮都压缩
- **位置**：`controller.py:310-325`（`_run_team` 调用前不查 `budget.exhausted_reason()`，调用后才 `add_usage`，且 3 个成员并行调用无法中途止损）、`controller.py:337-389`（`_maybe_compress` 同样先调用后记账，且 587-592 在预算耗尽后也会被调用）、`run_config.py:23` 与 `configs/demo.yaml:7` / `configs/eval.yaml:8`（`compression_token_threshold: 100`）、`controller.py:348`（`before_tokens > threshold`）。
- **证据**：只读脚本测得 P01 初始 Planner 上下文约 99 tokens，加入 1 条 recon fact + 1 条 summary 后为 184 tokens（> 100）；`estimate_tokens` 为 `len/4`（`compressor.py:57-60`）。即任何真实的一轮之后每轮都会触发压缩调用，且压缩把**全部** KB facts/attempts 再发一遍（`compressor.py:180-204`）；3 人团队一次约等于 3 次完整规划上下文调用，均不受 `max_run_tokens` 预先约束。
- **建议**：进入团队/压缩前先检查 `exhausted_reason()` 并预留估算余量；`record` 之后若超限立刻终止；把 `compression_token_threshold` 的默认值与配置文件改为真实量级（如 8000–16000），或改成分级阈值并配合 `compression_interval_rounds`；压缩后预算不足时直接跳过压缩保留原始 KB。
- **验证**：`max_run_tokens=200` 的 custom live 会话开启 team → 应在团队前/后立即以 `budget_exhausted` 收束且总 token 不超过预算一个上界；默认配置下只跑 2 轮，断言 compressor 调用次数 ≤ 2 且上下文明显缩水前不调用。

### D-11（P2）删除外部工具会删除被其他工具共享的 clone/build/metadata 缓存
- **位置**：`tool_onboarding.py:859-869`（`_next_tool_id`：已有同名 slug 或活跃碰撞时用 `slug@job`，但 `_clone` 的目录名只由 `slug-commit` 决定：1260-1263；`_build` 的 `out_dir` 同样 1317）；`960-995`（`remove` 无条件删 `clone_path`、`artifact_path`（非 clone 时）、`metadata/<owner>__<repo>.json`；`log_path` 只在 `.json` 且位于 jobs/metadata 根时删）。
- **问题**：同一仓库二次接入（新 job）会得到第二个 `ToolManifest` id（`slug@xxxxxxxx`），但共享同一个 `repos/<slug>-<commit>`、`builds/<slug>-<commit>` 与 metadata 文件。删除其中一个（比如清理失败的那条）会把另一个仍在 registry 里、仍 enabled 的工具的源码/二进制/metadata 直接删掉 → 之后该工具调用报 artifact 不存在，UI 却显示已启用。`remove` 也不会清理 `_jobs` 内存缓存，删完 `GET /api/tools/onboarding/{job_id}` 仍能返回旧 job（819-830）。
- **建议**：registry 中按 `clone_path`/`artifact_path` 引用计数，只有最后一个引用者被删时才删目录；或让每次 job 用 `slug-commit-jobid` 独占目录。`remove` 同时清理内存 `_jobs` 中对应的 job 与磁盘 job 文件（仅当无其他工具引用该 `log_path`）。
- **验证**：同一仓库用假 manifest 注册两条同 `clone_path` 的工具 → 删除其一 → 另一条的 `clone_path/artifact_path` 仍存在且 `resolve_enabled` 仍可调用；`GET /api/tools/onboarding/{old_job}` 返回 404。

### D-12（P2）运行中 PATCH `team_enabled` 不生效，但 UI 明确提示「下一轮生效」
- **位置**：`sessions.py:708-740`（`update` 允许改 `team_enabled` 并持久化）；`sessions.py:1258`（`_run_live` 在启动时一次性读取 `state.team_enabled` 传给 controller）；`controller.py:471-491`（团队只在首位 Planner 之前运行一次，之后不再读该开关）；前端 `web/src/components/ChatPanel.tsx:798-802`（对 reasoning 和 team 统一提示“已保存，下一轮生效（运行中的会话将在下一次 LLM 调用使用新设置）”）、`824-829`。
- **问题**：`reasoning_effort` 确实实时写到 `state.llm_client`（`sessions.py:735-738`）；`team_enabled` 却只在运行开始时生效。用户在会话运行中打开「团队协作」，界面提示“下一轮生效”，实际整场都不会运行团队会诊（团队只在首轮前跑一次，本身也不存在“下一轮”）。
- **建议**：要么后端在 `update` 遇到运行中 `team_enabled` 变化时拒绝/提示（如 409 或返回 `effective:false`），要么前端对 team 开关在运行中禁用并写明「仅新建会话或下次重试/续跑时生效」；文案别复用 reasoning 的提示。
- **验证**：运行中 PATCH `team_enabled=true` 后等待 ≥2 轮 Planner，断言无 `team_start` 事件且 UI 文案与行为一致（或接口返回冲突提示）。

### D-13（P2）自定义会话的 `scope` 只在创建时校验入口 URL；证据/资产路径硬编码 `workspace/sessions/...`
- **位置**：`api.py:1052-1057`（`is_url_in_scope(entry, scope)` 只验证入口）；`sessions.py:1500-1522,1686-1713`（`evidence_ids`/`source` 写死 `workspace/sessions/{state.id}.json`）。
- **问题**：a) 用户可以传 `scope` 里含 `*` 之类不会被识别的条目或与目标无关的额外主机（`is_url_in_scope` 按字面集合匹配，不报错但也不起作用，属可用性）；b) 更实际的是硬编码证据路径在自定义 `data_dir` 下指向不存在的文件，报告/资产图谱里的证据引用点击即断（A.3 的改造点，但独立成 bug 便于排期）。
- **建议**：证据路径改为 `layout.session_meta_rel(sid)`；资产观测同时写入 `project_id`。
- **验证**：`data_dir=D:\x\data` 下建会话并提交 proof → 报告中的 `evidence_ids` 路径在 `D:\x\data` 下存在。

### D-14（P2）`retry` 不校验会话状态，可对运行中会话重复拉起；且部分异常未映射为 4xx
- **位置**：`sessions.py:673-705`（`retry` 只 `get` 再 `create`，不检查 `state.status`）；`api.py:1355-1361`（只 catch `KeyError`）；对比 `fork`（1335-1345）catch 了 `ValueError`。
- **问题**：对 `running` 会话点「重试」（或并发调用）会立刻新建第二条同配置会话并并行执行，两条都写各自文件但共享 attacker workspace（A.1）与全局资产库；对已删任务（preset 任务 manifest 被移除）重试时 `create → load_task` 抛 `ManifestError` 直接 500；`fork` 同理（`api.py:1340` 只 catch KeyError/ValueError，未 catch `ManifestError`）。
- **建议**：`retry` 对非终态返回 409（`ValueError("session is still active")` 或专用异常）；API 层把 `ManifestError` 映射为 404/409；`retry` 复制 follow-up 会话时保留 `instructions`/`pending` 里的新指令（见 D-15）。
- **验证**：运行中 `POST /api/sessions/{id}/retry` → 409；删除 `tasks/P01` 后 retry 返回 404 而非 500。

### D-15（P2）follow-up / fork 会话的「新指令」在 retry 时丢失
- **位置**：`sessions.py:1010-1069`（`_create_follow_up`：自定义任务只复制 `task_manifest` 并换 id，**不更新** `title/description/objective`；新内容只放在 `messages` 与 `pending_operator`）；`sessions.py:1043-1048`（`request_meta["instructions"] = state.instructions`，即**原始**指令）；`sessions.py:673-705`（`retry` 不复制 `messages`/`pending_operator`）。
- **问题**：follow-up 会话运行中指令是通过 KB `operator_message` fact 进入 Planner 的（`controller.py:189-223`）；一旦对 follow-up 会话执行 `retry`，这些 operator 消息不在新会话里，`request_meta.instructions` 还是最初那条，于是重试跑的是老任务。`fork` 的自定义会话同理（fork 时把新内容写进了 `task.description/objective` 所以能跑，但 `_create_follow_up` 不这么做）。
- **建议**：`_create_follow_up` 对 custom 任务像 `fork` 一样把新内容写入 `objective/description`（或 `request_meta["instructions"]=content`），并把 `instructions` 一并落进 `task_manifest`；`retry` 时复制 `messages` 与 `pending_operator` 或至少把最后一条用户指令作为 `instructions` 传入。
- **验证**：custom 会话完成后发 follow-up「检查 /admin」→ 等待完成 → retry 新会话 → fake LLM 捕获的 Planner 上下文应包含「检查 /admin」。

### D-16（P2）`delete_project` 不清理项目报告；`project_report` 把已归档/已删项目的会话全量聚合；报告写入无项目维度
- **位置**：`sessions.py:1565-1585`（`project_report` 聚合 `project_id` 相同的全部内存会话并 `save_report(..., f"project-{project_id}")`）；`reporting.py:651-659`（固定写 `reports/`）；`projects.py:221-230`。
- **问题**：报告按 `session_id`/`project-<pid>` 平铺，项目删除后 `reports/project-<pid>.*` 残留；`project_graph`/`project_report` 基于内存 `all_states()`，重启前创建的会话若 meta 读不出（jsonl 缺失/损坏）会静默少算。
- **建议**：与 A.3 一起把报告放进项目目录；`delete_project` 同步处理报告；`project_report` 统计以 `SessionStore` 全量扫描为准而非仅内存。
- **验证**：建项目 → 生成报告 → 删项目 → `data_dir/reports` 中不再有 `project-<pid>*`。

### D-17（P3）Windows 文件名校验不完整（id 允许 `:`、保留设备名、结尾点/空格）
- **位置**：`session_store.py:19-25`（`_safe_id` 只拦 `/ \ ..`）；`projects.py:97-100`（同）。
- **问题**：服务端生成的 id 安全，但 `ProjectStore._path`/`_safe_id` 的接受面比 Windows 合法文件名宽：`proj:1`、`CON`、`aux.` 等要么打开失败变成 404/500，要么被 Windows 规范化成别的路径。当前 API 只会把非法 id 映射成 404/ProjectError，属防御性缺口，但迁移到按项目目录后需要统一校验。
- **建议**：两处共用 `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$` 且拒绝 Windows 保留名（大小写不敏感、去扩展名比较）。
- **验证**：`GET /api/projects/CON`、`proj:1`、`proj.` 都返回 404（而非 500）；`GET /api/projects/proj-<valid>` 正常。

### D-18（P3）FastAPI 应用版本硬编码 `0.1.0`，与包版本 `0.6.0` 不一致
- **位置**：`api.py:1141-1145`（`FastAPI(title=..., version="0.1.0")`）；`__init__.py:3`（`__version__ = "0.6.0"`）；`/api/settings` 返回的是 `api_version=0.6.0`（`api.py:650`）。
- **问题**：`/openapi.json` 的 `info.version` 与 `/api/settings.api_version` 打架，CI/客户端按 OpenAPI 判定版本会误判。
- **建议**：`FastAPI(version=__version__)`（`__version__` 已在 `api.py:76` 导入）。
- **验证**：`GET /openapi.json` 的 `info.version == 0.6.0`。

### D-19（P3）`_on_event` 每个事件全量重算 `tool_calls`，长会话 O(n²)
- **位置**：`sessions.py:1139-1141`（`state.tool_calls = sum(1 for item in state.events if item.event == "tool_call")`），而 `state.events.append(event)` 在同一处（1108）。
- **建议**：`event.event == "tool_call"` 时 `state.tool_calls += 1`；`run_end` 时用 payload/报告覆盖（`_run` 还会用 `report.tool_calls` 覆盖，`sessions.py:1157`）。
- **验证**：1000 个事件的单元测试耗时线性；计数与旧实现一致。

### D-20（P3）`/api/tools` 的 `submit_proof` 健康检查用全局 `TASKS_DIR`，不跟 manager 的 `tasks_dir`
- **位置**：`api.py:702-705`（`manifest_ready = (TASKS_DIR / "manifest.json").is_file()`）；`api.py:787,818`（`_assets` 也硬编码 `load_tasks()` 与 `192.168.132.11`/DVWA/`P12`，虽然当前未被路由引用）。
- **建议**：`_tools(manager)` 用 `manager.tasks_dir`；`_assets` 要么删除要么参数化。**验证**：自定义 `tasks_dir` 的 manager 下 `GET /api/tools` 的 `submit_proof.health` 与目录实际一致。

### D-21（P3）`retry_job` 不校验状态；`start_onboarding` 对同仓库并发无去重
- **位置**：`tool_onboarding.py:855-857`（无条件 `start_onboarding(job.repo_url)`）、`832-853`、`1008-1033`。
- **问题**：对 `running` 的 job 重试会再起一个线程克隆同一 `repos/<slug>-<commit>`；两线程可能同时 `git clone` 到同一目录（1263 `if not target.is_dir()` 在克隆完成前为假），导致一个失败或目录损坏。`retry_job` 对已完成 job 也会新建 job（语义上应是“重跑/重接入”，需文档说明）。
- **建议**：`_clone` 用临时目录 + `os.replace` 原子落位；`start_onboarding` 对同 `repo_url` 且存在活跃 job 时直接返回该 job 或 409。
- **验证**：并发两次 `POST /api/tools/from-github` 同仓库 → 只产生一个有效 clone 目录，两个 job 至少一个给出明确“已有活跃任务”状态。

### D-22（P3）`_on_event` / `_broadcast` 在 loop 关闭后中断剩余订阅者；`_persist_session` 静默吞异常
- **位置**：`sessions.py:1095-1104`（`call_soon_threadsafe` 的 `RuntimeError` 直接 `return`，后续 queue 不再投递）；`sessions.py:408-412`。
- **建议**：`continue` 而非 `return`；`_persist_session` 记录一次错误到 `state.error`/日志而不是完全静默。
- **验证**：关闭 loop 后调用 `_broadcast` 不抛且不影响其他队列；模拟磁盘错误时错误可见。

> 说明：D-01~D-03 为 P1；D-04~D-16 为 P2；D-17~D-22 为 P3（共 22 条）。C.3 中另列 3 个 P1 级权限强制点（recon 绕过审批、`run_shell` 无 scope、外部插件 scope 仅正则），它们与 B/C 的设计绑定，不重复编入 D 列表。

---

## E. 0.6.1 必须做 / 可延后清单

### 必须做（阻断发布）

1. **权限模式落地（C）**：新增 `permission_mode` 字段（`CreateSessionRequest`/`SessionState`/`_session_meta`/`_state_from_meta`/`snapshot`/`/api/settings.default_permission_mode`）；`qa` 分支不创建 ToolRegistry、不跑 controller；`sandbox` 剔除 `run_shell`（或强制审批）并接入有效工具函数；`full` 保持 RoE/scope。
2. **修复 3 个权限洞**：Planner 外部工具越权（D-02）；`_run_recon` 绕过审批（C.3-1）；外部插件 scope 只查 URL 正则（C.3-3）。`run_shell` 无 scope 在 `sandbox` 用禁用解决、在 `full` 明示。
3. **数据目录唯一来源（A.3-1）**：`layout.py` + `SessionManager(data_dir=…)` + 干掉硬编码 `workspace/sessions/...` 证据路径；`_log_files/_trace_records/_find_log/_read_failures` 跟随当前数据目录与 `manager.log_dir`（D-03）。
4. **跨会话工具 workspace 隔离**（A.3-9）：每个 live 会话独立 `workspace_dir`，不再全部指向 `ATTACKER_WORKSPACE`。
5. **安全收口（D-01）**：CORS 收紧到本机源 + 写请求 Origin 校验（token 可作加分项）。
6. **删除项目语义（D-08）**：后端删除时迁移/清理会话（或软删目录），前端 `getProject` 404 回退 `/sessions/:id`，文案与行为一致。
7. **审批重启语义（D-07）**：载入时 pending → `expired`；非运行中会话拒绝审批（409）。
8. **会话 meta 写入串行化（D-05）**：`persist_seq` 或全程持锁，禁止旧快照覆盖新快照。
9. **`run_end` 与最终消息顺序（D-06）**：finalize 前置于广播，或补发事件 + 前端二次刷新。
10. **预算口径统一（D-04）**：设置页与运行读同一个 yaml；团队/压缩调用前检查预算（D-10 的门控部分）。
11. **工具分类最小实现（B.3）**：`kind` 字段 + `groups/unsupported`；UI 明确 MCP/技能未实现，不提供任何启用入口。
12. **补测试**：上述每项都加测试（见各小节验收项与 F）。

### 可延后（0.6.1 不做或只记录）

- 按项目目录的**全量自动迁移**（先做双读+懒迁移+显式迁移命令+导出；全量迁移可等 0.6.2 用户数据稳定后）。
- `assets.sqlite3` 加 `project_id` 列与按项目筛选、知识库按项目过滤（先全局混用 + 文档说明）。
- 压缩阈值调参之外的上下文策略（例如按预算动态截断 KB、团队简报截断）。
- MCP 客户端、技能加载器/技能市场（B.3 明确延后）。
- `run_shell` 的容器级 egress 白名单/网络策略（沙箱先用禁用 + 审批兜底）。
- 外部工具多工具/多入口模型、args schema 自动发现、引用计数删除（D-11 先按 job 独占目录的简单修法）。
- D-12 UI 文案、D-14 retry 状态码、D-15 follow-up 指令保留（若时间紧 D-14/D-15 可 0.6.1 后，但 D-15 丢指令建议顺手修）。
- D-16 报告归档、D-17 id 校验增强、D-18 版本号、D-19 O(n²)、D-20 全局 TASKS_DIR、D-21 并发接入去重、D-22 广播/吞异常。
- 多进程同时使用同一 `data_dir` 的支持（先加启动锁禁止双开）。

---

## F. 测试缺口（对应 191 个通过的测试为什么没发现上述问题）

1. `tests/test_s16_session_management.py:72-80`、`tests/test_s16_storage_tools.py:57-64`：所有测试的 `SessionManager` 只传 `log_dir`，`data_dir` 落到 `log_dir.parent/"workspace"`，**从未断言** manager 的 settings/projects/sessions 写入 `storage_paths.DATA_DIR`；`test_storage_api_get_put_restore_and_env_override`（159-169）只 monkeypatch 了 `storage_paths` 模块属性，没有经过 manager 读写，掩盖了 A.1 的双根问题。
2. 没有测试「recon + `require_confirmation=true`」：s15 的审批测试（`test_s15_approvals_recon_graph.py`）未覆盖 `_run_recon` 绕过。
3. 没有测试 Planner 对外部工具的允许集合校验（`_validate_spec_tools` 只用 fake LLM 产出合法工具）。
4. 没有测试停用内置工具后再跑 preset live 任务（D-09）。
5. 没有测试预算很小时团队/压缩的调用次数与 token 上界（`test_s16_reasoning_team.py` 只验证团队成功/降级/预算被计账）。
6. 没有测试删除项目后会话可访问性（D-08）、重启后遗留审批（D-07）、并发 meta 写（D-05）、`run_end` 与最终消息的顺序（D-06）。
7. 没有测试同一仓库二次接入后删除其中一条（D-11）。
8. 没有测试数据目录切换后的 `/api/records`、`/api/failures`、`/api/replay`（D-03），也没有测试 `settings.budgets` 与实际运行配置来自同一文件（D-04）。
9. 没有 SSE 断线重连（`Last-Event-ID` 正好等于最后事件且会话已终态时空流）测试。

---

*报告完。审计期间未修改任何源码或测试文件；本次仅新增本报告。*
