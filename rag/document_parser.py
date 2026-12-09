"""
文档解析模块
支持解析 PDF、TXT、DOCX、HTML、XLSX、CSV、PPTX 等格式。

所有解析器共用基类 DocumentParser 的 _clean_text（中文空格清理 + 空白归一化）。
扩展格式解析器统一在这里注册到 DocumentParserFactory._PARSERS。
"""
import os
import re
import csv
import logging
from typing import List, Optional
from io import BytesIO

logger = logging.getLogger(__name__)

# ── 中文空格清理开关 ──
# 默认开启；若 PDF 表格解析后被过度清理（"姓名 成绩" → "姓名成绩"），
# 可在 .env 里设 AGGRESSIVE_CN_SPACE_CLEAN=false 关闭。
AGGRESSIVE_CN_SPACE_CLEAN = os.getenv(
    'AGGRESSIVE_CN_SPACE_CLEAN', 'true'
).lower() in ('1', 'true', 'yes')


class DocumentParser:
    """文档解析器基类。所有子类只需实现 parse(file_content, filename) -> str。"""

    def parse(self, file_content: bytes, filename: str) -> str:
        """解析文件内容为纯文本。子类必须实现。"""
        raise NotImplementedError

    def _clean_text(self, text: str) -> str:
        """清理文本：去除多余空白和乱码。

        关键修复：pypdf 提取中文时经常在字符间插空格
        （如"钱 易"），导致搜索"钱易"命不中。
        这里去掉中文之间的空格，但保留英文/数字间的空格。

        可通过 AGGRESSIVE_CN_SPACE_CLEAN 关闭此行为。
        """
        if not text:
            return ""

        text = re.sub(r'\r\n', '\n', text)
        text = re.sub(r'[ \t]+', ' ', text)
        text = re.sub(r'\n{3,}', '\n\n', text)

        if AGGRESSIVE_CN_SPACE_CLEAN:
            # 循环处理，因为"钱 易 王"这种连续空格需要多轮才能全清
            prev = None
            while prev != text:
                prev = text
                text = re.sub(
                    r'(?<=[\u4e00-\u9fff]) (?=[\u4e00-\u9fff])',
                    '',
                    text,
                )
                text = re.sub(
                    r'(?<=[\u4e00-\u9fff]) (?=[，。！？、；：（）【】《》""''])',
                    '',
                    text,
                )
                text = re.sub(
                    r'(?<=[，。！？、；：（）【】《》""'']) (?=[\u4e00-\u9fff])',
                    '',
                    text,
                )

        return text.strip()

    # ── 编码工具（多解码器尝试，子类复用） ──
    @staticmethod
    def _decode_auto(raw: bytes) -> str:
        """多编码自动降级：utf-8 → gbk → gb18030 → big5 → 忽略错误的 utf-8。"""
        for enc in ('utf-8', 'gbk', 'gb2312', 'gb18030', 'big5'):
            try:
                return raw.decode(enc)
            except (UnicodeDecodeError, LookupError):
                continue
        return raw.decode('utf-8', errors='ignore')


# ═══════════════════════════════════════════════════════════════
#  PDF 解析器（legacy，docling 主流程里用）
# ═══════════════════════════════════════════════════════════════

class PDFParser(DocumentParser):
    """PDF 文档解析器（pypdf 后端）。docling 主流程走 parse_to_chunks 更优。"""

    def __init__(self):
        try:
            from pypdf import PdfReader
            self.PdfReader = PdfReader
        except ImportError:
            try:
                from PyPDF2 import PdfReader
                self.PdfReader = PdfReader
            except ImportError:
                raise ImportError("请安装 pypdf: pip install pypdf")

    def parse(self, file_content: bytes, filename: str) -> str:
        pdf_file = BytesIO(file_content)
        reader = self.PdfReader(pdf_file)
        text_parts = []
        for page in reader.pages:
            text = page.extract_text()
            if text:
                text_parts.append(text)
        return self._clean_text("\n".join(text_parts))


# ═══════════════════════════════════════════════════════════════
#  纯文本解析器（.txt / .md / .json / .xml / .yaml / .log / .rst / .toml / .ini）
# ═══════════════════════════════════════════════════════════════

class TXTParser(DocumentParser):
    """纯文本解析器。多编码自动降级 + 中文空格清理。"""

    def parse(self, file_content: bytes, filename: str) -> str:
        text = self._decode_auto(file_content)
        return self._clean_text(text)


# ═══════════════════════════════════════════════════════════════
#  DOCX 解析器
# ═══════════════════════════════════════════════════════════════

class DOCXParser(DocumentParser):
    """DOCX 文档解析器（python-docx）。段落 + 表格单元格。"""

    def __init__(self):
        try:
            from docx import Document
            self.Document = Document
        except ImportError:
            raise ImportError("请安装 python-docx: pip install python-docx")

    def parse(self, file_content: bytes, filename: str) -> str:
        docx_file = BytesIO(file_content)
        doc = self.Document(docx_file)
        text_parts = []

        for paragraph in doc.paragraphs:
            if paragraph.text.strip():
                text_parts.append(paragraph.text)

        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    if cell.text.strip():
                        text_parts.append(cell.text)

        return self._clean_text("\n".join(text_parts))


# ═══════════════════════════════════════════════════════════════
#  HTML 解析器 ★ 优先级 P0
# ═══════════════════════════════════════════════════════════════

class HTMLParser(DocumentParser):
    """HTML 文档解析器（bs4 + lxml）。

    关键设计：
      - 先剥离噪声标签（script/style/nav/header/footer/aside 等），
        避免把导航栏、页脚、CSS 源码喂给向量库。
      - 语义块抽取：标题保留层级、表格转 Markdown、列表加缩进、
        代码块保留、链接写成 "text (url)"。
      - <title> 提到最开头，方便向量库按标题召回。
      - 自动检测 HTML 编码（meta charset 或 BOM），gbk 站点不再乱码。
    """

    # 剥离噪声标签（搜索引擎和 RAG 知识库公认的噪声）
    _NOISE_TAGS = frozenset([
        'script', 'style', 'noscript', 'template', 'svg', 'iframe',
        'nav', 'header', 'footer', 'aside', 'form', 'input', 'button',
        'select', 'textarea', 'meta', 'link',
    ])

    # 空块级标签（即使内容为空也要占行）
    _BLOCK_TAGS = frozenset([
        'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
        'p', 'div', 'section', 'article', 'main', 'pre', 'blockquote',
        'ul', 'ol', 'li', 'table', 'tr',
    ])

    def __init__(self):
        try:
            from bs4 import BeautifulSoup, NavigableString, Comment, Doctype
            self.BeautifulSoup = BeautifulSoup
            self.NavigableString = NavigableString
            self.Comment = Comment
            self.Doctype = Doctype
        except ImportError:
            raise ImportError("请安装 beautifulsoup4 + lxml: pip install beautifulsoup4 lxml")

    # ── 编码检测 ──
    def _detect_encoding(self, raw: bytes) -> Optional[str]:
        """先尝试 UTF-8 BOM，再尝试用 bs4 从 meta charset 里找。"""
        if raw.startswith(b'\xef\xbb\xbf'):
            return 'utf-8-sig'
        # 从 HTML 头部扫 <meta charset="..."> 或 <meta http-equiv content="...charset=...">
        head = raw[:4096].decode('ascii', errors='ignore').lower()
        m = re.search(r'<meta\s+charset=["\']?([^\s"\'>]+)', head)
        if m:
            return m.group(1)
        m = re.search(r'charset=([^\s"\'>;]+)', head)
        if m:
            return m.group(1)
        return None

    # ── 主入口 ──
    def parse(self, file_content: bytes, filename: str) -> str:
        enc = self._detect_encoding(file_content) or 'utf-8'
        try:
            html_text = file_content.decode(enc)
        except (UnicodeDecodeError, LookupError):
            html_text = self._decode_auto(file_content)

        try:
            soup = self.BeautifulSoup(html_text, 'lxml')
        except Exception:
            soup = self.BeautifulSoup(html_text, 'html.parser')

        # 1. 剥离噪声 + 注释
        for tag in soup(self._NOISE_TAGS):
            tag.decompose()
        for comment in soup.find_all(string=lambda s: isinstance(s, self.Comment)):
            comment.extract()
        for doctype in soup.find_all(string=lambda s: isinstance(s, self.Doctype)):
            doctype.extract()

        # 2. 标题（title）提到最开头
        title = ""
        if soup.title and soup.title.string:
            title = soup.title.string.strip()

        # 3. 把 <br> 换成换行，把块级标签末尾强制换行
        for br in soup.find_all('br'):
            br.replace_with('\n')

        text_parts = []
        if title:
            text_parts.append(f"# {title}")
            text_parts.append("")

        # 4. 抽语义块
        body = soup.body or soup
        self._extract_blocks(body, text_parts, depth=0)

        # 5. 合并 + 清理
        full = "\n".join(text_parts)
        return self._clean_text(full)

    # ── 递归抽语义块 ──
    def _extract_blocks(self, node, out: list, depth: int = 0):
        """递归遍历 DOM，按标签类型格式化成结构化文本。"""
        if node is None:
            return

        if isinstance(node, self.NavigableString):
            text = str(node).strip()
            if text:
                out.append(text)
            return

        name = getattr(node, 'name', None)
        if not name:
            return

        if name in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
            level = int(name[1])
            prefix = '#' * level + ' '
            text = node.get_text(separator=' ', strip=True)
            if text:
                out.append(f"{prefix}{text}")
                out.append("")

        elif name == 'p':
            # 递归子节点（让 <a> 的 "text (url)" 格式生效），再合并成一段
            sub = []
            for child in node.children:
                # 先把临时列表递归填好，再取内容
                tmp = []
                self._extract_blocks(child, tmp, depth)
                sub.extend(tmp)
            text = ' '.join(s.strip() for s in sub if s.strip())
            if text:
                out.append(text)
                out.append("")

        elif name in ('pre', 'code'):
            text = node.get_text(strip=False)
            if text.strip():
                out.append("```")
                out.append(text.strip())
                out.append("```")
                out.append("")

        elif name == 'blockquote':
            text = node.get_text(separator=' ', strip=True)
            if text:
                for line in text.split('\n'):
                    out.append(f"> {line.strip()}")
                out.append("")

        elif name == 'li':
            text = node.get_text(separator=' ', strip=True)
            if text:
                indent = "  " * depth
                out.append(f"{indent}- {text}")

        elif name in ('ul', 'ol'):
            for child in node.find_all('li', recursive=False):
                self._extract_blocks(child, out, depth + 1)
            out.append("")

        elif name == 'table':
            self._table_to_markdown(node, out)

        elif name == 'a':
            href = node.get('href', '')
            text = node.get_text(separator=' ', strip=True)
            if text and href:
                out.append(f"{text} ({href})")
            elif text:
                out.append(text)

        elif name in ('section', 'article', 'main', 'div', 'td', 'th', 'tr'):
            # 容器类：递归子节点
            for child in node.children:
                self._extract_blocks(child, out, depth)
        else:
            # 其他标签：尝试抽纯文本
            for child in node.children:
                self._extract_blocks(child, out, depth)

    # ── 表格转 Markdown ──
    def _table_to_markdown(self, table_node, out: list):
        rows = table_node.find_all('tr')
        if not rows:
            return

        md_rows = []
        max_cols = 0
        for tr in rows:
            cells = tr.find_all(['td', 'th'])
            row_text = [c.get_text(separator=' ', strip=True).replace('\n', ' ') for c in cells]
            md_rows.append(row_text)
            max_cols = max(max_cols, len(row_text))

        if max_cols == 0:
            return

        # 补齐空单元格
        for row in md_rows:
            while len(row) < max_cols:
                row.append('')

        # 至少 2 行才有表头
        if len(md_rows) >= 2:
            header = md_rows[0]
            separator = ['---'] * max_cols
            out.append('| ' + ' | '.join(header) + ' |')
            out.append('| ' + ' | '.join(separator) + ' |')
            for row in md_rows[1:]:
                out.append('| ' + ' | '.join(row) + ' |')
            out.append("")
        elif len(md_rows) == 1:
            # 单行表格：逐单元格列出
            for i, cell in enumerate(md_rows[0]):
                out.append(f"- {cell}")
            out.append("")


# ═══════════════════════════════════════════════════════════════
#  XLSX 解析器 ★ 优先级 P2（openpyxl 已装）
# ═══════════════════════════════════════════════════════════════

class XLSXParser(DocumentParser):
    """Excel (.xlsx) 文档解析器（openpyxl）。

    设计：
      - 逐 sheet 处理，sheet 名作为一级标题。
      - 自动检测表头行：遍历前 3 行，选非空单元格最多的那行做表头。
      - 数据行 → 每一行生成 "列1: 值1, 列2: 值2, ..." 的结构化语句，
        便于向量库按单元格内容精确召回。
      - 合并单元格向下/向右填充值（openpyxl 对 merged cells 只存左上角值）。
    """

    def __init__(self):
        try:
            from openpyxl import load_workbook
            self.load_workbook = load_workbook
        except ImportError:
            raise ImportError("请安装 openpyxl: pip install openpyxl")

    def parse(self, file_content: bytes, filename: str) -> str:
        wb = self.load_workbook(filename=BytesIO(file_content), data_only=True)
        text_parts = []

        for sheet in wb.worksheets:
            lines = self._parse_sheet(sheet)
            if lines:
                text_parts.append(f"## Sheet: {sheet.title}")
                text_parts.extend(lines)
                text_parts.append("")

        # 关 workbook（释放文件句柄）
        try:
            wb.close()
        except Exception:
            pass

        return self._clean_text("\n".join(text_parts))

    # ── 单 sheet 处理 ──
    def _parse_sheet(self, sheet) -> list:
        # 1. 读取所有非空行，填充合并单元格
        rows = self._read_sheet_with_merged(sheet)
        if len(rows) < 2:
            return []

        # 2. 自动检测表头（前 3 行里非空 cell 最多的）
        header_idx = self._detect_header_row(rows[:3])

        header = rows[header_idx]
        data_rows = rows[header_idx + 1:]

        # 3. 过滤空数据行
        data_rows = [r for r in data_rows if any(v not in (None, '') for v in r)]
        if not data_rows:
            return []

        lines = []

        # 4. 表头摘要
        header_text = " | ".join(
            str(h).strip() if h is not None else f"列{i+1}"
            for i, h in enumerate(header)
        )
        lines.append(f"表头: {header_text}")
        lines.append("")

        # 5. 逐数据行 → "列名: 值" 对
        for row_num, row in enumerate(data_rows, start=header_idx + 2):
            pairs = []
            for i, val in enumerate(row):
                if val is None or val == '':
                    continue
                col_name = header[i] if i < len(header) and header[i] not in (None, '') else f"列{i+1}"
                pairs.append(f"{col_name}: {self._fmt_cell(val)}")
            if pairs:
                lines.append(f"行{row_num}: " + ", ".join(pairs))

        return lines

    # ── 填充合并单元格 ──
    def _read_sheet_with_merged(self, sheet) -> list:
        # 先读所有 cell
        all_rows = []
        for row in sheet.iter_rows(values_only=False):
            row_vals = [(c.value, c.row, c.column) for c in row]
            all_rows.append(row_vals)

        # 建纯值矩阵
        n_rows = sheet.max_row or 0
        n_cols = sheet.max_column or 0
        matrix = [[None] * n_cols for _ in range(n_rows)]
        for r_idx, row in enumerate(all_rows):
            for col_idx, (val, _, _) in enumerate(row):
                if col_idx < n_cols and r_idx < n_rows:
                    matrix[r_idx][col_idx] = val

        # 展开合并单元格
        for merged_range in sheet.merged_cells.ranges:
            min_r, max_r = merged_range.min_row - 1, merged_range.max_row - 1
            min_c, max_c = merged_range.min_col - 1, merged_range.max_col - 1
            # 取左上角值
            top_val = matrix[min_r][min_c]
            if top_val is None:
                continue
            for r in range(min_r, max_r + 1):
                for c in range(min_c, max_c + 1):
                    if matrix[r][c] is None:
                        matrix[r][c] = top_val

        return matrix

    # ── 表头检测 ──
    @staticmethod
    def _detect_header_row(first_rows: list) -> int:
        """在前几行里找非空单元格最多的那行当表头。"""
        best_idx = 0
        best_count = 0
        for i, row in enumerate(first_rows):
            cnt = sum(1 for v in row if v not in (None, ''))
            if cnt > best_count:
                best_count = cnt
                best_idx = i
        return best_idx

    # ── 单元格值格式化 ──
    @staticmethod
    def _fmt_cell(val) -> str:
        if val is None:
            return ''
        # 日期时间 → 简化成字符串
        if hasattr(val, 'strftime'):
            return val.strftime('%Y-%m-%d %H:%M')
        # 浮点数去尾部零
        if isinstance(val, float) and val.is_integer():
            return str(int(val))
        return str(val).strip()


# ═══════════════════════════════════════════════════════════════
#  CSV 解析器 ★ 优先级 P3（pandas 已装）
# ═══════════════════════════════════════════════════════════════

class CSVParser(DocumentParser):
    """CSV / TSV 文档解析器（pandas + csv 嗅探）。

    自动 sniff 分隔符（逗号 / 分号 / tab / 竖线），
    识别 BOM（UTF-8 / UTF-16），处理注释行。
    表头行 → 逐行 "列: 值" 格式化，与 XLSXParser 风格统一。
    """

    def parse(self, file_content: bytes, filename: str) -> str:
        # 1. 编码：先 BOM 再 sniff meta，再自动降级
        raw = file_content
        if raw.startswith(b'\xef\xbb\xbf'):
            text = raw[3:].decode('utf-8')
        elif raw.startswith(b'\xff\xfe') or raw.startswith(b'\xfe\xff'):
            text = raw.decode('utf-16', errors='ignore')
        else:
            text = self._decode_auto(raw)

        # 2. 嗅探分隔符
        sample = text[:4096]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=',;\t|')
            delim = dialect.delimiter
        except csv.Error:
            delim = ','

        # 3. 跳过注释行/空行（保留前几行样本）
        lines = [
            ln for ln in text.splitlines()
            if ln.strip() and not ln.lstrip().startswith('#')
        ]
        if not lines:
            return ""

        # 4. 用 pandas 读（自动处理表头）
        try:
            import pandas as pd
            from io import StringIO

            df = pd.read_csv(
                StringIO('\n'.join(lines)),
                sep=delim,
                engine='python',
                on_bad_lines='skip',
                dtype=str,  # 全按字符串，保留身份证/手机号等
            )
            return self._format_dataframe(df, os.path.basename(filename))
        except Exception as e:
            logger.warning("[dsh][csv] pandas 读失败(%s): %s → 降级手工解析", filename, e)
            return self._fallback_parse(lines, delim, filename)

    # ── pandas 格式化 ──
    def _format_dataframe(self, df, filename: str) -> str:
        text_parts = [f"## 文件名: {filename}"]

        # 表头
        header = [str(c).strip() for c in df.columns]
        text_parts.append("表头: " + " | ".join(header))
        text_parts.append("")

        # 逐行
        for row_num, (_, row) in enumerate(df.iterrows(), start=2):
            pairs = []
            for col_name, val in row.items():
                val_str = str(val).strip()
                # pd.isna 只能在 pandas 已 import 的情况下用，否则用 str(val) == 'nan' 兜底
                try:
                    import pandas as _pd
                    if _pd.isna(val) or val_str == '':
                        continue
                except ImportError:
                    if val_str in ('nan', 'None', ''):
                        continue
                pairs.append(f"{col_name}: {val_str}")
            if pairs:
                text_parts.append(f"行{row_num}: " + ", ".join(pairs))

        return self._clean_text("\n".join(text_parts))

    # ── 手工降级 ──
    def _fallback_parse(self, lines: list, delim: str, filename: str) -> str:
        header = [h.strip() for h in lines[0].split(delim)]
        text_parts = [f"## 文件名: {filename}", "表头: " + " | ".join(header), ""]

        for row_num, line in enumerate(lines[1:], start=2):
            vals = [v.strip() for v in line.split(delim)]
            pairs = []
            for i, v in enumerate(vals):
                if not v:
                    continue
                col = header[i] if i < len(header) else f"列{i+1}"
                pairs.append(f"{col}: {v}")
            if pairs:
                text_parts.append(f"行{row_num}: " + ", ".join(pairs))

        return self._clean_text("\n".join(text_parts))


# ═══════════════════════════════════════════════════════════════
#  PPTX 解析器 ★ 优先级 P1（python-pptx 已装）
# ═══════════════════════════════════════════════════════════════

class PPTXParser(DocumentParser):
    """PowerPoint (.pptx) 文档解析器（python-pptx）。

    逐 slide 抽取：
      - 标题占位符 → `## Slide N: {title}`
      - 普通文本框 → 逐 paragraph
      - 表格 → Markdown
      - 演讲者备注（notes_slide.notes_text_frame）
    .ppt（旧二进制格式）不支持。
    """

    def __init__(self):
        try:
            from pptx import Presentation
            self.Presentation = Presentation
        except ImportError:
            raise ImportError("请安装 python-pptx: pip install python-pptx")

    def parse(self, file_content: bytes, filename: str) -> str:
        prs = self.Presentation(BytesIO(file_content))
        text_parts = []

        text_parts.append(f"# {os.path.basename(filename)}")
        text_parts.append("")

        for slide_idx, slide in enumerate(prs.slides, start=1):
            slide_lines = self._parse_slide(slide, slide_idx)
            if slide_lines:
                text_parts.extend(slide_lines)
                text_parts.append("")

        return self._clean_text("\n".join(text_parts))

    def _parse_slide(self, slide, slide_idx: int) -> list:
        lines = []
        slide_has_title = False
        title_text = ""

        for shape in slide.shapes:
            # 标题占位符 → 提取
            if shape.is_placeholder and shape.placeholder_format.idx == 0:
                if shape.has_text_frame and shape.text_frame.text.strip():
                    title_text = shape.text_frame.text.strip()
                    slide_has_title = True
                    continue

            # 普通文本框
            if shape.has_text_frame:
                for para in shape.text_frame.paragraphs:
                    text = para.text.strip()
                    if text:
                        lines.append(text)

            # 表格
            if shape.has_table:
                table_lines = self._table_to_text(shape.table)
                lines.extend(table_lines)

        # 备注页
        notes_text = ""
        try:
            if slide.has_notes_slide:
                notes = slide.notes_slide.notes_text_frame.text.strip()
                if notes and notes != "":
                    notes_text = notes
        except Exception:
            pass

        # 组装标题
        header = f"## Slide {slide_idx}"
        if title_text:
            header += f": {title_text}"
        lines.insert(0, header)

        if notes_text:
            lines.append("")
            lines.append(f"*备注: {notes_text}*")

        return lines

    def _table_to_text(self, table) -> list:
        """pptx 表格 → Markdown 表格（复用 HTMLParser 风格）。"""
        rows = []
        for row in table.rows:
            cells = [cell.text.strip().replace('\n', ' ') for cell in row.cells]
            rows.append(cells)

        if len(rows) < 2:
            # 单行或空 → 列清单
            out = []
            for r in rows:
                for c in r:
                    if c:
                        out.append(f"- {c}")
            return out

        header = rows[0]
        max_cols = len(header)
        for r in rows:
            max_cols = max(max_cols, len(r))
        for r in rows:
            while len(r) < max_cols:
                r.append('')

        out = [
            '| ' + ' | '.join(header) + ' |',
            '| ' + ' | '.join(['---'] * max_cols) + ' |',
        ]
        for r in rows[1:]:
            out.append('| ' + ' | '.join(r) + ' |')
        return out


# ═══════════════════════════════════════════════════════════════
#  解析器工厂（统一注册）
# ═══════════════════════════════════════════════════════════════

class DocumentParserFactory:
    """文档解析器工厂。

    所有解析器类都在这里统一注册。新增格式只需：
      1. 在本文件里实现一个继承 DocumentParser 的类
      2. 把扩展名 → 类 映射加到下方 _PARSERS
    """

    # ═══════════════════════════════════════════════════
    #  扩展名 → 解析器类映射
    # ═══════════════════════════════════════════════════
    _PARSERS = {
        # ── PDF ──
        ".pdf": PDFParser,

        # ── Word ──
        ".docx": DOCXParser,
        # .doc（旧二进制）暂不支持，需 mammoth/libreoffice 重依赖

        # ── 纯文本（多编码自动降级）─
        ".txt": TXTParser,
        ".md": TXTParser,
        ".rst": TXTParser,
        ".log": TXTParser,
        ".json": TXTParser,
        ".xml": TXTParser,
        ".yaml": TXTParser,
        ".yml": TXTParser,
        ".toml": TXTParser,
        ".ini": TXTParser,
        ".conf": TXTParser,

        # ── 结构化格式 ──
        ".html": HTMLParser,
        ".htm": HTMLParser,
        ".csv": CSVParser,
        ".tsv": CSVParser,
        ".xlsx": XLSXParser,
        ".xlsm": XLSXParser,
        ".pptx": PPTXParser,
        # .ppt（旧二进制）不支持
    }

    # 快捷分类（外部按需查询）
    CATEGORIES = {
        "pdf": [".pdf"],
        "word": [".docx"],
        "powerpoint": [".pptx"],
        "excel": [".xlsx", ".xlsm"],
        "structured-text": [".html", ".htm", ".csv", ".tsv"],
        "plain-text": [
            ".txt", ".md", ".rst", ".log",
            ".json", ".xml", ".yaml", ".yml",
            ".toml", ".ini", ".conf",
        ],
    }

    @classmethod
    def get_parser(cls, file_extension: str) -> Optional[DocumentParser]:
        """获取对应扩展名的解析器实例。"""
        ext = file_extension.lower()
        parser_class = cls._PARSERS.get(ext)
        if parser_class:
            try:
                return parser_class()
            except ImportError as e:
                logger.warning("[dsh][parser] %s 依赖缺失: %s", ext, e)
                return None
        return None

    @classmethod
    def parse_file(cls, file_content: bytes, filename: str) -> str:
        """解析文件。依赖缺失时抛 ImportError，不支持时抛 ValueError。"""
        ext = os.path.splitext(filename)[1]
        parser = cls.get_parser(ext)

        if parser is None:
            if ext.lower() in cls._PARSERS:
                raise ImportError(
                    f"{ext} 解析器依赖缺失。请按报错提示安装依赖。"
                )
            supported = ", ".join(sorted(cls._PARSERS.keys()))
            raise ValueError(
                f"不支持的文件格式: {ext}，支持: {supported}"
            )

        return parser.parse(file_content, filename)

    @classmethod
    def supported_formats(cls) -> List[str]:
        """返回所有支持的扩展名（按字典序）。"""
        return sorted(cls._PARSERS.keys())

    @classmethod
    def formats_by_category(cls) -> dict:
        """按分类返回扩展名映射（UI/文档展示用）。"""
        return dict(cls.CATEGORIES)
