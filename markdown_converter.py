# -*- coding: utf-8 -*-
import os
import html2text
from urllib.parse import unquote
from bs4 import BeautifulSoup
from config import CONF_BASE, CONF_TOKEN, FS_UPLOAD_FOLDER, JIRA_BASE_URL
from utils import log
from confluence_client import conf_session
from feishu_client import create_folder # This will be created next

# ========= 4. HTML → MD & 附件 =========
h2t = html2text.HTML2Text()
h2t.body_width = 0

def _make_fenced_code_block(code, info_string=None):
    code = (code or "").rstrip("\n")
    fence_len = 3
    while ("`" * fence_len) in code:
        fence_len += 1
    fence = "`" * fence_len
    header = fence if not info_string else f"{fence}{info_string}"
    return f"\n{header}\n{code}\n{fence}\n"

def _make_mermaid_addon_token(idx):
    return f"[[MERMAID_ADDON_{idx}]]"

def convert_table_to_markdown(table):
    """Manually convert HTML table to Markdown pipe table"""
    rows = []
    
    # Process header
    thead = table.find("thead")
    headers = []
    if thead:
        for th in thead.find_all("th"):
            text = th.get_text(strip=True) or "."
            headers.append(text)
    
    # If no thead, look for first tr with th
    if not headers:
        first_tr = table.find("tr")
        if first_tr:
            cols = first_tr.find_all(["th", "td"])
            # If all are th, use them as header
            if all(c.name == "th" for c in cols):
                headers = [c.get_text(strip=True) or "." for c in cols]
                first_tr.decompose() # Remove header row from body processing
    
    if not headers:
        # Fallback if no headers found at all (rare in Confluence)
        return str(table)

    rows.append("| " + " | ".join(headers) + " |")
    rows.append("| " + " | ".join(["---"] * len(headers)) + " |")
    
    # Process body
    tbody = table.find("tbody")
    tr_list = tbody.find_all("tr") if tbody else table.find_all("tr")
    
    # Create a local html2text instance for cell conversion
    temp_h2t_for_cells = html2text.HTML2Text()
    temp_h2t_for_cells.body_width = 0 # Disable line wrapping
    temp_h2t_for_cells.bypass_tables = False # Ensure inner tables are still processed

    for tr in tr_list:
        cells = tr.find_all(["td", "th"])
        row_content = []
        for cell in cells:
            # Convert cell HTML content to Markdown using the temporary h2t instance
            # By this point, convert_confluence_macros should have run,
            # so image/file macros are already placeholders or HTML tags
            cell_md = temp_h2t_for_cells.handle(str(cell.decode_contents()))
            # Clean up extra newlines html2text might add for block elements
            cell_md = cell_md.strip().replace('\n', '<br/>') # Markdown table cells usually don't support newlines directly
            row_content.append(cell_md or " ")
            
        # Pad row if needed
        while len(row_content) < len(headers):
            row_content.append(" ")
            
        rows.append("| " + " | ".join(row_content[:len(headers)]) + " |")
        
    return "\n" + "\n".join(rows) + "\n"

def convert_confluence_macros(soup):
    # 1. Handle Draw.io macros
    for macro in soup.find_all("ac:structured-macro", {"ac:name": "drawio"}):
        name_param = macro.find("ac:parameter", {"ac:name": "diagramName"})
        if name_param:
            filename = name_param.get_text() + ".png"
            macro.replace_with(f"{{{{IMG_PLACEHOLDER:{filename}}}}}")

    # 2. Handle standard ac:image
    for image_macro in soup.find_all("ac:image"):
        attachment = image_macro.find("ri:attachment")
        if attachment and attachment.get("ri:filename"):
            filename = attachment.get("ri:filename")
            # Replace ac:image with a <div> containing the placeholder
            div_tag = soup.new_tag("div")
            div_tag.string = f"[[IMAGE_FILE:{filename}]]" # Use the existing placeholder
            image_macro.replace_with(div_tag)

    # 3. Handle view-file macro (PDFs, Office docs)
    for macro in soup.find_all("ac:structured-macro", {"ac:name": "view-file"}):
        name_param = macro.find("ac:parameter", {"ac:name": "name"})
        if name_param:
            attachment = name_param.find("ri:attachment")
            filename = ""
            if attachment and attachment.get("ri:filename"):
                 filename = attachment.get("ri:filename")
            else:
                 filename = name_param.get_text() # fallback if plain text
            
            if filename:
                 # Replace with a <div> containing the placeholder to ensure it's treated as a block
                 div_tag = soup.new_tag("div")
                 div_tag.string = f"{{{{FILE_PLACEHOLDER:{filename}}}}}"
                 macro.replace_with(div_tag)

    # 4. Handle ac:link to attachment
    for link in soup.find_all("ac:link"):
        attachment = link.find("ri:attachment")
        if attachment and attachment.get("ri:filename"):
            filename = attachment.get("ri:filename")
            # We replace the whole link with the file block placeholder
            div_tag = soup.new_tag("div")
            div_tag.string = f"{{{{FILE_PLACEHOLDER:{filename}}}}}"
            link.replace_with(div_tag)

    # 5. Handle Jira macros
    for macro in soup.find_all("ac:structured-macro", {"ac:name": ["jira", "jira-issues"]}):
        key_param = macro.find("ac:parameter", {"ac:name": "key"})
        if key_param:
            key = key_param.get_text()
            base_url = JIRA_BASE_URL.rstrip("/")
            link_text = f"[{key}]({base_url}/browse/{key})"
            macro.replace_with(f" {link_text} ")
        else:
            jql_param = macro.find("ac:parameter", {"ac:name": "jqlQuery"})
            if jql_param:
                jql = jql_param.get_text()
                macro.replace_with(f" [Jira JQL: {jql}] ")

    # 6. Handle Code macros
    for macro in soup.find_all("ac:structured-macro", {"ac:name": "code"}):
        body = macro.find("ac:plain-text-body")
        if body:
            content = body.get_text()
            lang_param = macro.find("ac:parameter", {"ac:name": "language"})
            lang = lang_param.get_text() if lang_param else ""
            title_param = macro.find("ac:parameter", {"ac:name": "title"})
            
            pre_tag = soup.new_tag("pre")
            code_tag = soup.new_tag("code")
            if lang:
                code_tag["class"] = f"language-{lang}" 
            code_tag.string = content
            pre_tag.append(code_tag)
            
            if title_param:
                title_text = title_param.get_text()
                title_tag = soup.new_tag("p")
                strong_tag = soup.new_tag("strong")
                strong_tag.string = title_text
                title_tag.append(strong_tag)
                
                macro.replace_with(title_tag)
                title_tag.insert_after(pre_tag)
            else:
                macro.replace_with(pre_tag)

def process_page(page):
    pid, title, html, parent_id, atts = page
    log(f"[INFO] Processing page {pid}: {title}")
    
    # Save raw HTML for debugging
    with open(f"temp_{pid}_raw.html", "w", encoding="utf-8") as f:
        f.write(html)
    
    # Pre-process HTML with BeautifulSoup
    soup = BeautifulSoup(html, 'html.parser')
    
    # --- 0. Pre-process Mermaid Macros (Protect from html2text) ---
    mermaid_map = {}
    mermaid_idx = 0
    # Find all mermaid macros
    for macro in soup.find_all("ac:structured-macro", {"ac:name": "mermaid-macro"}):
        body = macro.find("ac:plain-text-body")
        if body:
            content = body.get_text() # Gets raw text including newlines
            placeholder = f"[[MERMAID_PROTECTED_BLOCK_{mermaid_idx}]]"
            mermaid_map[placeholder] = content
            
            # Replace macro with placeholder
            # Use a div to ensure it stays as a block
            div = soup.new_tag("div")
            div.string = placeholder
            macro.replace_with(div)
            mermaid_idx += 1

    # 1. Convert Other Macros (Images, Files, Jira, Code Blocks, etc.)
    convert_confluence_macros(soup)

    # 2. Custom Table Conversion - NOW operates on HTML where macros are already processed
    for table in soup.find_all("table"):
        md_table = convert_table_to_markdown(table)
        placeholder = f"[[TABLE_{id(table)}]]"
        table.replace_with(placeholder)
        
        if not hasattr(process_page, "table_map"):
             process_page.table_map = {}
        process_page.table_map[placeholder] = md_table

    # 3. Remove remaining Confluence macros to avoid garbage text
    for macro in soup.find_all("ac:structured-macro"):
        macro.decompose()

    # Convert back to string
    html = str(soup)

    # Save HTML for debugging (optional, can keep or remove)
    with open(f"temp_{pid}.html", "w", encoding="utf-8") as f:
        f.write(html)
        
    md = h2t.handle(html)
    
    # Restore Tables
    if hasattr(process_page, "table_map"):
        for ph, table_md in process_page.table_map.items():
            md = md.replace(ph, table_md)
        process_page.table_map.clear()
        
    # --- Restore Mermaid Blocks as placeholders for post-processing ---
    mermaid_token_map = {}  # token -> code
    for idx, (ph, code) in enumerate(mermaid_map.items()):
        token = _make_mermaid_addon_token(idx)
        mermaid_token_map[token] = code
        md = md.replace(ph, token)
    
    # 如果有附件，先为该页面创建一个单独的文件夹
    page_att_folder = None
    if atts:
        try:
            # 文件夹名称使用 "页面标题_附件" 的格式，避免重名冲突
            folder_name = f"{title}_attachments"
            page_att_folder = create_folder(folder_name, FS_UPLOAD_FOLDER)
        except Exception as e:
            log(f"[WARN] Failed to create folder for page {title}, using root folder: {e}")
            page_att_folder = FS_UPLOAD_FOLDER

    file_token_map = {
        "mermaid_token_map": mermaid_token_map
    }

    for i, att in enumerate(atts):
        local = f"att/att_{pid}_{i}"
        
        # Get filename
        raw_name = os.path.basename(att.split("?")[0])
        decoded_name = unquote(raw_name)
        
        # Save with correct name in att/ to make lookup easier
        local_named = f"att/{decoded_name}"
        
        log(f"[INFO] Downloading attachment {att} to {local_named}")
        if not os.path.exists(local_named):
            with open(local_named, "wb") as f:
                f.write(conf_session.get(CONF_BASE + att).content)
        else:
            log(f"[INFO] Attachment already exists, skip download: {local_named}")
        
        # Replace our custom placeholder
        # Placeholder: {{IMG_PLACEHOLDER:filename}}
        placeholder = f"{{{{IMG_PLACEHOLDER:{decoded_name}}}}}"
        md = md.replace(placeholder, f"[[IMAGE_FILE:{decoded_name}]]")
        
        # Placeholder: {{FILE_PLACEHOLDER:filename}}
        placeholder_file = f"{{{{FILE_PLACEHOLDER:{decoded_name}}}}}"
        md = md.replace(placeholder_file, f"[[FILE_BLOCK:{decoded_name}]]")
        
        # Also try replacing raw filename just in case (fallback)
        # md = md.replace(decoded_name, f"[[IMAGE_FILE:{decoded_name}]]")
        
        # Do NOT remove local file yet, we need it for post-processing
        
    return title, md, (page_att_folder if page_att_folder else FS_UPLOAD_FOLDER), file_token_map
