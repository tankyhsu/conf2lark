# -*- coding: utf-8 -*-
import requests
from config import CONF_BASE, CONF_TOKEN
from utils import log

# ========= 2. 会话 =========
conf_session = requests.Session()
# 改为 Bearer Token 认证
conf_session.headers.update({"Authorization": f"Bearer {CONF_TOKEN}"})

def get_page_info(page_id):
    """获取单个页面的详情（标题、HTML、附件）"""
    url = (
        f"{CONF_BASE}/rest/api/content/{page_id}"
        f"?expand=body.storage,children.attachment"
    )
    log(f"[DEBUG] Fetching page info: {page_id}")
    r = conf_session.get(url)
    if r.status_code != 200:
        log(f"[ERROR] Failed to get page {page_id}: {r.status_code}")
        return None
    data = r.json()
    
    title = data["title"]
    html = data["body"]["storage"]["value"]
    atts = [a["_links"]["download"] + "&api_token=" + CONF_TOKEN
            for a in data["children"]["attachment"]["results"]]
    
    return (page_id, title, html, atts)

def get_child_pages(page_id):
    """获取指定页面的所有直接子页面 ID"""
    children = []
    start = 0
    while True:
        url = (
            f"{CONF_BASE}/rest/api/content/{page_id}/child/page"
            f"?limit=50&start={start}"
        )
        r = conf_session.get(url)
        if r.status_code != 200:
            log(f"[ERROR] Failed to get children for {page_id}: {r.status_code}")
            break
        data = r.json()
        if "results" not in data:
            break
        
        for p in data["results"]:
            children.append(int(p["id"]))
        
        if data["size"] < 50:
            break
        start += 50
    return children

def crawl_children(root_id):
    """递归抓取根页面及其所有子页面
    返回列表: [(pid, title, html, parent_id, atts), ...]"""
    all_pages = []
    
    # 1. 获取当前页面信息
    info = get_page_info(root_id)
    if not info:
        return []
    
    # info 是 (pid, title, html, atts)，我们需要在结果中加入 parent_id
    # 但对于根节点，parent_id 实际上在迁移时用不到（或者映射到 root），
    # 在递归中我们需要知道谁是父节点。
    # 这里我们稍作调整，crawl_children 负责递归，但需要传递 parent_id 给子节点。
    
    # 为了保持接口简单，我们使用一个内部递归函数
    def _recruit(current_id, parent_id):
        page_data = get_page_info(current_id)
        if not page_data:
            return
        
        pid, title, html, atts = page_data
        all_pages.append((pid, title, html, parent_id, atts))
        
        # 2. 获取子页面并递归
        children_ids = get_child_pages(current_id)
        for child_id in children_ids:
            _recruit(child_id, current_id)

    _recruit(root_id, 0) # 0 表示根页面的父级（在迁移逻辑中会被处理为 WIKI_ROOT）
    return all_pages
