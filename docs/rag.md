# RAG 知识库

## 核心模块

| 模块 | 职责 |
|---|---|
| `rag/service/facade.py` | LocalRAGService 门面（入库/检索/问答） |
| `rag/vector_store.py` | FAISS 向量存储 |
| `rag/bm25_store.py` | BM25 关键词检索（混合检索用） |
| `rag/document_parser.py` | PDF/DOCX/TXT 解析 |
| `rag/pdf_router.py` | PDF 解析器路由（pdf_fast / docling） |
| `rag/text_chunker.py` | 文本切分 |
| `rag/contextualizer.py` | 块级摘要/关键词（RAG 质量增强） |
| `rag/entity/` | 实体提取 + 规范化 |
| `rag/structure/` | 字段分类 + 结构化解析 |
| `rag/retrieval.py` | 混合检索编排 |
| `rag/query_rewriter.py` | 查询重写 |
| `core/resource/store.py` | 多模态资源管理（图片/附件） |

---

## 入库流程

```
LocalRAGService.add_file(filename, content)
  │
  ├─ 1. vector_store.file_exists(filename) → 已存在则跳过
  ├─ 2. DocumentParserFactory.parse_file() → 纯文本
  │     ├─ PDF → pdf_router 路由（pdf_fast_parser 或 docling）
  │     ├─ DOCX → python-docx
  │     └─ TXT → 直接读取
  │
  ├─ 3. TextChunker.chunk_text(text) → chunks[]
  │     └─ 默认 token 256 + overlap 32
  │
  ├─ 4. ResourceManager.ingest(content, filename, doc_id)
  │     └─ 提取图片/附件，存 metadata
  │
  ├─ 5. vector_store.add_documents(chunks, filenames, metadata)
  │     └─ metadata: chunk_id / document_id / source_filename / resource_ids
  │
  ├─ 6. resource_manager.repository.link_chunks(chunk_ids, resource_ids)
  │
  └─ 失败 → 回滚 resource_manager.delete_source(filename)
```

---

## 检索流程

```
LocalRAGService.search(query, top_k)
  │
  ├─ vector_store.search(query, top_k)
  │     ├─ query_rewriter.rewrite(query)
  │     ├─ BM25 + FAISS 混合（retrieval.py 编排）
  │     └─ 按 document_id 分组去重
  │
  └─ resource_manager.enrich_search_results(results)
        └─ 按 metadata.chunk_id 查关联资源
```

---

## 问答流程

```
LocalRAGService.query_stream(message, top_k, use_rag)
  │
  ├─ 1. search(query, top_k) → results[]
  ├─ 2. _build_context(results)
  │     ├─ 拼来源标题 + 文本
  │     └─ 关联资源用 [[asset:<id>]] 占位符
  │
  ├─ 3. SSE 先推送 resources 事件
  │     yield {type: "resources", resources: [...]}
  │
  ├─ 4. ModelScopeLLM.stream_generate(prompt)
  │     └─ yield text chunks
  │
  └─ 5. resolve_asset_tags(final_text, retrieved_resources)
        └─ 只替换本次检索返回的资源 ID，防止模型编造 URL
```

---

## 文档解析器对比

| 解析器 | 依赖 | 对应扩展名 | 说明 |
|---|---|---|---|
| **PDFParser** | `pypdf`（退 `PyPDF2`） | `.pdf` | 逐页 extract_text，供 legacy 路径 |
| **DoclingParser** | `docling-core` + `pymupdf` | `.pdf`（主流程） | 版面分析 + 标题层级 + 表格 + 图像 OCR；5 阶段短路降级 |
| **TXTParser** | 无（纯标准库） | `.txt` `.md` `.json` `.xml` `.yaml` `.yml` `.toml` `.ini` `.conf` `.log` `.rst` | 多编码自动降级（utf-8 → gbk → gb18030 → big5） |
| **DOCXParser** | `python-docx` | `.docx` | 段落 + 表格单元格 |
| **HTMLParser** ★ | `beautifulsoup4` + `lxml` | `.html` `.htm` | **P0 优先级**：噪声剥离 + 标题层级 + 表格 Markdown + 链接格式化 |
| **CSVParser** | `pandas`（降级纯 csv） | `.csv` `.tsv` | sniff 分隔符 + BOM + 注释跳过 + 表头感知 |
| **XLSXParser** | `openpyxl` | `.xlsx` `.xlsm` | 多 sheet + 合并单元格填充 + 自动表头检测 |
| **PPTXParser** | `python-pptx` | `.pptx` | 逐 slide 抽取 + 表格 Markdown + 演讲者备注 |

> `.doc`（旧二进制 Word）暂不支持，需 `mammoth` 或 `libreoffice` 重依赖，列为 P4 远期。

### 路由策略（ingest.py）

```
.pdf                          → DoclingParser.parse_to_chunks()
.txt/.md/.json/.xml/.yaml/... → DocumentParserFactory + TextChunker
.html/.htm                    → HTMLParser（语义块抽取 + 噪声剥离）
.csv/.tsv                     → CSVParser（表头感知）
.xlsx/.xlsm                   → XLSXParser（多 sheet + 合并单元格）
.pptx                         → PPTXParser（逐 slide + 备注）
.docx                         → DOCXParser
```

---

## 向量存储（FAISS）

- 索引文件：`data/capability_index/faiss.index` + `records.json`
- Embedding：默认 `sentence-transformers/all-MiniLM-L6-v2`（英文）/ `BAAI/bge-small-zh-v1.5`（中文混合检索）
- 持久化：save_index / load_index
- 缓存：BM25 cache 在 `data/bm25_cache/`

---

## BM25 + FAISS 混合检索

`rag/bm25_store.py::rrf_fuse`：
1. FAISS 向量检索（余弦相似度）
2. BM25 关键词检索
3. Reciprocal Rank Fusion（RRF）融合

---

## 实体提取与规范化

`rag/entity/`：
- `extractor.py`：从文本中提取人名、地名、组织名、日期、数字
- `normalizer.py`：同义实体合并（如 "IBM" → "International Business Machines"）
- `types.py`：Entity dataclass

---

## 结构化解析

`rag/structure/`：
- `field_classifier.py`：判断文本块属于哪个字段（标题/正文/表格/引用）
- `parser.py`：按字段类型结构化输出
- `corrector.py`：字段边界修正

---

## 数据目录

```
data/
├── capability_index/     # FAISS 索引（能力/MCP server 检索）
│   ├── faiss.index
│   └── records.json
├── bm25_cache/           # BM25 缓存
├── resources/index.jsonl # 资源索引
├── mcp_intent_index/     # MCP 意图索引
├── config.json           # 运行时配置
└── .trash/_index.json    # 回收站
```
