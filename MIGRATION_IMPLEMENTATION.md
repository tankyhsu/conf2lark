# Confluence to Feishu Migration Implementation Guide

This document details the implementation of the `conf2lark.py` script, designed to migrate pages from Confluence to Feishu Wiki. It specifically addresses challenges related to content fidelity, table formatting, and image embedding.

## Overview

The migration process involves several stages:
1.  **Fetching Content**: Retrieving page content and attachments from Confluence API.
2.  **Preprocessing**: Cleaning and preparing HTML content for conversion.
3.  **Conversion**: Converting HTML to Markdown.
4.  **Importing**: Importing Markdown into a Feishu Docx object.
5.  **Post-processing**: Fixing images and structural elements in the Feishu Docx.
6.  **Mounting**: Moving the finalized Docx into the Feishu Wiki structure.

## Key Features & Fixes

### 1. Robust Table Formatting
**Problem:** The `html2text` library can produce invalid Markdown for complex HTML tables, particularly those with `<br>` tags in headers or irregular structures, causing Feishu import to fail or render tables incorrectly.

**Solution (`convert_table_to_markdown`):**
- A custom function uses `BeautifulSoup` to parse HTML tables.
- It iterates through headers (`<thead>` or first `<tr>`) and body rows.
- It constructs a standard Markdown pipe table string (e.g., `| Header | ... 
 | --- | ...`).
- This Markdown representation replaces the HTML table in the source *before* `html2text` runs, ensuring the table structure is preserved.

### 2. Image Embedding
**Problem:** Confluence images often use macros (e.g., `drawio`) or special tags (`ac:image`) which `html2text` ignores. Even when converted to links, standard image uploads resulted in file links rather than embedded image blocks in Feishu. Direct image insertion requires a specific "Image Block" token which differs from a standard "Drive File" token.

**Solution (Three-Step Block Insertion):**
The script uses a placeholder strategy combined with Feishu's Block API to correctly embed images.

1.  **Preprocessing (`convert_confluence_images`):**
    - Identifies Confluence image macros (`ac:structured-macro` for Draw.io, `ac:image` for attachments).
    - Replaces them in the HTML with a unique text placeholder: `{{IMG_PLACEHOLDER:filename}}`.
2.  **Conversion & Upload:**
    - `html2text` converts the placeholder to text in the Markdown.
    - During attachment processing, local images are downloaded. The script replaces the `{{IMG_PLACEHOLDER:...}}` in the Markdown with a traceable placeholder `[[IMAGE_FILE:filename]]`.
3.  **Post-processing (`post_process_images`):**
    - After the Markdown is imported into a Feishu Docx, the script iterates through the document's blocks.
    - It searches for text blocks containing `[[IMAGE_FILE:filename]]`.
    - **Step A:** It creates an **empty image block** at the placeholder's position using `POST /blocks/.../children`.
    - **Step B:** It uploads the local image file to Feishu Drive using the specific `parent_type="docx_image"` and setting the `parent_node` to the **newly created block ID**. This generates a valid Image Material Token.
    - **Step C:** It updates the empty image block with this token using `PATCH /blocks/{block_id}`.
    - **Step D:** It deletes the original text block containing the placeholder.

### 3. Content Preservation (Wiki Mounting)
**Problem:** Using `create_wiki_node` with an `obj_token` often resulted in a blank document, likely due to permission issues or implicit copying behavior where content wasn't transferred.

**Solution (`move_docs_to_wiki`):**
- Instead of creating a *new* Wiki node pointing to the file, the script uses the `POST /wiki/v2/spaces/{space_id}/nodes/move_docs_to_wiki` API.
- This effectively "moves" the populated Docx (created via Import) into the Wiki space, preserving all content, history, and block structures.
- The script polls the asynchronous task returned by this API to ensure completion and retrieve the final Wiki Node Token.

## Logic Flow

```python
def main():
    # 1. Crawl Confluence pages
    pages = crawl_children(root_id)
    
    for page in pages:
        # 2. Process Page
        #    - Custom table conversion
        #    - Image macro -> Placeholder replacement
        #    - HTML -> Markdown conversion
        #    - Download attachments
        md = process_page(page)
        
        # 3. Import to Feishu Drive (as Docx)
        docx_token = import_file(md)
        
        # 4. Post-process Images
        #    - Scan for placeholders
        #    - Create Block -> Upload Material -> Update Block
        post_process_images(docx_token)
        
        # 5. Move to Wiki
        node_token = move_docs_to_wiki(docx_token, parent_node)
```

## Requirements

- Python 3.9+
- Libraries: `requests`, `html2text`, `tqdm`, `tenacity`, `beautifulsoup4`
- Feishu App with permissions: Drive (Read/Write), Wiki (Read/Write), Docx (Read/Write/Edit).

## Usage

```bash
python3 conf2lark.py --root <CONFLUENCE_PAGE_ID> --space <CONFLUENCE_SPACE_KEY>
```

