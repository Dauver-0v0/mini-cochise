# Mini Cochise Web

[前端使用说明](USAGE.md)

独立 React + TypeScript + Vite 前端。S11 起连接 FastAPI 后端；S12 的六个
入口使用真实后端数据，不在前端硬编码假结果。

## Run

```powershell
Set-Location "F:\homework\大语言模型\mini-cochise\web"
npm install
npm run dev
```

Build:

```powershell
npm run build
npm run preview
```

## S11 Run

Terminal 1:

```powershell
Set-Location "F:\homework\大语言模型\mini-cochise"
uv run python -m mini_cochise.cli serve --host 127.0.0.1 --port 8000
```

Terminal 2:

```powershell
Set-Location "F:\homework\大语言模型\mini-cochise\web"
npm run dev
```

「启动会话」沿用 `POST /api/sessions`，并打开返回的 `/session/{id}`。
工作台保留「模拟 / 实时」选择；后端离线时界面初始值为「模拟」。
填写「目标地址」后，按钮变为「启动检测」，请求携带 `target_url` 与
`instructions` 创建自定义 live 任务；留空时仍启动 P01 演示。

## 工作台

- 桌面端使用侧栏；窄屏在顶栏通过「菜单」展开导航。
- 「资产台账」和「运行档案」中的历史记录、失败记录、知识仓库在主区显示。视图通过 `?view=...` 标识，支持刷新和浏览器前进、后退。
- 「工具管理」和「设置」保留原有抽屉，支持按 Escape 关闭并恢复焦点。
- 主配色为黑、白、橙，工作台示意图为本地 SVG，不依赖游戏素材或在线字体。

## S12 Real Data

- `AUTO TOOLS`: `/api/tools`
- `ASSET GRID`: `/api/assets`
- `FIELD RECORDS`: `/api/records` plus `/api/records/export`
- `FAILURE VAULT`: `/api/failures` plus `/api/replay/{run_id}`
- `INTEL REPOSITORY`: `/api/knowledge?q=...`
- `SETTINGS`: `/api/settings` and `PUT /api/settings`

Views and drawers have loading, error, and empty states. Settings persist through
`logs/ui_settings.json`; the API Key is exposed only as a configured/unconfigured
boolean.

## S12A

- `ASSET GRID` selects an asset, shows scope/evidence/observations/findings, and
  loads `/api/assets/{id}/graph` for the evidence-backed relation map.
- `AUTO TOOLS` exposes `+ ADD FROM GITHUB`, progress stages, onboarding logs,
  external manifests, capability tags, the enable action and retry onboarding
  after a failed job.

## 工作台截图

- `screenshots/clean-console-home-1366x768.png`
- `screenshots/clean-console-records-1366x768.png`
- `screenshots/clean-console-session-1366x768.png`
- `screenshots/clean-console-home-390x844.png`
- `screenshots/clean-console-mobile-nav-390x844.png`

截图使用本地只读示例数据。

## 旧版本截图

- `screenshots/hub-1920x1080.png`
- `screenshots/hub-1366x768.png`
- `screenshots/hub-mobile-390x844.png`
- `screenshots/drawer-auto-tools.png`
