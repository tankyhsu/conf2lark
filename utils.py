# -*- coding: utf-8 -*-
import time
import csv
import os
import json
from tqdm import tqdm
from config import LOG_FILE, MIGRATION_STATE

REPORT_FILE = "migration_report.csv"

def log(msg):
    tqdm.write(msg)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}\n")

def load_state(state_path=MIGRATION_STATE):
    if not os.path.exists(state_path):
        return {}
    try:
        with open(state_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception as e:
        log(f"[WARN] Failed to load state file {state_path}: {e}")
        return {}

def save_state(state, state_path=MIGRATION_STATE):
    try:
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except Exception as e:
        log(f"[WARN] Failed to save state file {state_path}: {e}")

def update_state_record(
    state,
    confluence_id,
    *,
    title="",
    feishu_token="",
    docx_token="",
    conf_parent_id=0,
    feishu_parent_token="",
    status="",
    error_msg="",
    stage="",
    mermaid_token_map=None,
):
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    key = str(int(confluence_id))
    prev = state.get(key) if isinstance(state.get(key), dict) else {}
    attempts = int(prev.get("attempts") or 0)
    if status in ("SUCCESS", "FAILED"):
        attempts += 1

    state[key] = {
        "confluence_id": int(confluence_id),
        "title": title or prev.get("title", ""),
        "feishu_token": feishu_token or prev.get("feishu_token", ""),
        "docx_token": docx_token or prev.get("docx_token", ""),
        "conf_parent_id": int(conf_parent_id) if conf_parent_id is not None else int(prev.get("conf_parent_id") or 0),
        "feishu_parent_token": feishu_parent_token or prev.get("feishu_parent_token", ""),
        "status": status or prev.get("status", ""),
        "error_msg": error_msg or ("" if status == "SUCCESS" else prev.get("error_msg", "")),
        "stage": stage or prev.get("stage", ""),
        "mermaid_token_map": mermaid_token_map if mermaid_token_map is not None else prev.get("mermaid_token_map", None),
        "attempts": attempts,
        "updated_at": now,
    }
    return state

def write_report_from_state(state, report_path=REPORT_FILE):
    """
    Write a one-row-per-page summary report (not append-only).
    """
    headers = ["confluence_id", "title", "feishu_token", "docx_token", "conf_parent_id", "feishu_parent_token", "status", "stage", "error_msg", "attempts", "updated_at"]
    rows = []
    for k, rec in (state or {}).items():
        if not isinstance(rec, dict):
            continue
        rows.append([
            rec.get("confluence_id") or int(k),
            rec.get("title", ""),
            rec.get("feishu_token", ""),
            rec.get("docx_token", ""),
            rec.get("conf_parent_id", 0),
            rec.get("feishu_parent_token", ""),
            rec.get("status", ""),
            rec.get("stage", ""),
            rec.get("error_msg", ""),
            rec.get("attempts", 0),
            rec.get("updated_at", ""),
        ])
    rows.sort(key=lambda r: int(r[0]))

    with open(report_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(headers)
        writer.writerows(rows)
