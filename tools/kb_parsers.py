"""知识库文档解析器（v0.92，PLAN 2.1/2.2/19.4）：多格式 → 伪 Markdown + 行→锚点映射。

索引期专用：由 tools/build_kb.py 调用，不进包、不进运行时（server 侧定位端点
复用同一解析器做「按锚点取片段」，同样不进包）。
- .docx   python-docx   Heading 样式 → 标题行，表格行 →「列：列」行；锚点=段落序号
- .pdf    pypdf + 离线 OCR  每页 →「第N页」章节；空文本层页按页触发 OCR；锚点=页码
- .xlsx   openpyxl      Sheet → 章节，保留表头/列名/合并单元格语义；锚点=Sheet+实际行号
- .pptx   python-pptx   页标题（无标题则「第N页」）→ 章节，页内文本框逐行；锚点=页码
- .html/.htm  stdlib HTMLParser   h1-h6 → 标题行，块级文本 → 段落；锚点=输出行号

统一输出（伪 Markdown 文本, anchors）二元组：anchors 与 text.splitlines()
逐行对齐，每行为一个锚点 dict 或 None（空行/分隔行）。锚点结构：
    {"kind": "para"|"page"|"sheet"|"slide"|"line", "a": N, "b": M?, "sheet": 名?}
kind=line 时 a 为伪 Markdown 输出行号（1 起）；文档锚点与分块无关，
由 build_kb.chunk_markdown_anchored 按块聚合。
所有依赖均为纯 pip 离线可装的纯 Python 包（零系统依赖、零 JVM）。
约定：单文档解析失败抛 KbParseError（message 不含绝对路径），由调用方
跳过 + WARNING，不阻塞整库索引。
"""
import re
import os
import threading
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path

MAX_FILE_MB = 50  # 单文件解析大小上限（防畸形大文件拖垮内存，超限由调用方跳过）
OCR_DEFAULT_MIN_CONFIDENCE = 0.60
OCR_DEFAULT_MAX_PAGES = 50
OCR_DEFAULT_RENDER_SCALE = 2.0
OCR_MODEL_FILES = (
    "ch_PP-OCRv4_det_infer.onnx",
    "ch_PP-OCRv4_rec_infer.onnx",
    "ch_ppocr_mobile_v2.0_cls_infer.onnx",
)


class KbParseError(Exception):
    """解析不可继续（格式不支持/文件损坏/无文本层等）；message 面向索引报告。"""


@dataclass
class ParseResult:
    """解析结果：伪 Markdown 正文、与行对齐的锚点、以及非阻断告警。"""

    text: str
    anchors: list
    warnings: list[str] = field(default_factory=list)


class _OcrUnavailable(RuntimeError):
    """OCR 依赖或模型不可用；调用方应降级并告警，而不是中断整库索引。"""


_OCR_ENGINE = None
_OCR_LOCK = threading.Lock()


def _ocr_enabled() -> bool:
    raw = os.environ.get("KB_OCR_ENABLED", "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _env_float(name: str, default: float, *, minimum: float,
               maximum: float | None = None) -> float:
    try:
        value = float(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default
    if value < minimum or (maximum is not None and value > maximum):
        return default
    return value


def _ocr_min_confidence() -> float:
    return _env_float(
        "KB_OCR_MIN_CONFIDENCE", OCR_DEFAULT_MIN_CONFIDENCE,
        minimum=0.0, maximum=1.0)


def _ocr_max_pages() -> int:
    try:
        value = int(os.environ.get("KB_OCR_MAX_PAGES", str(OCR_DEFAULT_MAX_PAGES)))
    except (TypeError, ValueError):
        return OCR_DEFAULT_MAX_PAGES
    return max(0, value)


def _ocr_render_scale() -> float:
    return _env_float("KB_OCR_RENDER_SCALE", OCR_DEFAULT_RENDER_SCALE, minimum=0.1)


def _get_ocr_engine():
    """懒加载 RapidOCR；模型文件可由 KB_OCR_MODEL_DIR 指向离线目录。"""
    global _OCR_ENGINE
    if _OCR_ENGINE is not None:
        return _OCR_ENGINE
    with _OCR_LOCK:
        if _OCR_ENGINE is not None:
            return _OCR_ENGINE
        try:
            from rapidocr_onnxruntime import RapidOCR
        except ImportError as exc:
            raise _OcrUnavailable("缺少依赖 rapidocr-onnxruntime") from exc
        kwargs = {}
        model_dir = os.environ.get("KB_OCR_MODEL_DIR", "").strip()
        if model_dir:
            base = Path(model_dir)
            missing = [name for name in OCR_MODEL_FILES
                       if not (base / name).is_file()]
            if missing:
                raise _OcrUnavailable(f"OCR 模型文件缺失：{', '.join(missing)}")
            kwargs = {
                "det_model_path": str(base / OCR_MODEL_FILES[0]),
                "rec_model_path": str(base / OCR_MODEL_FILES[1]),
                "cls_model_path": str(base / OCR_MODEL_FILES[2]),
            }
        try:
            _OCR_ENGINE = RapidOCR(**kwargs)
        except Exception as exc:
            raise _OcrUnavailable(f"OCR 引擎加载失败（{type(exc).__name__}）") from exc
        return _OCR_ENGINE


def _render_pdf_page(path: Path, page_no: int, scale: float):
    """渲染 PDF 单页为 PIL Image（页码 1 起）；仅 OCR 空文本页时调用。"""
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise _OcrUnavailable("缺少依赖 pypdfium2") from exc
    pdf = pdfium.PdfDocument(str(path))
    try:
        page = pdf[page_no - 1]
        try:
            bitmap = page.render(scale=scale)
            try:
                return bitmap.to_pil()
            finally:
                bitmap.close()
        finally:
            page.close()
    finally:
        pdf.close()


def _ocr_page_image(image) -> tuple[str, float]:
    """对单页图像执行 OCR，返回 (按行拼接文本, 按字符数加权的平均置信度)。"""
    engine = _get_ocr_engine()
    import numpy as np

    arr = np.asarray(image.convert("RGB"))[:, :, ::-1].copy()
    result, _ = engine(arr)
    if not result:
        return "", 0.0
    texts: list[str] = []
    weighted = 0.0
    total_chars = 0
    for item in result:
        if not item or len(item) < 3:
            continue
        raw_text = str(item[1] or "").strip()
        if not raw_text:
            continue
        try:
            score = float(item[2])
        except (TypeError, ValueError):
            score = 0.0
        texts.append(raw_text)
        weighted += score * len(raw_text)
        total_chars += len(raw_text)
    if not texts or total_chars == 0:
        return "", 0.0
    return "\n".join(texts), weighted / total_chars


def _join_sections(sections: list[list[tuple[str, dict | None]]]) -> tuple[str, list]:
    """各 section 的 (行, 锚点) 列表 → (text, anchors)。
    section 之间以一个空行分隔（锚点 None），保持与旧版「\\n\\n 连接」一致的版面。"""
    all_lines: list[tuple[str, dict | None]] = []
    for i, sec in enumerate(sections):
        if i:
            all_lines.append(("", None))
        all_lines.extend(sec)
    text = "\n".join(l for l, _ in all_lines)
    anchors = [a for _, a in all_lines]
    return text, anchors


def parse_document(path: Path) -> tuple[str, list]:
    """按扩展名分派解析，返回 (伪 Markdown 全文, 行锚点列表)；不支持/失败抛 KbParseError。"""
    result = parse_document_report(path)
    if path.suffix.lower() == ".pdf" and not result.text.strip():
        reason = result.warnings[0] if result.warnings else "PDF 无文本层（疑似扫描件）"
        raise KbParseError(reason)
    return result.text, result.anchors


_DEFAULT_PARSE_DOCUMENT = parse_document


def parse_document_for_build(path: Path) -> ParseResult:
    """构建入口：正常走带告警解析；若调用方替换了 parse_document（兼容旧测试/钩子）则尊重替换。"""
    parser = parse_document
    if parser is not _DEFAULT_PARSE_DOCUMENT:
        text, anchors = parser(path)
        return ParseResult(text=text, anchors=anchors)
    return parse_document_report(path)


def parse_document_report(path: Path) -> ParseResult:
    """解析文档并保留非阻断告警；PDF 全空时返回空结果，由兼容入口决定是否报错。"""
    ext = path.suffix.lower()
    if ext == ".docx":
        text, anchors = _parse_docx(path)
        return ParseResult(text=text, anchors=anchors)
    if ext == ".pdf":
        return _parse_pdf_report(path)
    if ext == ".xlsx":
        return _parse_xlsx_report(path)
    if ext == ".pptx":
        text, anchors = _parse_pptx(path)
        return ParseResult(text=text, anchors=anchors)
    if ext in (".html", ".htm"):
        text, anchors = _parse_html(path)
        return ParseResult(text=text, anchors=anchors)
    raise KbParseError(
        f"不支持的老格式 .{ext.lstrip('.')}，请转存为 docx/xlsx/pptx 等新格式后重试")


# ---------------------------------------------------------------- docx


def _parse_docx(path: Path) -> tuple[str, list]:
    try:
        import docx  # python-docx
        from docx.table import Table
        from docx.text.paragraph import Paragraph
    except ImportError as e:
        raise KbParseError("缺少依赖 python-docx（pip install python-docx）") from e
    try:
        d = docx.Document(str(path))
        lines: list[tuple[str, dict | None]] = []
        para_no = 0  # 段落序号（输出行即伪段落，表格行独立计数，1 起）
        for block in d.iter_inner_content():
            if isinstance(block, Paragraph):
                text = block.text.strip()
                if not text:
                    continue
                para_no += 1
                m = re.match(r"heading (\d)", (block.style.name or "").lower())
                if m and int(m.group(1)) <= 4:
                    lines.append(("#" * int(m.group(1)) + " " + text,
                                  {"kind": "para", "a": para_no}))
                else:
                    lines.append((text, {"kind": "para", "a": para_no}))
            elif isinstance(block, Table):
                for row in block.rows:
                    cells = [c.text.strip() for c in row.cells if c.text.strip()]
                    if cells:
                        para_no += 1
                        lines.append(("：".join(cells), {"kind": "para", "a": para_no}))
    except Exception as e:
        if isinstance(e, KbParseError):
            raise
        raise KbParseError(f"docx 解析失败（{type(e).__name__}），文件可能损坏") from e
    if not lines:
        raise KbParseError("docx 未提取到文本内容")
    return _join_sections([lines])


# ---------------------------------------------------------------- pdf


def _parse_pdf_report(path: Path) -> ParseResult:
    try:
        from pypdf import PdfReader
    except ImportError as e:
        raise KbParseError("缺少依赖 pypdf（pip install pypdf）") from e
    try:
        reader = PdfReader(str(path))
        page_texts: dict[int, str] = {}
        for i, page in enumerate(reader.pages, 1):
            t = (page.extract_text() or "").strip()
            if t:
                page_texts[i] = t
    except Exception as e:
        if isinstance(e, KbParseError):
            raise
        raise KbParseError(f"pdf 解析失败（{type(e).__name__}），文件可能损坏") from e

    total_pages = len(reader.pages)
    blank_pages = [i for i in range(1, total_pages + 1) if i not in page_texts]
    warnings: list[str] = []
    if blank_pages:
        has_text_pages = bool(page_texts)
        if not _ocr_enabled():
            if not has_text_pages:
                return ParseResult(
                    "", [], ["PDF 无文本层（疑似扫描件），OCR 未开启，已跳过"])
            warnings.extend(
                f"第{p}页无文本层且 OCR 未开启（KB_OCR_ENABLED=0），已跳过"
                for p in blank_pages)
        else:
            max_pages = _ocr_max_pages()
            to_ocr = blank_pages if max_pages == 0 else blank_pages[:max_pages]
            overflow = [] if max_pages == 0 else blank_pages[max_pages:]
            scale = _ocr_render_scale()
            min_conf = _ocr_min_confidence()
            unavailable_reason: str | None = None
            for page_no in to_ocr:
                if unavailable_reason is not None:
                    warnings.append(
                        f"第{page_no}页无文本层且 OCR 不可用"
                        f"（{unavailable_reason}），已跳过")
                    continue
                try:
                    image = _render_pdf_page(path, page_no, scale)
                    ocr_text, conf = _ocr_page_image(image)
                except _OcrUnavailable as exc:
                    unavailable_reason = str(exc) or type(exc).__name__
                    warnings.append(
                        f"第{page_no}页无文本层且 OCR 不可用"
                        f"（{unavailable_reason}），已跳过")
                    continue
                except Exception as exc:
                    warnings.append(
                        f"第{page_no}页 OCR 失败（{type(exc).__name__}），已跳过")
                    continue
                ocr_text = (ocr_text or "").strip()
                if not ocr_text:
                    warnings.append(
                        f"第{page_no}页无文本层且 OCR 未识别出文字，已跳过")
                    continue
                confidence = max(0.0, min(1.0, float(conf or 0.0)))
                if confidence < min_conf:
                    warnings.append(
                        f"第{page_no}页 OCR 平均置信度 {confidence:.2f} "
                        f"低于阈值 {min_conf:.2f}，已入库但请人工核对")
                page_texts[page_no] = ocr_text
            if overflow:
                pages = "、".join(f"第{p}页" for p in overflow)
                warnings.append(
                    f"OCR 页数上限 {max_pages}，以下页面未处理：{pages}")
            if not page_texts:
                if unavailable_reason is not None:
                    return ParseResult(
                        "", [],
                        ["PDF 无文本层（疑似扫描件），OCR 不可用，"
                         f"已跳过（{unavailable_reason}）"])
                return ParseResult(
                    "", [],
                    ["PDF 无文本层（疑似扫描件），OCR 未识别出文本，已跳过"])
    if not page_texts:
        return ParseResult(
            "", [], ["PDF 无文本层（疑似扫描件），已跳过"])

    sections: list[list[tuple[str, dict | None]]] = []
    for i in range(1, total_pages + 1):
        t = page_texts.get(i)
        if not t:
            continue
        anchor = {"kind": "page", "a": i}
        sec: list[tuple[str, dict | None]] = [(f"## 第{i}页", anchor), ("", None)]
        sec.extend((ln, anchor) for ln in t.splitlines())
        sections.append(sec)
    text, anchors = _join_sections(sections)
    return ParseResult(text=text, anchors=anchors, warnings=warnings)


# ---------------------------------------------------------------- xlsx


def _parse_xlsx_report(path: Path) -> ParseResult:
    try:
        from openpyxl import load_workbook
        from openpyxl.utils import get_column_letter
    except ImportError as e:
        raise KbParseError("缺少依赖 openpyxl（pip install openpyxl）") from e
    try:
        wb = load_workbook(str(path), read_only=False, data_only=True)
        sections: list[list[tuple[str, dict | None]]] = []
        for ws in wb.worksheets:
            raw_matrix = [list(row) for row in ws.iter_rows(values_only=True)]
            while raw_matrix and not any(
                    v is not None and str(v).strip() for v in raw_matrix[-1]):
                raw_matrix.pop()
            max_col = 0
            for row in raw_matrix:
                for col_idx, value in enumerate(row, 1):
                    if value is not None and str(value).strip():
                        max_col = max(max_col, col_idx)
            if not raw_matrix or max_col == 0:
                continue
            raw_matrix = [row[:max_col] for row in raw_matrix]

            merged_fill: dict[tuple[int, int], object] = {}
            for rng in ws.merged_cells.ranges:
                top_row = int(rng.min_row)
                top_col = int(rng.min_col)
                if (top_row < 1 or top_col < 1 or top_row > len(raw_matrix)
                        or top_col > max_col):
                    continue
                top_value = raw_matrix[top_row - 1][top_col - 1]
                if top_value is None or not str(top_value).strip():
                    continue
                for rr in range(top_row, min(int(rng.max_row), len(raw_matrix)) + 1):
                    for cc in range(
                            top_col, min(int(rng.max_col), max_col) + 1):
                        merged_fill[(rr, cc)] = top_value

            def _text(value) -> str:
                return "" if value is None else str(value).strip()

            effective_rows: list[dict[int, str]] = []
            raw_counts: list[int] = []
            for row_idx in range(1, len(raw_matrix) + 1):
                raw_row = raw_matrix[row_idx - 1]
                raw_counts.append(sum(
                    1 for value in raw_row
                    if value is not None and str(value).strip()))
                cells: dict[int, str] = {}
                for col_idx in range(1, max_col + 1):
                    value = raw_row[col_idx - 1] if col_idx <= len(raw_row) else None
                    text = _text(value)
                    if not text:
                        text = _text(merged_fill.get((row_idx, col_idx)))
                    if text:
                        cells[col_idx] = text
                effective_rows.append(cells)

            used_cols = sorted({
                col_idx for row_cells in effective_rows for col_idx in row_cells})
            if not used_cols:
                continue

            header_idx: int | None = None
            for idx, cells in enumerate(effective_rows):
                if raw_counts[idx] < 2:
                    continue
                if any(effective_rows[j] for j in range(idx + 1, len(effective_rows))):
                    header_idx = idx
                    break

            sec: list[tuple[str, dict | None]] = [
                (f"## {ws.title}", None),
                (f"工作表：{ws.title}", None),
                ("", None),
            ]

            def anchor(row_no: int) -> dict:
                return {"kind": "sheet", "sheet": ws.title, "a": row_no}

            headers: dict[int, str] = {}
            if header_idx is not None:
                header_cells = effective_rows[header_idx]
                for col_idx in used_cols:
                    letter = get_column_letter(col_idx)
                    headers[col_idx] = header_cells.get(col_idx) or f"列{letter}"

            for idx, cells in enumerate(effective_rows):
                if not cells:
                    continue
                row_no = idx + 1
                if header_idx is not None and idx == header_idx:
                    parts = [
                        f"{get_column_letter(col_idx)}列={headers[col_idx]}"
                        for col_idx in used_cols
                    ]
                    sec.append((f"第{row_no}行（表头）：" + "｜".join(parts),
                                anchor(row_no)))
                elif header_idx is None or idx < header_idx:
                    parts = [
                        f"{get_column_letter(col_idx)}列={cells[col_idx]}"
                        for col_idx in used_cols if col_idx in cells
                    ]
                    sec.append((f"第{row_no}行：" + "｜".join(parts),
                                anchor(row_no)))
                else:
                    parts = [
                        f"{get_column_letter(col_idx)}列（{headers[col_idx]}）"
                        f"={cells[col_idx]}"
                        for col_idx in used_cols if col_idx in cells
                    ]
                    if parts:
                        sec.append((f"第{row_no}行：" + "｜".join(parts),
                                    anchor(row_no)))
            sections.append(sec)
        wb.close()
    except Exception as e:
        if isinstance(e, KbParseError):
            raise
        raise KbParseError(f"xlsx 解析失败（{type(e).__name__}），文件可能损坏") from e
    if not sections:
        raise KbParseError("xlsx 未提取到有效内容")
    text, anchors = _join_sections(sections)
    return ParseResult(text=text, anchors=anchors)


# ---------------------------------------------------------------- pptx


def _parse_pptx(path: Path) -> tuple[str, list]:
    try:
        from pptx import Presentation
    except ImportError as e:
        raise KbParseError("缺少依赖 python-pptx（pip install python-pptx）") from e
    try:
        prs = Presentation(str(path))
        sections: list[list[tuple[str, dict | None]]] = []
        for i, slide in enumerate(prs.slides, 1):
            title = ""
            try:
                if slide.shapes.title is not None:
                    title = slide.shapes.title.text.strip()
            except Exception:
                title = ""
            texts: list[str] = []
            for shape in slide.shapes:
                if shape.has_text_frame:
                    t = shape.text_frame.text.strip()
                    if t and t != title:
                        texts.append(t)
            if not texts and not title:
                continue
            anchor = {"kind": "slide", "a": i}
            heading = title or f"第{i}页"
            sec: list[tuple[str, dict | None]] = [(f"## {heading}", anchor)]
            body = "\n".join(texts)
            if body:
                sec.append(("", None))
                sec.extend((ln, anchor) for ln in body.splitlines())
            sections.append(sec)
    except Exception as e:
        if isinstance(e, KbParseError):
            raise
        raise KbParseError(f"pptx 解析失败（{type(e).__name__}），文件可能损坏") from e
    if not sections:
        raise KbParseError("pptx 未提取到有效内容")
    return _join_sections(sections)


# ---------------------------------------------------------------- html


class _HTMLText(HTMLParser):
    """提取可见文本：h1-h6 → 标题行，块级元素 → 独立段落；跳过 script/style。"""

    _HEAD = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
    _BLOCK = {"p", "div", "li", "tr", "td", "th", "section", "article", "br",
              "ul", "ol", "table", "pre", "blockquote", "title"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: list[str] = []
        self._skip = 0        # script/style 嵌套深度
        self._head = 0        # 当前标题级别（0=普通块）
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs) -> None:
        if tag in ("script", "style"):
            self._skip += 1
        elif self._skip:
            return
        elif tag in self._HEAD:
            self._flush()
            self._head = self._HEAD[tag]
        elif tag in self._BLOCK:
            self._flush()

    def handle_endtag(self, tag) -> None:
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        elif self._skip:
            return
        elif tag in self._HEAD and self._head:
            self._flush()
            self._head = 0
        elif tag in self._BLOCK:
            self._flush()

    def handle_data(self, data) -> None:
        if self._skip == 0 and data.strip():
            self._buf.append(data.strip())

    def _flush(self) -> None:
        if self._buf:
            text = "".join(self._buf)
            self._buf = []
            if text:
                if self._head:
                    self.lines.append("#" * min(self._head, 4) + " " + text)
                else:
                    self.lines.append(text)

    def close(self) -> None:
        super().close()
        self._flush()


def _parse_html(path: Path) -> tuple[str, list]:
    parser = _HTMLText()
    parser.feed(path.read_text(encoding="utf-8", errors="replace"))
    parser.close()
    if not parser.lines:
        raise KbParseError("html 未提取到有效内容")
    lines = [(ln, {"kind": "line", "a": i + 1})
             for i, ln in enumerate(parser.lines)]
    return _join_sections([lines])
