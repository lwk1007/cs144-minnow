# -*- coding: utf-8 -*-
"""把各实验的 Markdown 报告合并排版为一份课程设计总报告 (.docx)。

用法:
    python build_total_report.py

行为:
  - 课程设计封面（单人制，字段对齐「计算机网络课程设计封面.docx」）
  - 目录域（大章「计算机网络课程设计：实验N」+ 其下五章两级）
  - 依次解析 EXPERIMENTS 中每个实验的 md，作为一个大章，内部五章
  - 每个实验独立的图号前缀（图 N-M）与截图目录（实验N/02-截图）
  - 正文首次引用「图 N-MM」时，在该段之后插入对应截图与图注；
    未逐张引用的截图收进「附图」兜底小节

补实验：在 EXPERIMENTS 列表末尾加一条（n / title / md / shot_dir）后重跑。
"""

from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from PIL import Image

BASE = Path(__file__).resolve().parent.parent          # 课设根目录
OUT_DOCX = BASE / "计算机网络课程设计报告.docx"

# ---------------------------------------------------------------- 实验清单
# 每做完一个实验，在末尾加一条即可（md / shot_dir 相对课设根目录）。
EXPERIMENTS = [
    dict(
        n=1,
        title="网络协议手工交互与抓包分析",
        md="实验一/01-实验报告/实验一-手工交互与抓包分析.md",
        shot_dir="实验一/02-截图",
        exclude={"04"},                                   # 不进报告的截图编号
        caption_override={"05": "QQ 邮箱 SMTP 服务已开启佐证"},
    ),
    # dict(n=2, title="可靠字节流与乱序重组器",
    #      md="实验二/01-实验报告/实验二-可靠字节流与乱序重组器.md",
    #      shot_dir="实验二/02-截图"),
    # dict(n=3, title="TCP 接收端", ...),
    # dict(n=4, title="TCP 发送端", ...),
    # dict(n=5, title="真实网络互操作与端到端验证", ...),
    # dict(n=6, title="网络接口与地址解析", ...),
    # dict(n=7, title="IP 路由器与分组转发", ...),
]

CN_NUM = {1: "一", 2: "二", 3: "三", 4: "四", 5: "五", 6: "六", 7: "七"}

CN_BODY = "宋体"
EN_BODY = "Times New Roman"
CN_HEAD = "黑体"
EN_HEAD = "Arial"
MONO = "Consolas"

INK = RGBColor(0x1A, 0x1A, 0x1A)
GRAY = RGBColor(0x5A, 0x5A, 0x5A)
ACCENT = RGBColor(0x1F, 0x4E, 0x79)

TEXT_WIDTH_CM = 15.5
FIG_MAX_H_CM = 19.0


# ---------------------------------------------------------------- 低层工具
def set_font(run, cn=CN_BODY, en=EN_BODY, size=None, bold=None, color=None):
    if size is not None:
        run.font.size = Pt(size)
    if bold is not None:
        run.font.bold = bold
    if color is not None:
        run.font.color.rgb = color
    run.font.name = en
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    rfonts.set(qn("w:ascii"), en)
    rfonts.set(qn("w:hAnsi"), en)
    rfonts.set(qn("w:eastAsia"), cn)


def shade(el, hex_fill):
    pr = el.get_or_add_pPr() if hasattr(el, "get_or_add_pPr") else el
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_fill)
    pr.append(shd)


def para_shade(par, fill):
    shade(par._p, fill)


def para_border(par, side="left", sz=18, color="1F4E79", space=8):
    ppr = par._p.get_or_add_pPr()
    bdr = ppr.find(qn("w:pBdr"))
    if bdr is None:
        bdr = OxmlElement("w:pBdr")
        ppr.append(bdr)
    b = OxmlElement(f"w:{side}")
    b.set(qn("w:val"), "single")
    b.set(qn("w:sz"), str(sz))
    b.set(qn("w:space"), str(space))
    b.set(qn("w:color"), color)
    bdr.append(b)


def cell_shade(cell, fill):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    tcPr.append(shd)


def add_field(par, instr):
    r = par.add_run()
    fld = OxmlElement("w:fldSimple")
    fld.set(qn("w:instr"), instr)
    t = OxmlElement("w:t")
    t.text = "1"
    r2 = OxmlElement("w:r")
    r2.append(t)
    fld.append(r2)
    par._p.append(fld)


# ---------------------------------------------------------------- 行内富文本
INLINE = re.compile(r"(\*\*.+?\*\*|`[^`]+`)")
DQUOTE = re.compile(r'"([^"\n]{1,200})"')


def smart_quotes(text):
    if '"' not in text:
        return text
    return DQUOTE.sub(lambda m: "“" + m.group(1) + "”", text)


def add_rich(par, text, size=10.5, color=INK, cn=CN_BODY, en=EN_BODY, base_bold=False, code_color=None):
    if code_color is None:
        code_color = INK
    for part in re.split(r"(\*\*.+?\*\*)", text):
        if not part:
            continue
        bold = part.startswith("**") and part.endswith("**") and len(part) > 4
        body = part[2:-2] if bold else part
        for piece in re.split(r"(`[^`]+`)", body):
            if not piece:
                continue
            if piece.startswith("`") and piece.endswith("`") and len(piece) > 2:
                code_text = piece[1:-1]
                r = par.add_run(code_text)
                set_font(r, "等线", MONO, size - 0.5, bold or base_bold, code_color)
                rpr = r._element.get_or_add_rPr()
                rfonts = rpr.find(qn("w:rFonts"))
                if rfonts is not None:
                    rfonts.set(qn("w:eastAsia"), "等线")
            else:
                r = par.add_run(smart_quotes(piece))
                set_font(r, cn, en, size, bold or base_bold, color)


# ---------------------------------------------------------------- 截图索引（当前实验）
CTX = {"n": 1, "shots": {}, "inserted": set(), "exclude": set(), "override": {}}
_CROPPED: dict[str, Path] = {}
_TMP = Path(tempfile.mkdtemp(prefix="total_fig_"))


def index_shots(shot_dir: Path):
    shots = {}
    if not shot_dir.exists():
        return shots
    for p in shot_dir.iterdir():
        if p.suffix.lower() not in {".png", ".jpg", ".jpeg"}:
            continue
        m = re.match(r"^(\d{1,2}[a-z]?)[-_](.+)$", p.stem)
        if not m:
            continue
        shots[m.group(1)] = (p, m.group(2).replace("_", " "))
    return shots


def _row_uniform(px, y, w):
    c = px[0, y]
    step = max(1, w // 100)
    for x in range(0, w, step):
        p = px[x, y]
        if abs(p[0] - c[0]) + abs(p[1] - c[1]) + abs(p[2] - c[2]) > 24:
            return False
    return True


def _col_uniform(px, x, h):
    c = px[x, 0]
    step = max(1, h // 100)
    for y in range(0, h, step):
        p = px[x, y]
        if abs(p[0] - c[0]) + abs(p[1] - c[1]) + abs(p[2] - c[2]) > 24:
            return False
    return True


def prepare_image(path: Path) -> Path:
    key = str(path)
    if key in _CROPPED:
        return _CROPPED[key]
    try:
        im = Image.open(path).convert("RGB")
        w, h = im.size
        px = im.load()
        top = 0
        while top < int(h * 0.30) and _row_uniform(px, top, w):
            top += 1
        bottom = h
        while bottom > int(h * 0.70) and _row_uniform(px, bottom - 1, w):
            bottom -= 1
        left = 0
        while left < int(w * 0.15) and _col_uniform(px, left, h):
            left += 1
        right = w
        while right > int(w * 0.85) and _col_uniform(px, right - 1, h):
            right -= 1
        if (top or bottom < h or left or right < w) and (bottom - top) > h * 0.35:
            im = im.crop((left, top, right, bottom))
        out = _TMP / (path.stem + "_c" + path.suffix)
        im.save(out)
        _CROPPED[key] = out
        return out
    except Exception:
        _CROPPED[key] = path
        return path


def add_figure(doc, num):
    if num in CTX["exclude"] or num in CTX["inserted"] or num not in CTX["shots"]:
        return False
    raw, name = CTX["shots"][num]
    name = CTX["override"].get(num, name)
    try:
        w, h = Image.open(raw).size
    except Exception:
        return False
    path = prepare_image(raw)
    try:
        w, h = Image.open(path).size
    except Exception:
        pass
    width = TEXT_WIDTH_CM
    if h / w * width > FIG_MAX_H_CM:
        width = FIG_MAX_H_CM * w / h

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(8)
    p.paragraph_format.space_after = Pt(3)
    p.paragraph_format.first_line_indent = Cm(0)
    p.add_run().add_picture(str(path), width=Cm(width))

    cap = doc.add_paragraph()
    cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
    cap.paragraph_format.space_before = Pt(0)
    cap.paragraph_format.space_after = Pt(12)
    cap.paragraph_format.first_line_indent = Cm(0)
    disp = num.lstrip("0") or "0"
    r = cap.add_run(f"图 {CTX['n']}-{disp}　{name}")
    set_font(r, CN_HEAD, EN_HEAD, 9, False, GRAY)
    CTX["inserted"].add(num)
    return True


def fig_ref_pattern():
    return re.compile(r"图\s*" + str(CTX["n"]) + r"-(\d{1,2}[a-z]?)")


# ---------------------------------------------------------------- 段落构件
def add_heading(doc, text, level):
    p = doc.add_paragraph()
    pf = p.paragraph_format
    pf.first_line_indent = Cm(0)
    sizes = {1: 16, 2: 13.5, 3: 12, 4: 11}
    pf.space_before = Pt({1: 20, 2: 14, 3: 10, 4: 8}[level])
    pf.space_after = Pt({1: 10, 2: 8, 3: 6, 4: 5}[level])
    pf.keep_with_next = True
    text = text.replace("　", " ").replace("`", "").replace("**", "")
    text = re.sub(r"assets/exp\d+", "02-截图", text)
    r = p.add_run(text)
    set_font(r, CN_HEAD, EN_HEAD, sizes[level], True, INK)
    if level == 1:
        para_border(p, "bottom", sz=10, color="000000", space=4)
    ppr = p._p.get_or_add_pPr()
    lvl = OxmlElement("w:outlineLvl")
    lvl.set(qn("w:val"), str(level - 1))
    ppr.append(lvl)
    p.style = doc.styles[f"Heading {level}"]
    for r2 in p.runs:
        set_font(r2, CN_HEAD, EN_HEAD, sizes[level], True, INK)
    return p


def add_chapter(doc, text):
    """大章标题「计算机网络课程设计：实验N　xxx」，Heading 1。"""
    p = doc.add_paragraph()
    pf = p.paragraph_format
    pf.first_line_indent = Cm(0)
    pf.space_before = Pt(24)
    pf.space_after = Pt(12)
    pf.keep_with_next = True
    r = p.add_run(text)
    set_font(r, CN_HEAD, EN_HEAD, 17, True, INK)
    para_border(p, "bottom", sz=12, color="1F4E79", space=6)
    ppr = p._p.get_or_add_pPr()
    lvl = OxmlElement("w:outlineLvl")
    lvl.set(qn("w:val"), "0")
    ppr.append(lvl)
    p.style = doc.styles["Heading 1"]
    for r2 in p.runs:
        set_font(r2, CN_HEAD, EN_HEAD, 17, True, INK)
    return p


def add_body(doc, text):
    p = doc.add_paragraph()
    pf = p.paragraph_format
    pf.line_spacing = 1.5
    pf.space_before = Pt(0)
    pf.space_after = Pt(6)
    pf.first_line_indent = Cm(0.74)
    pf.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    add_rich(p, text)
    return p


def add_quote(doc, text):
    p = doc.add_paragraph()
    pf = p.paragraph_format
    pf.left_indent = Cm(0.8)
    pf.space_before = Pt(4)
    pf.space_after = Pt(8)
    pf.line_spacing = 1.4
    pf.first_line_indent = Cm(0)
    para_shade(p, "F2F2F2")
    para_border(p, "left", sz=18, color="666666", space=10)
    add_rich(p, text, size=9.5, color=RGBColor(0x33, 0x33, 0x33))
    return p


def add_list_item(doc, marker, text):
    p = doc.add_paragraph()
    pf = p.paragraph_format
    pf.left_indent = Cm(0.9)
    pf.first_line_indent = Cm(-0.55)
    pf.space_before = Pt(0)
    pf.space_after = Pt(3)
    pf.line_spacing = 1.45
    pf.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    r = p.add_run(f"{marker} ")
    set_font(r, CN_BODY, EN_BODY, 10.5, False, INK)
    add_rich(p, text)
    return p


def add_code_block(doc, lines, lang=""):
    n = len(lines)
    for i, line in enumerate(lines):
        p = doc.add_paragraph()
        pf = p.paragraph_format
        pf.left_indent = Cm(0.5)
        pf.right_indent = Cm(0.2)
        pf.first_line_indent = Cm(0)
        pf.space_before = Pt(6 if i == 0 else 0)
        pf.space_after = Pt(8 if i == n - 1 else 0)
        pf.line_spacing_rule = WD_LINE_SPACING.EXACTLY
        pf.line_spacing = Pt(11.5)
        para_shade(p, "F6F6F4")
        for side in ("left", "right"):
            para_border(p, side, sz=0, color="FFFFFF")
        r = p.add_run(line if line.strip() else " ")
        set_font(r, "等线", MONO, 8.5, False, RGBColor(0x22, 0x22, 0x22))


def _dwidth(s):
    return sum(2 if ord(ch) > 127 else 1 for ch in s)


def _col_widths(rows, ncol, total=TEXT_WIDTH_CM):
    weights = []
    for c in range(ncol):
        m = 4.0
        token = 2
        for r in rows:
            if c < len(r):
                txt = r[c].replace("**", "").replace("`", "")
                m = max(m, min(_dwidth(txt), 34))
                for tk in txt.replace("/", " ").replace("，", " ").split():
                    token = max(token, min(_dwidth(tk), 26))
        weights.append(max(m ** 0.8, token * 1.15))
    fixed = {}
    rest = total
    changed = True
    while changed:
        changed = False
        free = [i for i in range(ncol) if i not in fixed]
        tw = sum(weights[i] for i in free)
        for i in free:
            w = rest * weights[i] / tw
            if w < 2.0 and i not in fixed:
                fixed[i] = 2.0
                rest -= 2.0
                changed = True
        if not free:
            break
    out = [fixed.get(i, 0.0) for i in range(ncol)]
    free = [i for i in range(ncol) if i not in fixed]
    if free:
        tw = sum(weights[i] for i in free)
        for i in free:
            out[i] = rest * weights[i] / tw
    return out


def add_table(doc, rows):
    header = rows[0]
    is_sep = len(rows) > 1 and all(re.match(r"^:?-{2,}:?$", c.replace(" ", "")) for c in rows[1] if c)
    body = rows[2:] if is_sep else rows[1:]
    ncol = len(header)
    size = 8.5 if ncol >= 5 else 9.5
    widths = _col_widths([header] + body, ncol)

    t = doc.add_table(rows=1, cols=ncol)
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    t.autofit = False
    tblPr = t._tbl.tblPr
    layout = OxmlElement("w:tblLayout")
    layout.set(qn("w:type"), "fixed")
    tblPr.append(layout)

    hdr = t.rows[0].cells
    for i, txt in enumerate(header):
        hdr[i].text = ""
        p = hdr[i].paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before = Pt(2)
        p.paragraph_format.space_after = Pt(2)
        p.paragraph_format.line_spacing = 1.15
        add_rich(p, txt, size=size, base_bold=True, code_color=INK)
        cell_shade(hdr[i], "F2F2F2")

    for row in body:
        cells = t.add_row().cells
        for i in range(ncol):
            txt = row[i] if i < len(row) else ""
            cells[i].text = ""
            p = cells[i].paragraphs[0]
            p.paragraph_format.space_before = Pt(2)
            p.paragraph_format.space_after = Pt(2)
            p.paragraph_format.line_spacing = 1.15
            add_rich(p, txt, size=size, code_color=INK)

    for r in t.rows:
        r.allow_break = False
    for row in t.rows:
        for i, cell in enumerate(row.cells):
            cell.width = Cm(widths[i])
    for i, col in enumerate(t.columns):
        col.width = Cm(widths[i])
    cap = doc.add_paragraph()
    cap.paragraph_format.space_before = Pt(0)
    cap.paragraph_format.space_after = Pt(10)
    cap.paragraph_format.first_line_indent = Cm(0)
    cap.add_run().font.size = Pt(4)
    return t


# ---------------------------------------------------------------- 封面 / 目录
def build_cover(doc, meta):
    for _ in range(2):
        doc.add_paragraph()
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run("中南林业科技大学")
    set_font(r, CN_HEAD, EN_HEAD, 24, True, INK)

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(14)
    r = p.add_run("课程设计报告")
    set_font(r, CN_HEAD, EN_HEAD, 30, True, INK)

    for _ in range(3):
        doc.add_paragraph()

    blank = "＿" * 6
    author = meta.get("author") or blank
    sid = meta.get("sid") or blank
    rows = [
        ("设计名称", "计算机网络课程设计"),
        ("姓　　名", author + "　　学　　号：" + sid),
        ("专业班级", "2024 级计算机科学与技术 x 班"),
        ("系 （院）", "人工智能学院"),
        ("设计时间", "2026 秋季学期"),
        ("指导老师", "周慧斌 邝祝芳"),
        ("设计地点", "至善楼 yyy 机房"),
    ]
    t = doc.add_table(rows=0, cols=2)
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    t.autofit = False
    layout = OxmlElement("w:tblLayout")
    layout.set(qn("w:type"), "fixed")
    t._tbl.tblPr.append(layout)
    for k, v in rows:
        cells = t.add_row().cells
        for idx, (txt, bold) in enumerate(((k, False), (v, False))):
            cells[idx].text = ""
            p = cells[idx].paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.RIGHT if idx == 0 else WD_ALIGN_PARAGRAPH.LEFT
            p.paragraph_format.space_before = Pt(5)
            p.paragraph_format.space_after = Pt(5)
            p.paragraph_format.first_line_indent = Cm(0)
            r = p.add_run(txt + ("：" if idx == 0 else ""))
            set_font(r, CN_BODY, EN_BODY, 12, bold, INK)
    for row in t.rows:
        row.cells[0].width = Cm(3.6)
        row.cells[1].width = Cm(8.6)

    # 指导教师评语区
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(26)
    p.paragraph_format.space_after = Pt(4)
    p.paragraph_format.first_line_indent = Cm(0)
    r = p.add_run("指导教师评语：")
    set_font(r, CN_BODY, EN_BODY, 12, True, INK)

    tb = doc.add_table(rows=4, cols=1)
    tb.style = "Table Grid"
    tb.alignment = WD_TABLE_ALIGNMENT.CENTER
    tb.autofit = False
    tblPr = tb._tbl.tblPr
    layout = OxmlElement("w:tblLayout")
    layout.set(qn("w:type"), "fixed")
    tblPr.append(layout)
    for row in tb.rows:
        row.cells[0].text = ""
        row.height = Cm(0.9)
        row.cells[0].width = Cm(12.2)

    doc.add_page_break()


def build_toc(doc):
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(12)
    r = p.add_run("目　　录")
    set_font(r, CN_HEAD, EN_HEAD, 16, True, INK)

    p = doc.add_paragraph()
    p.paragraph_format.first_line_indent = Cm(0)
    add_field(p, r'TOC \o "1-2" \h \z \u')
    doc.add_page_break()


def add_header_footer(section):
    section.different_first_page_header_footer = True

    hdr = section.header
    hp = hdr.paragraphs[0]
    hp.text = ""
    hp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = hp.add_run("计算机网络课程设计")
    set_font(r, CN_BODY, EN_BODY, 9, False, GRAY)
    para_border(hp, "bottom", sz=6, color="CCCCCC", space=4)

    ftr = section.footer
    fp = ftr.paragraphs[0]
    fp.text = ""
    fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = fp.add_run("— ")
    set_font(r, CN_BODY, EN_BODY, 9, False, GRAY)
    add_field(fp, "PAGE")
    r = fp.add_run(" —")
    set_font(r, CN_BODY, EN_BODY, 9, False, GRAY)


# ---------------------------------------------------------------- markdown 解析
def parse_meta(lines):
    meta = {}
    for ln in lines[:15]:
        m = re.search(r"姓名[:：]\s*([^\s　]+)", ln)
        if m:
            v = m.group(1).strip("＿_")
            if v:
                meta["author"] = v
        m = re.search(r"学号[:：]\s*([^\s　]+)", ln)
        if m:
            v = m.group(1).strip("＿_")
            if v:
                meta["sid"] = v
        m = re.search(r"日期[:：]\s*([0-9\-]+)", ln)
        if m:
            meta["date"] = m.group(1)
    return meta


def convert(md_text, doc):
    lines = md_text.splitlines()
    start = 0
    for idx, ln in enumerate(lines):
        if re.match(r"^##\s+", ln):
            start = idx
            break
    lines = lines[start:]
    i = 0
    n = len(lines)
    fig_ref = fig_ref_pattern()

    while i < n:
        raw = lines[i]
        line = raw.rstrip()
        stripped = line.strip()

        if stripped.startswith("```"):
            i += 1
            buf = []
            while i < n and not lines[i].strip().startswith("```"):
                buf.append(lines[i].rstrip())
                i += 1
            i += 1
            while buf and not buf[0].strip():
                buf.pop(0)
            while buf and not buf[-1].strip():
                buf.pop()
            add_code_block(doc, buf if buf else [""])
            continue

        if stripped.startswith("|") and i + 1 < n and re.match(r"^\|[\s|:\-]+\|?$", lines[i + 1].strip()):
            rows = []
            while i < n and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                rows.append(cells)
                i += 1
            add_table(doc, rows)
            continue

        m = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if m:
            lvl = len(m.group(1))
            text = m.group(2).strip()
            if lvl == 1:
                # 实验大标题由大章标题承担，跳过
                i += 1
                continue
            add_heading(doc, text, lvl)
            i += 1
            continue

        if re.match(r"^-{3,}$", stripped):
            i += 1
            continue

        if stripped.startswith(">"):
            buf = []
            while i < n and lines[i].strip().startswith(">"):
                buf.append(lines[i].strip().lstrip(">").strip())
                i += 1
            text = " ".join(x for x in buf if x)
            if text:
                add_quote(doc, text)
            continue

        m = re.match(r"^[-*]\s+(.*)$", stripped)
        if m:
            add_list_item(doc, "·", m.group(1))
            for num in fig_ref.findall(m.group(1)):
                add_figure(doc, num.zfill(2) if num.isdigit() else num)
            i += 1
            continue
        m = re.match(r"^(\d+)\.\s+(.*)$", stripped)
        if m:
            add_list_item(doc, f"{m.group(1)}.", m.group(2))
            for num in fig_ref.findall(m.group(2)):
                add_figure(doc, num.zfill(2) if num.isdigit() else num)
            i += 1
            continue

        if not stripped:
            i += 1
            continue

        buf = [stripped]
        i += 1
        while i < n:
            nxt = lines[i].strip()
            if (not nxt or nxt.startswith("#") or nxt.startswith("|")
                    or nxt.startswith("```") or nxt.startswith(">")
                    or re.match(r"^[-*]\s+", nxt) or re.match(r"^\d+\.\s+", nxt)
                    or re.match(r"^-{3,}$", nxt)):
                break
            buf.append(nxt)
            i += 1
        text = "".join(buf)
        add_body(doc, text)
        for num in fig_ref.findall(text):
            key = num.zfill(2) if num.isdigit() else num
            add_figure(doc, key)


def flush_appendix(doc):
    """把当前实验未逐张引用的截图收进「附图」兜底。"""
    missing = [k for k in CTX["shots"] if k not in CTX["inserted"] and k not in CTX["exclude"]]
    if not missing:
        return
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(20)
    p.paragraph_format.space_after = Pt(6)
    p.paragraph_format.first_line_indent = Cm(0)
    r = p.add_run("附图　正文未逐张引用的原始记录")
    set_font(r, CN_HEAD, EN_HEAD, 12, True, INK)

    p = doc.add_paragraph()
    p.paragraph_format.first_line_indent = Cm(0)
    p.paragraph_format.space_after = Pt(8)
    p.paragraph_format.line_spacing = 1.4
    add_rich(p, "以下截图是本实验过程的原始记录，按编号顺序排列，可与正文相应小节对照阅读。")

    def sort_key(k):
        m = re.match(r"^(\d+)([a-z]?)$", k)
        return (int(m.group(1)), m.group(2)) if m else (999, k)

    for k in sorted(missing, key=sort_key):
        add_figure(doc, k)


# ---------------------------------------------------------------- 主流程
def main():
    doc = Document()

    sec = doc.sections[0]
    sec.page_width = Cm(21.0)
    sec.page_height = Cm(29.7)
    sec.left_margin = Cm(2.6)
    sec.right_margin = Cm(2.6)
    sec.top_margin = Cm(2.5)
    sec.bottom_margin = Cm(2.3)

    normal = doc.styles["Normal"]
    normal.font.name = EN_BODY
    normal.font.size = Pt(10.5)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), CN_BODY)
    for lv in (1, 2, 3, 4):
        st = doc.styles[f"Heading {lv}"]
        st.font.name = EN_HEAD
        st.element.rPr.rFonts.set(qn("w:eastAsia"), CN_HEAD)
        st.font.color.rgb = INK

    add_header_footer(sec)

    # 目录样式
    for name, sz, before, after in (("toc 1", 11, 6, 3), ("toc 2", 9.5, 1, 1)):
        try:
            st = doc.styles[name]
        except KeyError:
            st = doc.styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
            st.element.set(qn("w:styleId"), name.replace(" ", "").upper())
            nm = st.element.find(qn("w:name"))
            if nm is None:
                nm = OxmlElement("w:name")
                st.element.insert(0, nm)
            nm.set(qn("w:val"), name)
        st.base_style = doc.styles["Normal"]
        st.font.size = Pt(sz)
        st.font.name = EN_BODY
        st.font.bold = name == "toc 1"
        st.font.color.rgb = INK
        rpr = st.element.get_or_add_rPr()
        rf = rpr.find(qn("w:rFonts"))
        if rf is None:
            rf = OxmlElement("w:rFonts")
            rpr.append(rf)
        rf.set(qn("w:eastAsia"), CN_BODY)
        st.paragraph_format.space_before = Pt(before)
        st.paragraph_format.space_after = Pt(after)
        st.paragraph_format.line_spacing = 1.0
        st.paragraph_format.first_line_indent = Cm(0)
        st.paragraph_format.left_indent = Cm(0.9 if name == "toc 2" else 0)

    # 封面（姓名/学号取自第一个实验 md 顶部 meta）
    first_md = (BASE / EXPERIMENTS[0]["md"]).read_text(encoding="utf-8")
    meta = parse_meta(first_md.splitlines())
    build_cover(doc, meta)
    build_toc(doc)

    # 逐实验写入大章
    for exp in EXPERIMENTS:
        CTX["n"] = exp["n"]
        CTX["shots"] = index_shots(BASE / exp["shot_dir"])
        CTX["inserted"] = set()
        CTX["exclude"] = exp.get("exclude") or set()
        CTX["override"] = exp.get("caption_override") or {}

        cn = CN_NUM.get(exp["n"], str(exp["n"]))
        add_chapter(doc, f"计算机网络课程设计：实验{cn}　{exp['title']}")
        md_text = (BASE / exp["md"]).read_text(encoding="utf-8")
        convert(md_text, doc)
        flush_appendix(doc)
        print(f"实验{exp['n']}：插入截图 {len(CTX['inserted'])} 张 / 共 {len(CTX['shots'])} 张")

    # 打开时更新目录域
    settings = doc.settings.element
    uf = OxmlElement("w:updateFields")
    uf.set(qn("w:val"), "true")
    settings.append(uf)

    doc.save(str(OUT_DOCX))
    print(f"\n输出: {OUT_DOCX}")


if __name__ == "__main__":
    sys.exit(main())
