from __future__ import annotations

import re
from pathlib import Path

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

ASSETS = Path(__file__).resolve().parent
DOCS = ASSETS.parent
MD = DOCS / "team-onboarding.md"
OUT = DOCS / "team-onboarding.docx"

NAVY = RGBColor(0x0B, 0x2B, 0x45)
BLUE = RGBColor(0x0B, 0x62, 0x8A)
TEAL = RGBColor(0x0F, 0x76, 0x6E)
GRAY = RGBColor(0x5B, 0x6B, 0x7F)
DARK = RGBColor(0x1F, 0x2A, 0x37)
CODE_COLOR = RGBColor(0x0B, 0x4F, 0x6C)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
FONT = "Microsoft YaHei"
EA_FONT = "微软雅黑"
CODE_FONT = "Consolas"


def set_rfonts(run_or_style, latin: str, east: str) -> None:
    rpr = run_or_style._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    rfonts.set(qn("w:ascii"), latin)
    rfonts.set(qn("w:hAnsi"), latin)
    rfonts.set(qn("w:eastAsia"), east)
    rfonts.set(qn("w:cs"), latin)


def set_run(run, size=10.5, bold=False, color=DARK, italic=False, font=FONT, east=EA_FONT, underline=False):
    run.font.name = font
    set_rfonts(run, font, east)
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.italic = italic
    run.font.color.rgb = color
    run.font.underline = underline


def shade(cell, fill: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    tc_pr.append(shd)


def cell_margins(cell, top=70, start=90, bottom=70, end=90) -> None:
    tc = cell._tc
    tc_pr = tc.get_or_add_tcPr()
    mar = OxmlElement("w:tcMar")
    for tag, value in (("top", top), ("start", start), ("bottom", bottom), ("end", end)):
        node = OxmlElement(f"w:{tag}")
        node.set(qn("w:w"), str(value))
        node.set(qn("w:type"), "dxa")
        mar.append(node)
    tc_pr.append(mar)


def table_borders(table, color="B9D3E6", size=4) -> None:
    tbl_pr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), str(size))
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), color)
        borders.append(el)
    tbl_pr.append(borders)


def no_borders(table) -> None:
    tbl_pr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "nil")
        borders.append(el)
    tbl_pr.append(borders)


def set_left_accent(cell, color: str, size=24) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    borders = OxmlElement("w:tcBorders")
    left = OxmlElement("w:left")
    left.set(qn("w:val"), "single")
    left.set(qn("w:sz"), str(size))
    left.set(qn("w:space"), "0")
    left.set(qn("w:color"), color)
    borders.append(left)
    tc_pr.append(borders)


def repeat_header(row) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    h = OxmlElement("w:tblHeader")
    h.set(qn("w:val"), "true")
    tr_pr.append(h)


def cant_split(row) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    h = OxmlElement("w:cantSplit")
    h.set(qn("w:val"), "true")
    tr_pr.append(h)


def add_bottom_border(paragraph, color="38BDF8", size=10) -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    p_bdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), str(size))
    bottom.set(qn("w:space"), "5")
    bottom.set(qn("w:color"), color)
    p_bdr.append(bottom)
    p_pr.append(p_bdr)


def add_field(paragraph, code: str) -> None:
    run = paragraph.add_run()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    run._r.append(begin)
    run = paragraph.add_run()
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = code
    run._r.append(instr)
    run = paragraph.add_run()
    sep = OxmlElement("w:fldChar")
    sep.set(qn("w:fldCharType"), "separate")
    run._r.append(sep)
    run = paragraph.add_run("1")
    set_run(run, 8.5, color=GRAY)
    run = paragraph.add_run()
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.append(end)


INLINE_RE = re.compile(r"(\*\*.+?\*\*|`[^`]*`)")


def add_inline(paragraph, text: str, size=10.5, color=DARK, bold_default=False) -> None:
    pos = 0
    for match in INLINE_RE.finditer(text):
        if match.start() > pos:
            run = paragraph.add_run(text[pos : match.start()])
            set_run(run, size, bold_default, color)
        token = match.group(0)
        if token.startswith("**") and token.endswith("**"):
            run = paragraph.add_run(token[2:-2])
            set_run(run, size, True, NAVY if color == DARK else color)
        elif token.startswith("`") and token.endswith("`"):
            run = paragraph.add_run(token[1:-1])
            set_run(run, max(size - 1.0, 8), False, CODE_COLOR, font=CODE_FONT, east=EA_FONT)
        pos = match.end()
    if pos < len(text):
        run = paragraph.add_run(text[pos:])
        set_run(run, size, bold_default, color)


def configure_styles(doc: Document) -> None:
    normal = doc.styles["Normal"]
    normal.font.name = FONT
    set_rfonts(normal, FONT, EA_FONT)
    normal.font.size = Pt(10.5)
    normal.font.color.rgb = DARK
    normal.paragraph_format.line_spacing = 1.3
    normal.paragraph_format.space_after = Pt(4.5)
    for name, size, color in (("Heading 1", 19, NAVY), ("Heading 2", 13.5, BLUE), ("Heading 3", 11.5, BLUE)):
        st = doc.styles[name]
        st.font.name = FONT
        set_rfonts(st, FONT, EA_FONT)
        st.font.size = Pt(size)
        st.font.bold = True
        st.font.color.rgb = color
        st.paragraph_format.keep_with_next = True


def setup_section(doc: Document) -> None:
    sec = doc.sections[0]
    sec.page_width = Cm(21.0)
    sec.page_height = Cm(29.7)
    sec.top_margin = Cm(1.8)
    sec.bottom_margin = Cm(1.6)
    sec.left_margin = Cm(1.9)
    sec.right_margin = Cm(1.9)
    sec.header_distance = Cm(0.9)
    sec.footer_distance = Cm(0.8)
    sec.different_first_page_header_footer = True

    hdr = sec.header.paragraphs[0]
    hdr.text = ""
    hdr.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    r = hdr.add_run("Mini Cochise 0.6.3  ·  组员零基础入门与演示指南")
    set_run(r, 8.5, color=GRAY)
    add_bottom_border(hdr, "D9E6F2", 4)

    ftr = sec.footer.paragraphs[0]
    ftr.text = ""
    ftr.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = ftr.add_run("Mini Cochise 0.6.3 · 内部培训材料　　第 ")
    set_run(r, 8.5, color=GRAY)
    add_field(ftr, "PAGE")
    r = ftr.add_run(" 页 / 共 ")
    set_run(r, 8.5, color=GRAY)
    add_field(ftr, "NUMPAGES")
    r = ftr.add_run(" 页")
    set_run(r, 8.5, color=GRAY)


def add_cover(doc: Document) -> None:
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(8)
    p.paragraph_format.space_after = Pt(12)
    p.add_run().add_picture(str(ASSETS / "00-cover.png"), width=Cm(16.6))

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(4)
    p.paragraph_format.space_after = Pt(4)
    r = p.add_run("给组员的零基础入门与演示指南")
    set_run(r, 20, True, NAVY)

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_after = Pt(16)
    r = p.add_run("Mini Cochise 0.6.3  ·  Agent 工作台")
    set_run(r, 11, False, BLUE)

    rows = [
        ("版本", "0.6.3"),
        ("日期", "2026 年 12 月"),
        ("组名 / 成员", "【请填写：组名、姓名、学号】"),
        ("适用对象", "第一次接触大模型 Agent、没有系统安全或 Docker 背景的组员"),
    ]
    t = doc.add_table(rows=0, cols=2)
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    no_borders(t)
    for k, v in rows:
        cells = t.add_row().cells
        cells[0].width = Cm(3.0)
        cells[1].width = Cm(12.8)
        cell_margins(cells[0], 50, 80, 50, 80)
        cell_margins(cells[1], 50, 80, 50, 80)
        p0 = cells[0].paragraphs[0]
        p0.paragraph_format.space_after = Pt(2)
        add_inline(p0, k, 10, GRAY, True)
        p1 = cells[1].paragraphs[0]
        p1.paragraph_format.space_after = Pt(2)
        add_inline(p1, v, 10, DARK)

    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(14)
    add_inline(p, "阅读建议：先读「一分钟看懂」和 8 个关键词；要上台演示直接跳到第 7 节剧本；负责环境的同学重点看第 7、12 节。", 10, GRAY)


def add_toc(doc: Document, headings: list[str]) -> None:
    doc.add_page_break()
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(8)
    p.paragraph_format.space_after = Pt(4)
    r = p.add_run("目录")
    set_run(r, 24, True, NAVY)
    add_bottom_border(p, "38BDF8", 10)
    note = doc.add_paragraph()
    note.paragraph_format.space_after = Pt(12)
    add_inline(note, "按章节顺序阅读；在 Word 中可用「视图 → 导航窗格」按标题快速跳转。", 9.5, GRAY)
    for idx, title in enumerate(headings, 1):
        q = doc.add_paragraph()
        q.paragraph_format.left_indent = Cm(0.4)
        q.paragraph_format.space_after = Pt(5)
        q.paragraph_format.line_spacing = 1.2
        r = q.add_run(f"{idx:02d}")
        set_run(r, 10, True, BLUE)
        r = q.add_run("    ")
        set_run(r, 10, False, DARK)
        add_inline(q, title, 10.5, DARK)
    note2 = doc.add_paragraph()
    note2.paragraph_format.space_before = Pt(18)
    add_inline(note2, "文档版本：2026-12-21 · 与 Mini Cochise 0.6.3 当前工作区一致。", 9, GRAY)


def add_callout(doc: Document, lines: list[str]) -> None:
    t = doc.add_table(rows=1, cols=1)
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    no_borders(t)
    tr_pr = t.rows[0]._tr.get_or_add_trPr()
    tr_pr.append(OxmlElement("w:cantSplit"))
    cell = t.rows[0].cells[0]
    cell.width = Cm(16.6)
    shade(cell, "EAF7FD")
    set_left_accent(cell, "38BDF8", 28)
    cell_margins(cell, 110, 150, 110, 140)
    first = True
    for line in lines:
        p = cell.paragraphs[0] if first else cell.add_paragraph()
        first = False
        p.paragraph_format.space_after = Pt(2)
        p.paragraph_format.line_spacing = 1.3
        add_inline(p, line, 10, DARK)
    doc.add_paragraph().paragraph_format.space_after = Pt(2)


def add_code_block(doc: Document, lines: list[str]) -> None:
    t = doc.add_table(rows=1, cols=1)
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    no_borders(t)
    cell = t.rows[0].cells[0]
    cell.width = Cm(16.6)
    shade(cell, "F3F7FB")
    set_left_accent(cell, "60A5FA", 22)
    cell_margins(cell, 90, 130, 90, 120)
    first = True
    for line in lines:
        p = cell.paragraphs[0] if first else cell.add_paragraph()
        first = False
        p.paragraph_format.space_after = Pt(0)
        p.paragraph_format.line_spacing = 1.12
        run = p.add_run(line if line else " ")
        set_run(run, 8.6, False, RGBColor(0x0F, 0x2A, 0x44), font=CODE_FONT, east=EA_FONT)
    doc.add_paragraph().paragraph_format.space_after = Pt(2)


def table_widths(header: list[str]) -> list[float]:
    key = header[0] if header else ""
    if len(header) == 4 and "关键词" in key:
        return [3.0, 4.0, 4.8, 4.8]
    if len(header) == 4 and "页面" == key:
        return [2.8, 3.5, 5.4, 4.9]
    if len(header) == 5 and "时间" in key:
        return [1.6, 4.5, 4.0, 3.7, 2.8]
    if len(header) == 4 and "角色" in key:
        return [2.8, 7.0, 3.8, 3.0]
    if len(header) == 3 and "术语" in key:
        return [3.4, 4.4, 8.8]
    if len(header) == 3 and "材料" in key:
        return [3.8, 5.6, 7.2]
    if len(header) == 4 and ("页面" in key or "时间" in key):
        return [3.0, 4.4, 4.8, 4.4]
    n = len(header)
    return [16.6 / n] * n


def add_table(doc: Document, raw_lines: list[str]) -> None:
    rows = []
    for line in raw_lines:
        s = line.strip()
        if not s.startswith("|"):
            continue
        parts = [p.strip() for p in s.strip("|").split("|")]
        rows.append(parts)
    if len(rows) < 2:
        return
    header = rows[0]
    body = rows[2:]
    widths = table_widths(header)
    ncols = len(header)
    t = doc.add_table(rows=1, cols=ncols)
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    t.autofit = False
    table_borders(t, "B9D3E6", 4)
    hdr = t.rows[0]
    repeat_header(hdr)
    cant_split(hdr)
    for j, text in enumerate(header):
        cell = hdr.cells[j]
        cell.width = Cm(widths[j])
        shade(cell, "0F3A5F")
        cell_margins(cell, 75, 75, 75, 75)
        p = cell.paragraphs[0]
        p.paragraph_format.space_after = Pt(0)
        p.paragraph_format.line_spacing = 1.15
        add_inline(p, text, 9.2, WHITE, True)
    for i, row in enumerate(body):
        cells = t.add_row().cells
        cant_split(t.rows[-1])
        for j in range(ncols):
            text = row[j] if j < len(row) else ""
            cell = cells[j]
            cell.width = Cm(widths[j])
            if i % 2 == 1:
                shade(cell, "F3F8FC")
            cell_margins(cell, 65, 75, 65, 75)
            p = cell.paragraphs[0]
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.line_spacing = 1.22
            size = 8.4 if ncols >= 5 else (8.8 if ncols == 4 else 9.2)
            add_inline(p, text, size, DARK)
    doc.add_paragraph().paragraph_format.space_after = Pt(1)


def add_image(doc: Document, alt: str, rel_path: str) -> None:
    path = (DOCS / rel_path).resolve()
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.keep_with_next = True
    p.paragraph_format.space_before = Pt(5)
    p.paragraph_format.space_after = Pt(2)
    p.add_run().add_picture(str(path), width=Cm(16.0))
    cap = doc.add_paragraph()
    cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
    cap.paragraph_format.keep_together = True
    cap.paragraph_format.space_after = Pt(7)
    run = cap.add_run(alt)
    set_run(run, 8.6, False, GRAY, italic=True)


def add_bullet(doc: Document, text: str, checkbox: bool = False) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.left_indent = Cm(0.55)
    p.paragraph_format.first_line_indent = Cm(-0.42)
    p.paragraph_format.space_after = Pt(3.5)
    p.paragraph_format.line_spacing = 1.3
    if checkbox:
        r = p.add_run("□　")
        set_run(r, 10.5, False, BLUE)
        add_inline(p, text, 10.2, DARK)
    else:
        r = p.add_run("•　")
        set_run(r, 10.5, True, BLUE)
        add_inline(p, text, 10.2, DARK)


def add_numbered(doc: Document, num: str, text: str) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.left_indent = Cm(0.62)
    p.paragraph_format.first_line_indent = Cm(-0.5)
    p.paragraph_format.space_after = Pt(3.5)
    p.paragraph_format.line_spacing = 1.3
    r = p.add_run(f"{num}.　")
    set_run(r, 10.2, True, BLUE)
    add_inline(p, text, 10.2, DARK)


def add_paragraph(doc: Document, text: str) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(4.5)
    # Keep short/medium paragraphs intact; let the long architecture walkthrough
    # flow across the page break so its one-line lead-in is never orphaned.
    if len(text) <= 240:
        p.paragraph_format.keep_together = True
    add_inline(p, text, 10.2, DARK)


PAGE_BREAK_TITLES = {
    "一分钟看懂",
    "6. 核心模块速览",
    "7. 现场演示剧本（13 分钟 + 2 分钟问答）",
}


def parse_body(doc: Document, md_text: str) -> None:
    lines = md_text.splitlines()
    start = next(i for i, l in enumerate(lines) if l.startswith("## 一分钟看懂"))
    i = start
    first = True
    while i < len(lines):
        raw = lines[i]
        line = raw.rstrip()
        if not line.strip():
            i += 1
            continue
        if line.startswith("```"):
            i += 1
            code = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code.append(lines[i].rstrip())
                i += 1
            i += 1
            add_code_block(doc, code)
            continue
        if line.startswith("### "):
            title = line[4:].strip()
            p = doc.add_heading(level=2)
            r = p.add_run(title)
            set_run(r, 13.5, True, BLUE)
            p.paragraph_format.space_before = Pt(11)
            p.paragraph_format.space_after = Pt(4)
            p.paragraph_format.keep_with_next = True
            i += 1
            continue
        if line.startswith("## "):
            title = line[3:].strip()
            if title in PAGE_BREAK_TITLES and not first:
                doc.add_page_break()
            first = False
            p = doc.add_heading(level=1)
            r = p.add_run(title)
            set_run(r, 19, True, NAVY)
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(9)
            p.paragraph_format.keep_with_next = True
            add_bottom_border(p, "38BDF8", 10)
            i += 1
            continue
        if line.startswith("!["):
            m = re.match(r"!\[(.*?)\]\((.+?)\)\s*$", line)
            if m:
                add_image(doc, m.group(1), m.group(2))
            i += 1
            continue
        if line.startswith("|"):
            raw_rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                raw_rows.append(lines[i])
                i += 1
            add_table(doc, raw_rows)
            continue
        if line.startswith("> "):
            quote = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                q = lines[i].strip()[1:].lstrip()
                if q:
                    quote.append(q)
                i += 1
            add_callout(doc, quote)
            continue
        if line.startswith("- [ ] "):
            add_bullet(doc, line[6:].strip(), checkbox=True)
            i += 1
            continue
        if line.startswith("- "):
            add_bullet(doc, line[2:].strip())
            i += 1
            continue
        m = re.match(r"^(\d+)\.\s+(.*)$", line)
        if m:
            add_numbered(doc, m.group(1), m.group(2))
            i += 1
            continue
        if line.strip() == "---":
            i += 1
            continue
        # paragraph: collect consecutive plain lines
        parts = [line.strip()]
        i += 1
        while i < len(lines):
            nxt = lines[i].strip()
            if not nxt or nxt.startswith(("#", "|", "![", "> ", "```", "- ", "---")) or re.match(r"^\d+\.\s", nxt):
                break
            parts.append(nxt)
            i += 1
        add_paragraph(doc, "".join(parts))


def main() -> None:
    md_text = MD.read_text(encoding="utf-8")
    headings = [l[3:].strip() for l in md_text.splitlines() if l.startswith("## ") and not l.startswith("### ")]
    doc = Document()
    setup_section(doc)
    configure_styles(doc)
    add_cover(doc)
    add_toc(doc, headings)
    parse_body(doc, md_text)
    doc.core_properties.title = "Mini Cochise 0.6.3 给组员的零基础入门与演示指南"
    doc.core_properties.subject = "Mini Cochise 0.6.3 onboarding"
    doc.core_properties.author = "Mini Cochise 课程组"
    doc.save(OUT)
    print("saved", OUT)


if __name__ == "__main__":
    main()
