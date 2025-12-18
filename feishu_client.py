# -*- coding: utf-8 -*-
import os
import json
import time
import re
import requests
import mimetypes
from tenacity import retry, stop_after_attempt, wait_fixed
from config import FS_BASE, FS_APP_ID, FS_APP_SEC, FS_WIKI_SPACE_ID, WIKI_ROOT, FS_DOCX_TEXT_DRAWING_COMPONENT_TYPE_ID
from utils import log

@retry(stop=stop_after_attempt(3), wait=wait_fixed(2))
def get_fs_token():
    log("[INFO] Getting Feishu tenant_access_token...")
    url = f"{FS_BASE}/auth/v3/tenant_access_token/internal"
    r = requests.post(url, json={"app_id": FS_APP_ID, "app_secret": FS_APP_SEC})
    if r.status_code != 200:
        log(f"[ERROR] Failed to get Feishu token: {r.text}")
    r.raise_for_status()
    token = r.json()["tenant_access_token"]
    log(f"[INFO] Got Feishu token: {token[:10]}...")
    return token

def fs_header():
    return {"Authorization": "Bearer " + get_fs_token()}

@retry(stop=stop_after_attempt(3), wait=wait_fixed(3))
def upload_file(path, name, parent_folder_token):
    size = os.path.getsize(path)
    url = f"{FS_BASE}/drive/v1/files/upload_prepare"
    # 使用传入的文件夹 token
    payload = {"file_name": name, "parent_type": "explorer", "parent_node": parent_folder_token, "size": size}
    r = requests.post(url, headers=fs_header(), json=payload)
    if r.status_code != 200:
        log(f"[ERROR] Upload prepare failed: {r.text}")
    r.raise_for_status()
    result = r.json()
    upload_id = result["data"]["upload_id"]
    block_size = result["data"]["block_size"]
    
    with open(path, "rb") as f:
        for seq in range(0, (size + block_size - 1) // block_size):
            chunk = f.read(block_size)
            r_part = requests.post(f"{FS_BASE}/drive/v1/files/upload_part",
                          headers=fs_header(),
                          files={"file": chunk},
                          data={"upload_id": upload_id, "seq": seq, "size": len(chunk)})
            if r_part.status_code != 200:
                 log(f"[ERROR] Upload part failed: {r_part.text}")
            r_part.raise_for_status()
            
    r_finish = requests.post(f"{FS_BASE}/drive/v1/files/upload_finish",
                      headers=fs_header(),
                      json={"upload_id": upload_id, "block_num": (size + block_size - 1) // block_size})
    if r_finish.status_code != 200:
        log(f"[ERROR] Upload finish failed: {r_finish.text}")
    r_finish.raise_for_status()
    return r_finish.json()["data"]["file_token"]

@retry(stop=stop_after_attempt(3), wait=wait_fixed(3))
def create_folder(folder_name, parent_token):
    log(f"[INFO] Creating folder '{folder_name}' in {parent_token}")
    url = f"{FS_BASE}/drive/v1/files/create_folder"
    data = {
        "name": folder_name,
        "folder_token": parent_token
    }
    r = requests.post(url, headers=fs_header(), json=data)
    r.raise_for_status()
    return r.json()["data"]["token"]

@retry(stop=stop_after_attempt(5), wait=wait_fixed(2))
def check_import_status(ticket):
    url = f"{FS_BASE}/drive/v1/import_tasks/{ticket}"
    r = requests.get(url, headers=fs_header())
    if r.status_code != 200:
        log(f"[ERROR] Check import status failed: {r.text}")
    r.raise_for_status()
    return r.json()["data"]["result"] # {job_status: 0, token: "..."}

def import_file(file_extension, file_token, point):
    """
    file_extension: md, html, etc.
    file_token: 上传后的文件 token
    point: 挂载点（父文件夹 token），用于存放生成的 docx
    """
    log(f"[INFO] Importing file {file_token} as {file_extension} to {point}")
    url = f"{FS_BASE}/drive/v1/import_tasks"
    data = {
        "file_extension": file_extension,
        "file_token": file_token,
        "type": "docx",
        "point": {"mount_type": 1, "mount_key": point} # 1=mount to folder
    }
    r = requests.post(url, headers=fs_header(), json=data)
    if r.status_code != 200:
        log(f"[ERROR] Import task failed: {r.text}")
        r.raise_for_status()
    
    ticket = r.json()["data"]["ticket"]
    
    # 轮询状态
    import time
    for _ in range(30): # 最多等待60秒
        res = check_import_status(ticket)
        status = res["job_status"]
        if status == 0: # 成功
            log(f"[INFO] Import success: {res['token']}")
            return res["token"]
        elif status in [1, 2]: # 初始化或处理中
            time.sleep(2)
            continue
        else: # 失败
            raise Exception(f"Import failed with status {status}")
    raise Exception("Import timeout")

def upload_image_material(file_path, image_block_id):
    url = f"{FS_BASE}/drive/v1/medias/upload_all"
    
    filename = os.path.basename(file_path)
    files = {'file': (filename, open(file_path, 'rb'), mimetypes.guess_type(filename)[0] or 'application/octet-stream')}
    data = {
        'file_name': filename,
        'parent_type': 'docx_image',
        'parent_node': image_block_id, # CRUCIAL: parent_node is the image_block_id
        'size': os.path.getsize(file_path)
    }
    
    r = requests.post(url, headers=fs_header(), files=files, data=data)
    if r.status_code != 200 or r.json().get('code') != 0:
        raise Exception(f"Upload image material failed: {r.text}")
    return r.json()['data']['file_token']

def update_image_block_material(doc_token, block_id, img_material_token):
    url = f"{FS_BASE}/docx/v1/documents/{doc_token}/blocks/{block_id}"
    payload = {
        "replace_image": {
            "token": img_material_token
        }
    }
    r = requests.patch(url, headers=fs_header(), json=payload)
    if r.status_code != 200:
        raise Exception(f"Update image block material failed: {r.text}")

@retry(stop=stop_after_attempt(3), wait=wait_fixed(3))
def upload_file_material(file_block_id, file_path):
    """
    上传文件作为文档素材 (New Strategy)
    API: POST /drive/v1/medias/upload_all
    parent_type="docx_file", parent_node=file_block_id
    """
    url = f"{FS_BASE}/drive/v1/medias/upload_all"
    
    filename = os.path.basename(file_path)
    files = {'file': (filename, open(file_path, 'rb'), mimetypes.guess_type(filename)[0] or 'application/octet-stream')}
    data = {
        'file_name': filename,
        'parent_type': 'docx_file', # Key parameter
        'parent_node': file_block_id, # Changed from doc_token to file_block_id
        'size': os.path.getsize(file_path)
    }
    
    log(f"[INFO] Uploading file material {filename} to block {file_block_id}...")
    r = requests.post(url, headers=fs_header(), files=files, data=data)
    
    if r.status_code != 200:
        log(f"[ERROR] Upload file material failed: {r.text}")
    r.raise_for_status()
    
    return r.json()["data"]["file_token"]

def update_file_block_token(doc_token, block_id, file_token):
    """
    更新 File Block 的 token
    API: PATCH /docx/v1/documents/:document_id/blocks/:block_id
    """
    url = f"{FS_BASE}/docx/v1/documents/{doc_token}/blocks/{block_id}"
    payload = {
        "replace_file": {
            "token": file_token
        }
    }
    r = requests.patch(url, headers=fs_header(), json=payload)
    if r.status_code != 200:
         raise Exception(f"Update file block token failed: {r.text}")

def check_wiki_task(task_id):
    url = f"{FS_BASE}/wiki/v2/tasks/{task_id}?task_type=move"
    for _ in range(30):
        r = requests.get(url, headers=fs_header())
        if r.status_code != 200:
            log(f"[WARN] Check wiki task failed: {r.text}")
            time.sleep(2)
            continue
        
        data = r.json().get("data", {})
        task = data.get("task", {})
        move_results = task.get("move_result", [])
        
        if not move_results:
            time.sleep(1)
            continue
            
        result = move_results[0]
        status = result.get("status")
        msg = result.get("status_msg", "").lower()
        
        if status == 0: # Success
            return result["node"]["node_token"]
        elif "processing" in msg or "pending" in msg:
            log(f"[INFO] Wiki move processing... (status={status})")
            time.sleep(2)
            continue
        else: # Fail
            raise Exception(f"Wiki move failed: {msg} (status={status})")
        
        time.sleep(1)
    raise Exception("Wiki move timeout")

def move_docs_to_wiki(obj_token, parent_node):
    log(f"[INFO] Moving {obj_token} to Wiki Node {parent_node} (Space: {FS_WIKI_SPACE_ID})...")
    url = f"{FS_BASE}/wiki/v2/spaces/{FS_WIKI_SPACE_ID}/nodes/move_docs_to_wiki"
    data = {
        "parent_node_token": parent_node,
        "node_type": "origin",
        "obj_type": "docx",
        "obj_token": obj_token
    }
    r = requests.post(url, headers=fs_header(), json=data)
    if r.status_code != 200:
        log(f"[ERROR] Move docs to wiki failed: {r.text}")
    r.raise_for_status()
    
    resp_json = r.json()
    data_field = resp_json.get("data", {})
    task_id = data_field.get("task_id")
    
    if task_id:
        return check_wiki_task(task_id)
    elif "node" in data_field and "node_token" in data_field["node"]:
        # Synchronous success or different response structure
        node_token = data_field["node"]["node_token"]
        log(f"[INFO] Move docs to wiki completed synchronously. Node token: {node_token}")
        return node_token
    elif "wiki_token" in data_field:
        # Synchronous success with wiki_token
        node_token = data_field["wiki_token"]
        log(f"[INFO] Move docs to wiki completed synchronously. Wiki token: {node_token}")
        return node_token
    else:
        log(f"[ERROR] Unexpected response from move_docs_to_wiki: {r.text}")
        raise Exception(f"Failed to get task_id or node_token from response: {r.text}")

def list_document_blocks(doc_token):
    blocks = []
    page_token = ""
    url = f"{FS_BASE}/docx/v1/documents/{doc_token}/blocks"
    while True:
        params = {"page_size": 500}
        if page_token:
            params["page_token"] = page_token
        
        r = requests.get(url, headers=fs_header(), params=params)
        if r.status_code != 200:
            log(f"[WARN] List blocks failed: {r.text}")
            break
            
        data = r.json().get("data", {})
        items = data.get("items", [])
        blocks.extend(items)
        
        page_token = data.get("page_token")
        if not page_token:
            break
    return blocks

def get_block_children(doc_token, block_id):
    """
    Get all children block IDs of a specific block.
    API: GET /docx/v1/documents/:document_id/blocks/:block_id/children
    """
    url = f"{FS_BASE}/docx/v1/documents/{doc_token}/blocks/{block_id}/children"
    children_ids = []
    page_token = ""
    while True:
        params = {"page_size": 500}
        if page_token:
            params["page_token"] = page_token
        
        r = requests.get(url, headers=fs_header(), params=params)
        if r.status_code != 200:
            log(f"[WARN] Get block children failed: {r.text}")
            break
            
        data = r.json().get("data", {})
        # Response shape varies across versions:
        # - {"data":{"children":["blk1","blk2"],"page_token":...}}
        # - {"data":{"items":[{"block_id":"blk1"},...],"page_token":...}}
        raw_items = data.get("children")
        if raw_items is None:
            raw_items = data.get("items", [])

        if isinstance(raw_items, list) and raw_items:
            if isinstance(raw_items[0], dict):
                for it in raw_items:
                    bid = (it or {}).get("block_id") or (it or {}).get("id")
                    if bid:
                        children_ids.append(bid)
            else:
                children_ids.extend(raw_items)
        elif isinstance(raw_items, list):
            # empty list
            pass
        else:
            log(f"[WARN] Unexpected children payload shape: {data}")
        
        page_token = data.get("page_token")
        if not page_token:
            break
    return children_ids

def batch_delete_block_children(doc_token, parent_id, start_index, end_index):
    """
    Batch delete children blocks from a parent block.
    API: DELETE /docx/v1/documents/:document_id/blocks/:block_id/children/batch_delete
    NOTE: The method is actually POST, not DELETE, according to Feishu docs for batch operations usually, 
    but the official doc says: DELETE /docx/v1/documents/:document_id/blocks/:block_id/children/batch_delete
    Wait, the user example showed `client.docx.v1.document_block_children.batch_delete`.
    Let's check the raw API path. It is often POST for batch delete.
    Checking Feishu Open Platform docs...
    Path: DELETE /open-apis/docx/v1/documents/:document_id/blocks/:block_id/children/batch_delete
    Body: {"start_index": ..., "end_index": ...}
    """
    url = f"{FS_BASE}/docx/v1/documents/{doc_token}/blocks/{parent_id}/children/batch_delete"
    payload = {
        "start_index": start_index,
        "end_index": end_index
    }
    # The OpenAPI for batch delete is inconsistent across versions; POST is commonly accepted.
    # Be resilient by trying POST first, then falling back to DELETE.
    r = requests.post(url, headers=fs_header(), json=payload)
    if r.status_code != 200:
        r2 = requests.delete(url, headers=fs_header(), json=payload)
        if r2.status_code != 200:
            log(f"[WARN] Batch delete block children failed (POST): {r.text}")
            log(f"[WARN] Batch delete block children failed (DELETE): {r2.text}")
            return False
    return True

def create_image_block(image_token):
    return {
        "block_type": 27,
        "image": {
            "token": image_token
        }
    }

def create_file_block(file_token, filename=None):
    block = {
        "block_type": 23,
        "file": {
            "token": file_token
        }
    }
    # Only add name and view_type if token is present (not an empty block creation)
    if file_token and filename:
        block["file"]["name"] = filename
        block["file"]["view_type"] = 2
    return block

def create_text_drawing_block(mermaid_code):
    # "文本绘图" in Feishu docs is represented as an add_ons block.
    # component_type_id observed from existing documents in this tenant.
    record = json.dumps(
        {"data": mermaid_code, "theme": "default", "view": "codeChart"},
        ensure_ascii=False,
    )
    return {
        "block_type": 40,
        "add_ons": {
            "component_id": "",
            "component_type_id": FS_DOCX_TEXT_DRAWING_COMPONENT_TYPE_ID,
            "record": record,
        },
    }

def delete_block(doc_token, block_id):
    """
    Delete a block.
    API: DELETE /docx/v1/documents/:document_id/blocks/:block_id
    """
    url = f"{FS_BASE}/docx/v1/documents/{doc_token}/blocks/{block_id}"
    log(f"[DEBUG] Deleting block: {url}")
    r = requests.delete(url, headers=fs_header())
    log(f"[DEBUG] Delete block response: {r.status_code} - {r.text}")
    
    if r.status_code != 200:
        # If block not found (e.g. already deleted or merged), treat as success or warn
        try:
            resp_json = r.json()
            if resp_json.get("code") == 40400: # Example code for not found
                 log(f"[WARN] Block {block_id} not found during deletion (might be already gone).")
                 return True
        except:
            pass # If JSON decode fails, just fall through to log text
            
        log(f"[WARN] Failed to delete block {block_id}: {r.text}")
        # Do not raise exception, just log and continue. 
        # This prevents the main process from crashing if deletion fails.
        # Do not raise exception, just log and continue. 
        # This prevents the main process from crashing if deletion fails.
        return False
    return True

def _cleanup_placeholder_text_block(doc_token, block_id, parent_id, placeholder_text, full_block_text, text_elements):
    """
    Best-effort cleanup for the original placeholder text block.
    Prefer deleting the block directly (does not require a correct parent->children mapping).
    If the placeholder is embedded in other text, try to remove just the placeholder when safe.
    """
    # Prefer not to use single-block delete: it is not available in some deployments (404 page not found).
    # Use batch delete + fallback to in-place text replacement.
    if full_block_text.strip() == placeholder_text:
        try:
            if parent_id:
                current_children = get_block_children(doc_token, parent_id)
                if block_id in current_children:
                    idx = current_children.index(block_id)
                    if batch_delete_block_children(doc_token, parent_id, idx, idx + 1):
                        return True
        except Exception as e:
            log(f"[WARN] Batch delete cleanup failed for block {block_id}: {e}")

        # Fallback: replace the placeholder text with empty (will become a ZWSP)
        return update_text_block(doc_token, block_id, "")

    # If placeholder is mixed with other text, try to only remove the placeholder.
    # This may flatten formatting, so only do it when the block is a simple single text_run.
    if placeholder_text in full_block_text and len(text_elements) == 1 and "text_run" in (text_elements[0] or {}):
        new_text = full_block_text.replace(placeholder_text, "")
        return update_text_block(doc_token, block_id, new_text)

    # Last resort: attempt batch delete if parent_id is available and block is still findable.
    try:
        if parent_id:
            current_children = get_block_children(doc_token, parent_id)
            if block_id in current_children:
                idx = current_children.index(block_id)
                return batch_delete_block_children(doc_token, parent_id, idx, idx + 1)
    except Exception as e:
        log(f"[WARN] Placeholder cleanup fallback failed for block {block_id}: {e}")
    return False

def _block_text(block):
    if not block or block.get("block_type") != 2:
        return ""
    elements = block.get("text", {}).get("elements", []) or []
    parts = []
    for el in elements:
        tr = (el or {}).get("text_run")
        if tr and isinstance(tr, dict):
            parts.append(tr.get("content", ""))
    return "".join(parts)

def _cleanup_placeholder_by_refetch(doc_token, placeholder_text):
    """
    Some operations (e.g. inserting blocks) may change the block tree, so the original block_id may no longer
    be present in the parent's children list. Refetch and clean up based on placeholder text.
    """
    blocks = list_document_blocks(doc_token)
    for b in blocks:
        if b.get("block_type") != 2:
            continue
        text = _block_text(b)
        if placeholder_text not in text:
            continue

        b_id = b.get("block_id")
        p_id = b.get("parent_id")
        elements = b.get("text", {}).get("elements", []) or []

        # If it's pure placeholder, try batch delete.
        if text.strip() == placeholder_text:
            try:
                if p_id:
                    children = get_block_children(doc_token, p_id)
                    if b_id in children:
                        idx = children.index(b_id)
                        if batch_delete_block_children(doc_token, p_id, idx, idx + 1):
                            return True
            except Exception as e:
                log(f"[WARN] Refetch batch delete failed for block {b_id}: {e}")

            # Fallback: wipe content (ZWSP)
            return update_text_block(doc_token, b_id, "")

        # If mixed content, best-effort remove placeholder by text replacement (may drop formatting).
        if len(elements) == 1 and "text_run" in (elements[0] or {}):
            if update_text_block(doc_token, b_id, text.replace(placeholder_text, "")):
                return True
    return False

def update_text_block(doc_token, block_id, new_text):
    # NOTE: Feishu uses update_text (not replace_text) for text blocks in this tenant,
    # and requires both style + fields.
    content_to_send = new_text if (new_text or "").strip() else "\u200b"
    payload = {
        "update_text": {
            "elements": [
                {
                    "text_run": {
                        "content": content_to_send
                    }
                }
            ],
            # Minimal style (required by API). Existing style will be retained by Feishu for unspecified fields.
            "style": {
                "align": 1,
                "folded": False
            },
            # fields is an enum list; 1 updates text elements (content).
            "fields": [1]
        }
    }
    r = requests.patch(
        f"{FS_BASE}/docx/v1/documents/{doc_token}/blocks/{block_id}",
        headers=fs_header(),
        json=payload,
    )
    if r.status_code != 200:
        log(f"[WARN] Failed to update text block {block_id}: {r.text}")
        return False
    return True

class BlockNavigator:
    def __init__(self, doc_token):
        self.doc_token = doc_token

    def children(self, parent_id):
        return get_block_children(self.doc_token, parent_id)

    def index_of(self, parent_id, block_id):
        children_ids = self.children(parent_id)
        return children_ids.index(block_id)

    def insert_children(self, parent_id, index, children_payloads):
        url = f"{FS_BASE}/docx/v1/documents/{self.doc_token}/blocks/{parent_id}/children"
        payload = {"children": children_payloads, "index": index}
        r = requests.post(url, headers=fs_header(), json=payload)
        if r.status_code != 200:
            raise Exception(f"Insert children failed: {r.text}")
        data = r.json().get("data", {})
        children = data.get("children", [])
        return [c.get("block_id") for c in children if isinstance(c, dict)]

    def insert_children_raw(self, parent_id, index, children_payloads):
        url = f"{FS_BASE}/docx/v1/documents/{self.doc_token}/blocks/{parent_id}/children"
        payload = {"children": children_payloads, "index": index}
        r = requests.post(url, headers=fs_header(), json=payload)
        if r.status_code != 200:
            raise Exception(f"Insert children failed: {r.text}")
        data = r.json().get("data", {})
        children = data.get("children", [])
        return children if isinstance(children, list) else []

    def insert_after(self, parent_id, after_block_id, children_payloads):
        index = self.index_of(parent_id, after_block_id)
        return self.insert_children(parent_id, index + 1, children_payloads)

    def insert_after_raw(self, parent_id, after_block_id, children_payloads):
        index = self.index_of(parent_id, after_block_id)
        return self.insert_children_raw(parent_id, index + 1, children_payloads)

    def set_text(self, block_id, text):
        return update_text_block(self.doc_token, block_id, text)

    def delete_child_block(self, parent_id, block_id):
        try:
            idx = self.index_of(parent_id, block_id)
        except ValueError:
            return False
        return batch_delete_block_children(self.doc_token, parent_id, idx, idx + 1)

class MermaidAddonHandler:
    name = "mermaid_addon"

    def __init__(self, token_map):
        self.token_map = token_map or {}

    def find_tokens(self, text):
        if not self.token_map or "MERMAID_ADDON_" not in text:
            return []
        tokens = re.findall(r"\[\[MERMAID_ADDON_\d+\]\]", text)
        return [t for t in tokens if t in self.token_map]

    def build_children_payloads(self, tokens):
        return [create_text_drawing_block(self.token_map[t]) for t in tokens]

    def cleanup_text(self, text, tokens):
        remaining = text
        for t in tokens:
            remaining = remaining.replace(t, "")
        return remaining

class AttachmentPlaceholderHandler:
    name = "attachments"
    _token_re = re.compile(r"\[\[(IMAGE_FILE|FILE_BLOCK):(.+?)\]\]")

    def find_tokens(self, text):
        return [
            {"kind": m.group(1), "filename": m.group(2), "token": m.group(0)}
            for m in self._token_re.finditer(text)
        ]

    def process(self, nav, parent_id, anchor_block_id, tokens):
        """
        Insert blocks for tokens in appearance order by chaining insertions after the latest inserted block.
        Returns a set of token strings that were successfully materialized and can be removed from the text.
        """
        succeeded = set()
        current_anchor = anchor_block_id

        for t in tokens:
            kind = t["kind"]
            filename = t["filename"]
            token = t["token"]
            local_path = f"att/{filename}"

            if not os.path.exists(local_path):
                log(f"[WARN] Local file not found for {kind} placeholder: {local_path}")
                continue

            if kind == "IMAGE_FILE":
                inserted_ids = nav.insert_after(parent_id, current_anchor, [create_image_block("")])
                if not inserted_ids:
                    continue
                new_image_block_id = inserted_ids[0]
                img_material_token = upload_image_material(local_path, new_image_block_id)
                update_image_block_material(nav.doc_token, new_image_block_id, img_material_token)
                log(f"[INFO] Inserted image block {new_image_block_id} for {filename}")
                succeeded.add(token)
                current_anchor = new_image_block_id
                continue

            if kind == "FILE_BLOCK":
                inserted_children = nav.insert_after_raw(parent_id, current_anchor, [create_file_block("")])
                if not inserted_children:
                    continue

                view_block = inserted_children[0] if isinstance(inserted_children[0], dict) else {}
                view_block_id = view_block.get("block_id")
                nested = view_block.get("children") or []
                if not view_block_id or not nested:
                    log(f"[ERROR] Unexpected file block insert response for {filename}: {json.dumps(view_block, ensure_ascii=False)[:500]}")
                    continue
                actual_file_block_id = nested[0]

                file_token = upload_file_material(actual_file_block_id, local_path)
                update_file_block_token(nav.doc_token, actual_file_block_id, file_token)
                log(f"[INFO] Inserted file block {view_block_id} for {filename}")
                succeeded.add(token)
                current_anchor = view_block_id
                continue

        return succeeded

    def cleanup_text(self, text, succeeded_tokens):
        remaining = text
        for token in succeeded_tokens:
            remaining = remaining.replace(token, "")
        return remaining
def post_process_blocks(doc_token, file_token_map):
    log(f"[INFO] Post-processing blocks for doc {doc_token}...")
    blocks = list_document_blocks(doc_token)
    nav = BlockNavigator(doc_token)

    mermaid_token_map = {}
    if isinstance(file_token_map, dict):
        mermaid_token_map = file_token_map.get("mermaid_token_map") or {}
    mermaid_handler = MermaidAddonHandler(mermaid_token_map)
    attachment_handler = AttachmentPlaceholderHandler()
    
    for block in blocks:
        block_id = block["block_id"]
        block_type = block["block_type"]
        
        # Check Text Blocks (type 2)
        if block_type == 2:
            text_elements = block.get("text", {}).get("elements", []) or []
            full_text = _block_text(block)

            # --- Handle Mermaid Text Drawing (block_type=40 add_ons) ---
            mermaid_tokens = mermaid_handler.find_tokens(full_text)
            if mermaid_tokens:
                parent_id = block["parent_id"]
                try:
                    nav.insert_after(parent_id, block_id, mermaid_handler.build_children_payloads(mermaid_tokens))
                except Exception as e:
                    log(f"[ERROR] Failed to insert text drawing block(s): {e}")
                    continue

                remaining_text = mermaid_handler.cleanup_text(full_text, mermaid_tokens)
                if remaining_text.strip():
                    if nav.set_text(block_id, remaining_text):
                        log(f"[INFO] Inserted text drawing block(s) and removed Mermaid token(s) from {block_id}")
                    else:
                        log(f"[WARN] Inserted text drawing block(s) but failed to remove Mermaid token(s) from {block_id}")
                else:
                    if nav.set_text(block_id, ""):
                        log(f"[INFO] Inserted text drawing block(s) and cleared Mermaid placeholder block {block_id}")
                    else:
                        if nav.delete_child_block(parent_id, block_id):
                            log(f"[INFO] Inserted text drawing block(s) and deleted Mermaid placeholder block {block_id}")
                        else:
                            log(f"[WARN] Inserted text drawing block(s) but failed to clean Mermaid placeholder block {block_id}")
                continue

            # --- Handle Images/Files as whole-block placeholders (safe cleanup, preserve order) ---
            attach_tokens = attachment_handler.find_tokens(full_text)
            if attach_tokens:
                parent_id = block["parent_id"]
                try:
                    succeeded = attachment_handler.process(nav, parent_id, block_id, attach_tokens)
                except Exception as e:
                    log(f"[ERROR] Failed to process attachment placeholders for block {block_id}: {e}")
                    continue

                if not succeeded:
                    # Nothing inserted (e.g. missing local files). Keep text to avoid silent loss.
                    continue

                remaining_text = attachment_handler.cleanup_text(full_text, succeeded)
                if remaining_text.strip():
                    if nav.set_text(block_id, remaining_text):
                        log(f"[INFO] Removed attachment placeholder token(s) from block {block_id}")
                    else:
                        log(f"[WARN] Failed to remove attachment placeholder token(s) from block {block_id} (kept original text to avoid data loss)")
                else:
                    if nav.set_text(block_id, ""):
                        log(f"[INFO] Cleared placeholder-only block {block_id}")
                    else:
                        if nav.delete_child_block(parent_id, block_id):
                            log(f"[INFO] Deleted placeholder-only block {block_id}")
                        else:
                            log(f"[WARN] Failed to delete placeholder-only block {block_id}")
                continue

def create_wiki_node(title, content, parent_node=WIKI_ROOT, obj_token=None):
    if obj_token:
        # Use Move API for existing objects to preserve content
        return move_docs_to_wiki(obj_token, parent_node)
    
    # Legacy creation for blank nodes (not used in this flow usually)
    log(f"[INFO] Creating wiki node: {title} (parent: {parent_node})")
    url = f"{FS_BASE}/wiki/v2/spaces/{FS_WIKI_SPACE_ID}/nodes"
    data = {
        "node_type": "origin",
        "origin_node_token": parent_node,
        "title": title,
        "obj_type": "docx"
    }
    # Only if creating blank node
    data["content"] = {"content": content, "format": "markdown"}

    r = requests.post(url, headers=fs_header(), json=data)
    if r.status_code != 200:
        log(f"[ERROR] Failed to create wiki node: {r.text}")
    r.raise_for_status()
    
    response_json = r.json()
    node_token = response_json["data"]["node"]["node_token"]
    log(f"[INFO] Successfully created node: {node_token}")
    return node_token

def move_wiki_node(node_token, parent_token):
    log(f"[INFO] Explicitly moving node {node_token} to parent {parent_token}...")
    url = f"{FS_BASE}/wiki/v2/spaces/{FS_WIKI_SPACE_ID}/nodes/{node_token}/move"
    data = {
        "target_parent_token": parent_token
    }
    r = requests.post(url, headers=fs_header(), json=data)
    if r.status_code != 200:
        log(f"[WARN] Failed to move wiki node: {r.text}")
    else:
        log(f"[INFO] Move node task started: {r.json().get('data', {}).get('task_id')}")
        # We could wait for task, but usually firing it is enough for eventual consistency.
        # But to be safe, let's wait a bit or check task.
        task_id = r.json().get("data", {}).get("task_id")
        if task_id:
            try:
                check_wiki_task(task_id)
                log("[INFO] Explicit move completed.")
            except Exception as e:
                 log(f"[WARN] Explicit move task failed/timeout: {e}")

def get_docx_token_from_wiki_node(node_token):
    """
    Given a wiki node_token, return the underlying docx obj_token if present.
    API: GET /wiki/v2/spaces/:space_id/nodes/:node_token
    """
    url = f"{FS_BASE}/wiki/v2/spaces/{FS_WIKI_SPACE_ID}/nodes/{node_token}"
    r = requests.get(url, headers=fs_header())
    if r.status_code != 200:
        raise Exception(f"Get wiki node failed: {r.text}")
    data = r.json().get("data", {}).get("node", {})
    if data.get("obj_type") != "docx":
        raise Exception(f"Wiki node is not docx: obj_type={data.get('obj_type')}")
    obj_token = data.get("obj_token")
    if not obj_token:
        raise Exception("Wiki node missing obj_token")
    return obj_token
