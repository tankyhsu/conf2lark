# 设计：占位符后处理（可扩展、健壮、少重复）

## 背景与现状
当前迁移流程是：
1. `markdown_converter.py`：把 Confluence 宏/附件位置转换成文本占位符（例如 `[[IMAGE_FILE:...]]`、`[[FILE_BLOCK:...]]`、`[[MERMAID_ADDON_n]]`），并将 Mermaid 源码通过 `file_token_map["mermaid_token_map"]` 传给后处理。
2. `conf2lark.py`：导入 Markdown 成 Docx 后调用 `post_process_blocks(doc_token, file_token_map)`。
3. `feishu_client.py`：遍历 Docx blocks，识别占位符并通过 Block API 插入真实块（图片、文件、文本绘图），最后清理占位符。

我们已经踩过的坑：
- Docx block 扁平列表 `list_document_blocks()` 的顺序不保证是文档顺序；必须用 `get_block_children()` 才能稳定算插入 index。
- 表格单元格常将多个 `text_run` 合并到同一个 text block，删除整块会误删真实文本；清理必须“只移除 token”而不是删 block（除非纯占位符）。
- 文本更新在该租户需要 `update_text + style + fields`；错误使用 `replace_text` 会导致占位符残留。
- 组件类块（Mermaid 文本绘图）不是 code block，而是 `block_type=40 add_ons`，且 `component_type_id` 可能租户不同。

## 目标
1. **健壮性**：插入位置稳定、清理不误删文本、接口差异可适配。
2. **可扩展性**：新增占位符类型（比如 PlantUML、Callout、Tip、更多 add_ons）不用复制粘贴一堆插入/清理逻辑。
3. **减少重复**：统一“解析 token → 计算插入位置 → 插入 children → 更新/清理文本”的套路。

非目标：
- 不在本次重写为“完全不用占位符、全量 Docx API 构建文档”（成本高、回归风险大）。

## 抽象：BlockNavigator + PlaceholderHandler

### BlockNavigator（操作文档树的薄封装）
职责：
- 获取 parent 的真实 children 顺序：`children_ids = get_block_children(doc, parent_id)`
- 根据 block_id 找到 index（真实顺序）：`index = children_ids.index(block_id)`
- 在某个 index 插入 children：`POST /blocks/{parent}/children`（统一 wrapper）
- 更新 text block 内容：统一 `update_text`（并允许未来按租户/接口差异切换策略）
- 删除占位符-only block：优先 update 为 ZWSP，失败再 batch_delete（可配置）

建议接口（伪代码）：
```py
class BlockNavigator:
  def children(self, parent_id) -> list[str]
  def index_of(self, parent_id, block_id) -> int
  def insert_after(self, parent_id, after_block_id, children_payloads: list[dict]) -> list[str]
  def set_text(self, block_id, text: str) -> bool
  def remove_block(self, parent_id, block_id) -> bool  # batch_delete
```

### PlaceholderHandler（每类占位符的业务规则）
职责：
- 在一个 text block 的 `full_text` 中找出相关 token（可能多个）
- 生成需要插入的 block payload（可能要上传素材再 patch）
- 生成清理策略（replace token / 清空 / 删除）

建议接口（伪代码）：
```py
class PlaceholderHandler:
  name: str
  def find_tokens(full_text) -> list[Token]
  def materialize(tokens, context) -> list[InsertOp]  # 上传、构造 payload
  def cleanup(full_text, tokens) -> str  # 返回清理后的 text（保留其它内容）
```

## 统一处理流程（post_process_blocks）
对每个 `block_type==2` 的 text block：
1. `full_text = _block_text(block)`
2. 按注册顺序跑 handlers（Mermaid add_ons、Image、File、…）：
   - `tokens = handler.find_tokens(full_text)`
   - 若 tokens 非空：用 `BlockNavigator.insert_after(parent_id, block_id, payloads)` 插入
   - 计算 `remaining_text = handler.cleanup(full_text, tokens)`（只移除 token）
   - 若 remaining_text 仍有内容：`set_text(block_id, remaining_text)`
   - 否则：`set_text(block_id, "")`（ZWSP），必要时 fallback delete
   - `continue`（避免一个 block 被重复处理多次造成顺序错乱）

关键点：
- **插入 index** 永远基于 `get_block_children()` 的真实顺序。
- **清理** 默认只 replace token，不删除整块（除非“纯占位符”且更新失败）。
- **多 token** 支持（同一 block 内多个图片/文件/mermaid）。

## 可配置项
建议迁移到 `config.py` 或新建 `post_process_config.py`：
- `TEXT_DRAWING_COMPONENT_TYPE_ID`（当前是 `blk_631fefbbae02400430b8f9f4`）
- 文本更新策略：`UPDATE_TEXT_STYLE_DEFAULT`、`UPDATE_TEXT_FIELDS_DEFAULT`
- 清理策略：placeholder-only 时 “ZWSP 优先 / 删除优先”

## 分步落地计划
1. 抽出 `BlockNavigator`：先只包装 `children/index/insert_after/set_text/remove_block`，保持现有逻辑不变。
2. 抽出 `Handler`：先从 Mermaid 迁移到 handler（因为已是 token-map 驱动），再迁移 Image/File。
3. 合并为统一循环：一个 text block 只计算一次 `full_text`，并且只在 handler 里做 token 解析。
4. 配置化：把 `component_type_id` 与 text update 默认参数移到 `config.py`。
5. 小范围回归：用 `./venv/bin/python3 conf2lark.py --root 232343684 --space CEDTMOS` 验证：
   - Mermaid 块顺序正确
   - 表格单元格混排文本不丢失
   - 不残留 `[[IMAGE_FILE]]/[[FILE_BLOCK]]/[[MERMAID_ADDON]]`

