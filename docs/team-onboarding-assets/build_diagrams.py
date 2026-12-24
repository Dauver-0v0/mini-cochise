from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parent
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"
FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"

BG = "#08111f"
PANEL = "#0f1d30"
PANEL2 = "#12253d"
TEXT = "#e6f0fb"
MUTED = "#96a9c0"
CYAN = "#38bdf8"
BLUE = "#60a5fa"
PURPLE = "#a78bfa"
GREEN = "#34d399"
AMBER = "#fbbf24"
PINK = "#fb7185"
BORDER = "#29415f"


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONT_BOLD if bold else FONT_REG, size)


def rr(draw: ImageDraw.ImageDraw, box, fill=PANEL, outline=BORDER, radius=24, width=3):
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)


def text(draw, xy, value, size=28, fill=TEXT, bold=False, anchor="la", spacing=8):
    draw.multiline_text(xy, value, font=font(size, bold), fill=fill, anchor=anchor, spacing=spacing)


def center(draw, box, value, size=28, fill=TEXT, bold=False, spacing=8):
    x0, y0, x1, y1 = box
    draw.multiline_text(((x0 + x1) / 2, (y0 + y1) / 2), value, font=font(size, bold), fill=fill, anchor="mm", align="center", spacing=spacing)


def arrow(draw, start, end, color=CYAN, width=6, head=18):
    import math
    x0, y0 = start
    x1, y1 = end
    draw.line((x0, y0, x1, y1), fill=color, width=width)
    angle = math.atan2(y1 - y0, x1 - x0)
    for sign in (-1, 1):
        a = angle + math.pi + sign * math.radians(28)
        draw.line((x1, y1, x1 + head * math.cos(a), y1 + head * math.sin(a)), fill=color, width=width)


def label(draw, xy, value, color=CYAN, size=22, anchor="mm"):
    draw.multiline_text(xy, value, font=font(size, True), fill=color, anchor=anchor, align="center")


def architecture():
    img = Image.new("RGB", (1800, 1140), BG)
    d = ImageDraw.Draw(img)
    text(d, (70, 38), "Mini Cochise 0.6.3 系统架构", 54, TEXT, True)
    text(d, (72, 108), "从浏览器到工具执行：一张图看清 6 个层次", 26, MUTED)

    rr(d, (70, 155, 1730, 245), "#10233a", CYAN)
    text(d, (100, 172), "① 浏览器：React 单页应用", 32, CYAN, True)
    text(d, (100, 212), "主页 · 项目/会话工作区 · 报告 · 工具与扩展 · 资产台账 · 历史记录 · 设置", 23, TEXT)

    arrow(d, (900, 245), (900, 298))
    label(d, (1010, 272), "HTTP 请求 + SSE 实时事件", CYAN, 21)

    rr(d, (70, 298, 1730, 470), PANEL, BORDER)
    text(d, (100, 316), "② FastAPI 后端：接口与会话管理", 32, TEXT, True)
    text(d, (100, 363), "会话生命周期 · 项目 / 资产 / 报告 API · 审批调度 · 权限与 RoE · 密钥脱敏", 23, MUTED)
    for i, v in enumerate(["REST API", "SSE 事件流", "每会话线程", "预算 / 计费"]):
        x = 100 + i * 400
        rr(d, (x, 405, x + 370, 448), PANEL2, "#244364", radius=12, width=2)
        center(d, (x, 405, x + 370, 448), v, 21, TEXT)

    arrow(d, (490, 470), (490, 520))
    arrow(d, (1340, 470), (1340, 520))

    rr(d, (70, 520, 900, 790), PANEL, PURPLE)
    text(d, (100, 538), "③ Agent 控制循环", 32, PURPLE, True)
    for i, (name, sub) in enumerate([("Planner 规划器", "拆解目标 / 决定下一步"), ("Executor 执行器", "选工具 / 读结果"), ("Verifier 验证器", "检查 proof / 结束")]):
        x = 100 + i * 260
        rr(d, (x, 590, x + 235, 692), PANEL2, "#4a3d77", radius=16, width=2)
        center(d, (x, 590, x + 235, 640), name, 22, TEXT, True)
        center(d, (x, 640, x + 235, 688), sub, 17, MUTED)
        if i < 2:
            arrow(d, (x + 235, 642), (x + 258, 642), PURPLE, 4, 10)
    text(d, (100, 708), "Compressor 上下文压缩 · KnowledgeBase 事实/尝试 · 事件 JSONL 日志", 21, MUTED)
    text(d, (100, 744), "模型只“提议”下一步，不直接触碰目标系统", 21, AMBER)

    rr(d, (980, 520, 1730, 790), PANEL, CYAN)
    text(d, (1010, 538), "④ ToolRegistry 工具箱", 32, CYAN, True)
    rows = [
        ("内置工具", "run_shell · read_file · http_request · submit_proof"),
        ("GitHub 插件", "接入公开仓库并适配为可调用工具"),
        ("MCP 服务器", "stdio（容器 / 宿主机）· Streamable HTTP"),
    ]
    for i, (name, sub) in enumerate(rows):
        y = 590 + i * 58
        rr(d, (1010, y, 1700, y + 46), PANEL2, "#244364", radius=12, width=2)
        text(d, (1025, y + 8), name, 21, CYAN, True)
        text(d, (1225, y + 10), sub, 19, TEXT)

    d.line((900, 650, 980, 650), fill=CYAN, width=6)
    arrow(d, (900, 650), (980, 650), CYAN, 6, 14)
    arrow(d, (980, 700), (900, 700), GREEN, 4, 12)
    label(d, (940, 678), "调用 / 返回", GREEN, 17)

    arrow(d, (490, 790), (490, 850), AMBER)
    label(d, (610, 820), "通过 ToolRegistry 执行", AMBER, 20)
    arrow(d, (1340, 790), (1340, 850), BLUE)
    label(d, (1340, 820), "结果写入", BLUE, 20)

    rr(d, (70, 850, 900, 1055), PANEL, AMBER)
    text(d, (100, 866), "⑤ Docker 运行面（默认每会话隔离）", 29, AMBER, True)
    text(d, (100, 912), "attacker 容器 + 会话 workspace；internal 网络 + scope 限定的 egress 代理", 21, TEXT)
    text(d, (100, 948), "stdio MCP 服务器默认在该会话容器内运行；容器外默认只监听 127.0.0.1", 20, MUTED)

    rr(d, (980, 850, 1730, 1055), PANEL, GREEN)
    text(d, (1010, 866), "⑥ 持久化与可追溯", 29, GREEN, True)
    text(d, (1010, 912), "项目/会话 JSON · 事件 JSONL · 资产 SQLite · 报告 / 人工复核", 21, TEXT)
    text(d, (1010, 948), "MCP 审计 JSONL / 大输出 artifact · 模型与 MCP 密钥存储（不回显）", 20, MUTED)

    text(d, (70, 1088), "一句话：页面负责展示与下指令；真正干活的是后端 Agent 循环和 Docker 里的工具，每一步都留下事件与证据。", 25, TEXT, True)
    img.save(OUT / "07-architecture.png")


def workflow():
    img = Image.new("RGB", (1800, 1040), BG)
    d = ImageDraw.Draw(img)
    text(d, (70, 38), "一次任务的完整旅程", 54, TEXT, True)
    text(d, (72, 108), "从“新建项目”到“人工复核”的 9 个站点", 26, MUTED)

    steps = [
        ("1", "新建项目", "填目标、scope、指令与审批策略\n决定“能去哪、能做什么”", CYAN),
        ("2", "新建会话", "选权限三档 / 推理等级 / 技能 / 团队\n权限创建后固定", PURPLE),
        ("3", "规划", "Planner 拆解目标\n决定下一步调用哪个工具", BLUE),
        ("4", "调用工具", "Executor 发起工具请求\n模型只提议，工具才执行", CYAN),
        ("5", "人工审批", "沙箱下高风险工具弹审批卡\n允许 / 驳回，并留下记录", AMBER),
        ("6", "执行与回传", "ToolRegistry 在 scope 与容器边界内执行\n返回结果或错误", GREEN),
        ("7", "资产与证据", "输出被抽取为资产、端点、发现\n每条结论带证据 ID", PINK),
        ("8", "生成报告", "事件 + 资产 → 可下载的 Markdown\n摘要、发现与时间线脱敏", CYAN),
        ("9", "人工复核", "确认 / 误报 / 需复测 + 备注 + 标签\n复核独立保存并回写报告", GREEN),
    ]
    coords = {}
    pos = [
        (70, 170), (660, 170), (1250, 170),
        (1250, 450), (660, 450), (70, 450),
        (70, 730), (660, 730), (1250, 730),
    ]
    w, h = 480, 190
    for idx, ((num, title, desc, color), (x, y)) in enumerate(zip(steps, pos)):
        rr(d, (x, y, x + w, y + h), PANEL, color, radius=24, width=3)
        d.ellipse((x + 22, y + 22, x + 78, y + 78), fill=color)
        center(d, (x + 22, y + 22, x + 78, y + 78), num, 28, "#07111d", True)
        text(d, (x + 96, y + 23), title, 30, TEXT, True)
        text(d, (x + 24, y + 100), desc, 21, MUTED, spacing=7)
        coords[num] = (x, y)

    # horizontal arrows per row
    arrow(d, (550, 265), (655, 265), CYAN, 5, 15)
    arrow(d, (1140, 265), (1245, 265), CYAN, 5, 15)
    arrow(d, (1735, 360), (1735, 450), CYAN, 5, 15)
    arrow(d, (1250, 545), (1145, 545), CYAN, 5, 15)
    arrow(d, (660, 545), (555, 545), CYAN, 5, 15)
    arrow(d, (65, 640), (65, 730), CYAN, 5, 15)
    arrow(d, (550, 825), (655, 825), CYAN, 5, 15)
    arrow(d, (1140, 825), (1245, 825), CYAN, 5, 15)

    rr(d, (70, 948, 1730, 1018), "#10233a", "#244364", radius=16, width=2)
    text(d, (95, 960), "类比：像做实验——写实验方案（项目）→ 指派实验员（会话）→ 列步骤（规划）→ 动手（执行）→ 记录数据（证据）→ 写报告（报告）→ 导师复核（复核）。", 22, TEXT)
    img.save(OUT / "09-workflow.png")


def permission_matrix():
    img = Image.new("RGB", (1800, 1040), BG)
    d = ImageDraw.Draw(img)
    text(d, (70, 38), "权限三档 & MCP 工具审批", 54, TEXT, True)
    text(d, (72, 108), "记住：完全权限 ≠ 无限制；仅问答 ≠ 模型不思考；审批 = 人在环上，不是失败。", 25, MUTED)

    cols = [
        (70, "仅问答", "qa · Read-only Q&A", PURPLE, [
            "可：读取项目、历史会话、报告、资产记录",
            "不可：调用工具、访问目标",
            "不可：运行规划器 / 执行器 / 团队",
            "适合：总结发现、梳理证据、报告问答",
        ]),
        (640, "沙箱（默认）", "sandbox", CYAN, [
            "可：在项目 scope 内执行已启用工具",
            "注意：高风险工具、外部插件、按策略的 MCP 需审批",
            "限制：权限创建后不可修改",
            "适合：现场 demo、日常检测、初次使用",
        ]),
        (1210, "完全权限", "full · Full access", AMBER, [
            "可：自动执行已启用工具，跳过逐次审批",
            "注意：仍受 scope、工具白名单、容器隔离约束",
            "范围：使用的模型与工具集合受项目配置约束",
            "适合：已获授权、熟悉流程后的批量任务",
        ]),
    ]
    for x, title, sub, color, items in cols:
        rr(d, (x, 165, x + 520, 510), PANEL, color, radius=24, width=3)
        text(d, (x + 28, 184), title, 36, color, True)
        text(d, (x + 30, 235), sub, 21, MUTED)
        for i, item in enumerate(items):
            yy = 292 + i * 50
            text(d, (x + 30, yy), item, 21, TEXT)

    rr(d, (70, 548, 1730, 966), PANEL, BORDER, radius=24, width=3)
    text(d, (100, 566), "MCP 工具在沙箱模式下的审批矩阵（两个维度）", 30, CYAN, True)
    text(d, (100, 610), "风险等级（工具是什么） × 审批策略（怎么管它）", 22, MUTED)

    # table geometry
    x0 = 100
    col_x = [350, 740, 1130]
    col_w = 370
    row_y = [678, 766, 854]
    headers = ["风险：read 只读", "风险：active 主动", "风险：exploit 利用"]
    for i, htxt in enumerate(headers):
        center(d, (col_x[i], row_y[0] - 44, col_x[i] + col_w, row_y[0] - 6), htxt, 22, TEXT, True)
    rows = ["inherit 继承风险", "always 总是审批", "never 从不审批"]
    table = [
        [("直接允许", GREEN), ("需审批", AMBER), ("需审批", AMBER)],
        [("需审批", AMBER), ("需审批", AMBER), ("需审批", AMBER)],
        [("直接允许", GREEN), ("直接允许", GREEN), ("直接允许", GREEN)],
    ]
    for r, rname in enumerate(rows):
        y = row_y[r]
        rr(d, (x0, y, x0 + 220, y + 64), PANEL2, "#244364", radius=12, width=2)
        center(d, (x0, y, x0 + 220, y + 64), rname, 21, TEXT, True)
        for c in range(3):
            value, color = table[r][c]
            rr(d, (col_x[c], y, col_x[c] + col_w - 20, y + 64), PANEL2, color, radius=12, width=2)
            center(d, (col_x[c], y, col_x[c] + col_w - 20, y + 64), value, 23, color, True)
    text(d, (100, 922), "注：never 仍受 scope / 白名单 / 容器边界约束；无映射或服务异常时保守地要求审批；完全权限跳过审批。", 20, MUTED)
    img.save(OUT / "10-permission-matrix.png")


def annotate_screenshots():
    from PIL import ImageDraw as ID

    # Coordinates below target the 0.6.3 UX-pass screenshots captured at
    # 1920x1080 (new session / approval) and 1920x1200 (report).
    # 02-new-session-permissions: highlight three permission cards
    p = OUT / "02-new-session-permissions.png"
    img = Image.open(p).convert("RGBA")
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ID.Draw(overlay)
    d.rounded_rectangle((486, 690, 1434, 1052), radius=20, outline=(56, 189, 248, 255), width=6)
    img = Image.alpha_composite(img, overlay).convert("RGB")
    img.save(OUT / "02-new-session-permissions-annotated.png")

    # 04-approval-card: highlight approval card
    p = OUT / "04-approval-card.png"
    img = Image.open(p).convert("RGBA")
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ID.Draw(overlay)
    d.rounded_rectangle((1066, 501, 1868, 664), radius=20, outline=(251, 191, 36, 255), width=6)
    img = Image.alpha_composite(img, overlay).convert("RGB")
    img.save(OUT / "04-approval-card-annotated.png")

    # 06-report-review: highlight summary and review panel
    p = OUT / "06-report-review.png"
    img = Image.open(p).convert("RGBA")
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ID.Draw(overlay)
    d.rounded_rectangle((343, 286, 1344, 1154), radius=20, outline=(56, 189, 248, 255), width=6)
    d.rounded_rectangle((1346, 286, 1894, 996), radius=20, outline=(52, 211, 153, 255), width=6)
    img = Image.alpha_composite(img, overlay).convert("RGB")
    img.save(OUT / "06-report-review-annotated.png")


def cover():
    W, H = 1600, 760
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    # subtle gradient bands
    for y in range(H):
        t = y / H
        r = int(8 + 10 * t)
        g = int(17 + 22 * t)
        b = int(31 + 34 * t)
        d.line((0, y, W, y), fill=(min(r, 255), min(g, 255), min(b, 255)))
    # decorative network nodes
    nodes = [(1260, 150), (1450, 250), (1320, 360), (1490, 500), (1170, 540), (1400, 650), (1080, 300)]
    for i, a in enumerate(nodes):
        for b in nodes[i + 1:]:
            if (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 < 230 ** 2:
                d.line((a[0], a[1], b[0], b[1]), fill="#1d4b6e", width=2)
    for x, y in nodes:
        d.ellipse((x - 9, y - 9, x + 9, y + 9), fill=CYAN)
        d.ellipse((x - 22, y - 22, x + 22, y + 22), outline="#1e5b7d", width=2)
    d.rounded_rectangle((76, 92, 1020, 162), radius=35, fill="#0d2338", outline="#1e5677", width=2)
    d.text((112, 108), "组员零基础入门 · 课程方向 B", font=font(28, True), fill=CYAN)
    d.text((76, 218), "MINI COCHISE", font=font(88, True), fill=TEXT)
    d.text((842, 238), "0.6.3", font=font(46, True), fill=CYAN)
    d.text((80, 350), "给组员的零基础入门与演示指南", font=font(52, True), fill=TEXT)
    d.text((84, 444), "从一个想法，到一台能真正干活、每一步都留下证据的 Agent 工作台", font=font(28), fill=MUTED)
    tags = ["大模型 Agent", "工具执行", "人工审批", "证据链", "现场 Demo"]
    x = 84
    for i, tag in enumerate(tags):
        w = 26 * len(tag) + 46
        color = [CYAN, PURPLE, AMBER, GREEN, PINK][i % 5]
        d.rounded_rectangle((x, 548, x + w, 604), radius=28, fill="#0f2439", outline=color, width=2)
        d.text((x + 23, 561), tag, font=font(24, True), fill=color)
        x += w + 16
    d.text((84, 680), "内部培训材料 · 2026-12 · 组名/成员：________________", font=font(22), fill=MUTED)
    img.save(OUT / "00-cover.png")


if __name__ == "__main__":
    cover()
    architecture()
    workflow()
    permission_matrix()
    annotate_screenshots()
    print("diagrams and annotations written to", OUT)
