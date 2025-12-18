# -*- coding: utf-8 -*-
import os
from dotenv import load_dotenv

# 加载 .env 文件
load_dotenv()

# ========= 1. 必填配置 =========
CONF_BASE = os.getenv("CONF_BASE", "https://your-domain.atlassian.net/wiki")
CONF_USER = os.getenv("CONF_USER", "your-email@example.com")
CONF_TOKEN = os.getenv("CONF_TOKEN", "")
CONF_SPACE = os.getenv("CONF_SPACE", "SPACEKEY")
JIRA_BASE_URL = os.getenv("JIRA_BASE_URL", "https://your-domain.atlassian.net")

FS_BASE = "https://open.feishu.cn/open-apis"
FS_APP_ID = os.getenv("FS_APP_ID", "")
FS_APP_SEC = os.getenv("FS_APP_SEC", "")
WIKI_ROOT = os.getenv("WIKI_ROOT", "")
FS_UPLOAD_FOLDER = os.getenv("FS_UPLOAD_FOLDER", "")
FS_WIKI_SPACE_ID = os.getenv("FS_WIKI_SPACE_ID", "")

# Docx 后处理配置
# NOTE: “文本绘图”组件的 component_type_id 可能随租户不同而变化。
FS_DOCX_TEXT_DRAWING_COMPONENT_TYPE_ID = "blk_631fefbbae02400430b8f9f4"

# 断点 & 日志
CHECKPOINT = "checkpoint.json"
MIGRATION_STATE = "migration_state.json"
LOG_FILE = "migrate.log"

# 创建附件目录
os.makedirs("att", exist_ok=True)