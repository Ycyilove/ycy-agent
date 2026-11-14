# 内置工具清单（T4 完成态，68 个）

## 感知（read）
- `read_file` `read_file_lines` `list_files` `get_file_info`
- `read_csv` `read_excel`
- `read_pdf`（`ocr=True` 走 easyocr）`read_pdf_metadata` `read_docx` `read_docx_tables` `read_pptx`
- `read_image`（base64 供 LLM 多模态）
- `download` `extract_html` `read_json_url` `http_get`
- `search_content`（`context_lines`）`search_files`
- `search_knowledge` `knowledge_stats` `list_knowledge_sources` `list_knowledge_resources` `get_knowledge_resource`
- `read_tool_result`

## 操作（write/edit）
- `write_file` `edit_file`（`replace_all`）`apply_patch`（原子多 hunk）
- `write_csv` `write_excel` `edit_excel` `add_excel_sheet`
- `write_pdf` `write_docx` `edit_docx` `write_pptx`
- `convert_file_format` `create_directory` `move_file` `rename_file` `delete_file`（trash）`restore_file`
- `merge_pdfs` `split_pdf`

## 执行（run）
- `run_python_code`（Docker 沙箱）
- `run_shell`（白名单前缀 + 审批）
- `run_tests`（pytest/npm/cargo/go）

## 验证（verify）
- `git_status` `git_diff` `git_commit`
- `lint`（ruff/eslint/mypy）
- `check_url_status`

## 网络
- `http_get` `http_post` `http_put` `http_delete`

## 数据库
- `mysql_connect` `mysql_query` `mysql_execute` `mysql_show_tables` `mysql_describe_table` `mysql_show_databases` `mysql_count`

## 时间
- `calculate_time_difference` `add_time` `get_current_time`（zoneinfo）`format_timestamp` `calculate_age`

## 审批分级
- `high`：`run_shell` `git_commit` `mysql_execute` `run_python_code`
- `medium`：`write_file` `edit_file` `apply_patch` `write_pdf` `write_pptx` `run_tests` `write_excel` `edit_excel` `add_excel_sheet` `write_docx` `edit_docx` `convert_file_format` `move_file` `rename_file` `delete_file` `restore_file` `merge_pdfs` `split_pdf` `mysql_connect` `mysql_query` `http_post` `http_put`
- `safe`：其余

## 工具面演进
- T1：目录重构（`tools_def/` → `tools/builtin/<domain>/`），8 个改名
- T2：补 `run_shell` `apply_patch` `read_image` + `run_tests` 扩展
- T3：补 `write_pdf` `write_pptx` `read_pptx` `git_*` `lint` + 小改进
- T4：`to_openai_tools(shortlist)` + 文档 + 元测试