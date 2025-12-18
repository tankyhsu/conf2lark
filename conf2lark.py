#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Confluence to 飞书知识库 个人级迁移脚本（单页面+子页面版）
用法：
    python conf2lark.py --root 123456789 --space ABC
    说明：只迁移 page_id=123456789 及其所有子页面，空间KEY=ABC
依赖：
    pip install requests html2text tqdm tenacity beautifulsoup4
"""

import os
import json
import time
import argparse
from tqdm import tqdm

# Import modules
from config import CHECKPOINT, MIGRATION_STATE, WIKI_ROOT, FS_UPLOAD_FOLDER, CONF_SPACE
from utils import log, load_state, save_state, update_state_record, write_report_from_state
from confluence_client import crawl_children
import confluence_client
from markdown_converter import process_page
from feishu_client import (
    upload_file,
    import_file,
    post_process_blocks,
    create_wiki_node,
    move_wiki_node,
    get_docx_token_from_wiki_node
)

# ========= 6. 主循环 =========
def main():
    # 命令行参数解析
    parser = argparse.ArgumentParser(description="Confluence 单页面+子页面迁移到飞书知识库")
    parser.add_argument("--root", type=int, required=True, help="根页面 ID（只迁该页及子页面）")
    parser.add_argument("--space", type=str, default=CONF_SPACE, help="Confluence 空间 KEY（可选，覆盖脚本默认值）")
    parser.add_argument("--retry-failed", action="store_true", help="只重试历史失败的页面（SUCCESS/未尝试的页面跳过）")
    parser.add_argument("--force", action="store_true", help="忽略状态文件，全量重跑（可能重复创建新节点）")
    args = parser.parse_args()

    # 状态文件（断点/映射/失败重试）
    state = load_state(MIGRATION_STATE)

    # 兼容旧 checkpoint.json：若 state 为空且 checkpoint 存在，则导入成功映射
    if (not state) and os.path.exists(CHECKPOINT):
        try:
            saved = json.load(open(CHECKPOINT, encoding="utf-8"))
            if isinstance(saved, dict):
                for k, v in saved.items():
                    if v:
                        update_state_record(
                            state,
                            int(k),
                            feishu_token=v,
                            status="SUCCESS",
                            error_msg="",
                            stage="IMPORTED_FROM_CHECKPOINT",
                        )
                save_state(state, MIGRATION_STATE)
                log(f"[INFO] Imported {len(state)} records from legacy {CHECKPOINT} into {MIGRATION_STATE}")
            elif isinstance(saved, list):
                log("[WARN] 发现旧版 Checkpoint (List)，无法恢复 token 映射；建议删除 checkpoint.json 后重跑。")
        except Exception as e:
            log(f"[WARN] Failed to import legacy checkpoint: {e}")

    log(f"开始拉取空间 {args.space} 中以 {args.root} 为根的页面树...")
    pages = crawl_children(args.root)
    log(f"共拿到 {len(pages)} 页（含子页面）")

    for pid, title, html, parent_id, atts in tqdm(pages, desc="迁移"):
        pid_key = str(int(pid))
        prev = state.get(pid_key) if isinstance(state.get(pid_key), dict) else None
        prev_status = (prev or {}).get("status")
        prev_token = (prev or {}).get("feishu_token")
        prev_docx = (prev or {}).get("docx_token")

        if args.force:
            pass
        elif args.retry_failed:
            if prev_status != "FAILED":
                continue
        else:
            # Default: skip successful pages; retry failed/unattempted
            if prev_status == "SUCCESS" and prev_token:
                # Backfill docx_token by querying wiki node if missing.
                if not prev_docx:
                    try:
                        docx_token = get_docx_token_from_wiki_node(prev_token)
                        update_state_record(state, pid, docx_token=docx_token, stage="HYDRATED_DOCX", status="", error_msg="")
                        save_state(state, MIGRATION_STATE)
                        write_report_from_state(state)
                        prev_docx = docx_token
                    except Exception as e:
                        log(f"[WARN] Failed to hydrate docx_token for node {prev_token}: {e}")

                # Keep metadata fresh even when skipping.
                parent_node = WIKI_ROOT
                if parent_id:
                    parent_rec = state.get(str(int(parent_id)))
                    if isinstance(parent_rec, dict) and parent_rec.get("status") == "SUCCESS" and parent_rec.get("feishu_token"):
                        parent_node = parent_rec["feishu_token"]
                update_state_record(
                    state,
                    pid,
                    title=title,
                    conf_parent_id=parent_id,
                    feishu_parent_token=parent_node,
                    status="",  # keep previous status, do not count as an attempt
                    error_msg="",
                )
                continue
            
        # 如果 parent_id 在 mapping 中，且为 WIKI_ROOT (旧版残留)，
        # 或者 parent_id 根本不在 mapping 中（且不是 root 的父级 0）
        # 那么子页面也会挂在 WIKI_ROOT。
        # 只要 mapping 正常记录了 token，就能正确挂载。

        try:
            # Always parse page content to (a) refresh title (b) regenerate mermaid token map
            # and (c) ensure attachments exist locally (download skipped if already present).
            title, md, upload_folder, file_token_map = process_page((pid, title, html, 0, atts))
            mermaid_token_map = (file_token_map or {}).get("mermaid_token_map") if isinstance(file_token_map, dict) else None

            # Determine parent wiki node
            parent_node = WIKI_ROOT
            if parent_id:
                parent_rec = state.get(str(int(parent_id)))
                if isinstance(parent_rec, dict) and parent_rec.get("status") == "SUCCESS" and parent_rec.get("feishu_token"):
                    parent_node = parent_rec["feishu_token"]

            # Reuse existing docx_token to avoid duplicating documents on retry.
            docx_token = prev_docx
            if (not args.force) and docx_token:
                update_state_record(
                    state,
                    pid,
                    title=title,
                    docx_token=docx_token,
                    conf_parent_id=parent_id,
                    feishu_parent_token=parent_node,
                    stage="REUSE_DOCX",
                    mermaid_token_map=mermaid_token_map,
                    status="",
                    error_msg="",
                )
            else:
                # Upload + import to Docx
                md_filename = f"temp_{pid}.md"
                with open(md_filename, "w", encoding="utf-8") as f:
                    f.write(md)

                log(f"[INFO] Uploading Markdown source for page {pid} (size: {os.path.getsize(md_filename)} bytes)...")
                md_file_token = upload_file(md_filename, f"{title}.md", upload_folder)
                os.remove(md_filename)

                docx_token = import_file("md", md_file_token, upload_folder)
                update_state_record(
                    state,
                    pid,
                    title=title,
                    docx_token=docx_token,
                    conf_parent_id=parent_id,
                    feishu_parent_token=parent_node,
                    stage="IMPORTED",
                    mermaid_token_map=mermaid_token_map,
                    status="",
                    error_msg="",
                )
                save_state(state, MIGRATION_STATE)
                write_report_from_state(state)

            # Post-process blocks (idempotent; safe to rerun)
            try:
                # Prefer mermaid map stored in state if present (allows resume even if process_page changes)
                effective_map = mermaid_token_map
                stored = state.get(pid_key)
                if isinstance(stored, dict) and stored.get("mermaid_token_map"):
                    effective_map = stored.get("mermaid_token_map")
                post_process_blocks(docx_token, {"mermaid_token_map": effective_map} if effective_map else {})
                update_state_record(state, pid, stage="POST_PROCESSED", status="", error_msg="")
                save_state(state, MIGRATION_STATE)
                write_report_from_state(state)
            except Exception as e:
                update_state_record(
                    state,
                    pid,
                    title=title,
                    docx_token=docx_token,
                    conf_parent_id=parent_id,
                    feishu_parent_token=parent_node,
                    stage="POST_PROCESS_FAILED",
                    status="FAILED",
                    error_msg=str(e),
                )
                save_state(state, MIGRATION_STATE)
                write_report_from_state(state)
                raise

            # Move to wiki node if not already mapped
            node_token = (prev or {}).get("feishu_token")
            if (not args.force) and node_token and (prev or {}).get("status") == "SUCCESS":
                # Already successfully moved
                pass
            elif (not args.force) and node_token and (prev or {}).get("status") != "SUCCESS":
                # Node exists from a previous attempt; do not create a new one.
                update_state_record(state, pid, stage="REUSE_NODE", status="", error_msg="")
            else:
                node_token = create_wiki_node(title, None, parent_node, obj_token=docx_token)
                update_state_record(state, pid, feishu_token=node_token, stage="MOVED", status="", error_msg="")
            
            # EXPLICIT MOVE IF NEEDED
            # Since move_docs_to_wiki seems to ignore parent_node often, we enforce it here.
            # Only if we expected a specific parent that is NOT the default WIKI_ROOT (unless root page)
            if parent_node != WIKI_ROOT:
                 move_wiki_node(node_token, parent_node)
            
            # Update state
            update_state_record(
                state,
                pid,
                title=title,
                feishu_token=node_token,
                docx_token=docx_token,
                conf_parent_id=parent_id,
                feishu_parent_token=parent_node,
                status="SUCCESS",
                error_msg="",
                stage="DONE",
            )
            save_state(state, MIGRATION_STATE)
            write_report_from_state(state)
                
            time.sleep(0.5)
        except Exception as e:
            log(f"[ERROR] 页面 {pid} {title} 迁移失败: {e}")
            # Failure state
            parent_node = WIKI_ROOT
            if parent_id:
                parent_rec = state.get(str(int(parent_id)))
                if isinstance(parent_rec, dict) and parent_rec.get("status") == "SUCCESS" and parent_rec.get("feishu_token"):
                    parent_node = parent_rec["feishu_token"]
            update_state_record(
                state,
                pid,
                title=title,
                feishu_token="",
                docx_token=(prev or {}).get("docx_token", ""),
                conf_parent_id=parent_id,
                feishu_parent_token=parent_node,
                status="FAILED",
                error_msg=str(e),
                stage=(prev or {}).get("stage", "FAILED"),
            )
            save_state(state, MIGRATION_STATE)
            write_report_from_state(state)
            import traceback
            traceback.print_exc()

    # Final state/report write (idempotent)
    save_state(state, MIGRATION_STATE)
    write_report_from_state(state)
    log("全部完成！")

if __name__ == "__main__":
    main()
