# Confluence → 飞书知识库 单页面迁移工具

## 功能
- 只迁移指定 Confluence 页面及其所有子页面
- 自动断点续跑、失败重试
- **附件嵌入**：附件直接嵌入飞书文档 (File Block)，不再冗余上传至云空间文件夹
- **Mermaid 支持**：Confluence `mermaid-macro` 会转换为飞书云文档的「文本绘图」组件（可渲染 Mermaid 各类图）
- 评论追加（如有实现）

## 一、安装依赖
```bash
python -m pip install -U requests html2text tqdm tenacity beautifulsoup4
```

## 二、配置 6 个变量（脚本顶部）
| 变量 | 获取方式 |
|---|---|
| CONF_BASE | Confluence 域名，如 `https://xxx.atlassian.net/wiki` |
| CONF_USER | 你的 Confluence 登录邮箱 |
| CONF_TOKEN | [API Token](https://id.atlassian.com/manage-profile/security/api-tokens) |
| CONF_SPACE | 空间 KEY（地址栏 `/spaces/KEY/home`） |
| FS_APP_ID / FS_APP_SEC | [飞书自建应用](https://open.feishu.cn/app) 凭证，需开通 Wiki+Drive 权限 |
| WIKI_ROOT | 飞书知识库根节点 node_token（地址栏 `/wiki/xxx` 的 xxx） |

**注意：飞书应用权限要求**
请确保应用具备以下权限范围 (Scopes)：
- `docx:document` (创建及编辑新版文档)
- `docs:document.media:upload` (上传图片和附件到云文档中)
- `drive:drive` (查看、评论、编辑和管理云空间所有文件 - 用于基础操作)
- `wiki:wiki` (知识库相关权限)

## 三、运行
```bash
# 只迁移 page_id=123456789 及其子页面
python conf2lark.py --root 123456789 --space SPACEKEY

# 默认会根据 `migration_state.json` 跳过已成功页面，失败页面可重试
python conf2lark.py --root 123456789 --space SPACEKEY

# 只重试历史失败的页面
python conf2lark.py --root 123456789 --space SPACEKEY --retry-failed

# 忽略状态文件，全量重跑（可能重复创建新节点）
python conf2lark.py --root 123456789 --space SPACEKEY --force
```

## 四、输出
- `migration_state.json`: 迁移状态文件（断点/映射/失败原因/重试次数），用于断点续跑与失败重试。
- `migrate.log`: 详细运行日志。
- `att/`: 附件下载临时目录。脚本运行过程中会下载附件到此，**迁移完成后可手动删除**。
- `migration_report.csv`: 汇总报表（每页一行，记录当前最终状态与映射关系）。

## 五、迁移说明
- **附件处理**：Confluence 附件会被下载并作为素材上传嵌入到飞书文档的 File Block 中。
- **占位符**：为了确保定位准确，原文档中的附件位置会保留 `[[FILE_BLOCK:filename]]` / `[[IMAGE_FILE:filename]]` 文本占位符；素材块插入后脚本会尽力清理占位符文本块。
- **Mermaid（文本绘图）**：
  - Confluence 的 `ac:structured-macro ac:name="mermaid-macro"` 会先转成 `[[MERMAID_ADDON_n]]` 占位符。
  - 导入 Docx 后在 post-process 阶段，通过 Docx Block API 插入 `block_type=40` 的 `add_ons`（即「文本绘图」组件），并写入 `record.data` 为原始 Mermaid 源码，让飞书侧渲染（支持 Mermaid 各类语法：flowchart/sequence/class/state/er/gantt/pie/mindmap 等）。
  - 该组件的 `component_type_id` 在不同租户可能不同；本项目当前使用在某租户中观测到的 `blk_631fefbbae02400430b8f9f4`。如需迁移到其它租户，请先在飞书文档里手工插入一个「文本绘图」块，再用 `GET /docx/v1/documents/{doc_token}/blocks` 找到 `block_type=40` 并取其 `component_type_id` 替换。
- **表格与宏**：HTML 表格会尝试转换为 Markdown 表格，复杂宏（DrawIO/Gliffy）会保留占位文字，需后续手工处理。

---

## 推荐：SiliconFlow 免费 AI 模型

如果你在使用 AI 相关的开发工具，推荐 [SiliconFlow（硅基流动）](https://siliconflow.cn)，提供多种免费模型（向量嵌入、OCR、LLM 等）。

通过推荐链接注册可获得额外赠送额度：**https://cloud.siliconflow.cn/i/UzI0F3Xv**

<img src="siliconflow-qr.png" alt="SiliconFlow 二维码" width="200">
