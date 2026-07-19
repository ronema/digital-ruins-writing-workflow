#!/usr/bin/env python3
"""
微信公众号发布脚本（同标题覆盖版）
功能：把文章内容同步到微信公众号草稿箱
- 自动生成白色占位封面图
- 封面图上传到微信素材库
- 同标题则删除旧稿再新建，新的直接新建
用法：python3 wechat_publish.py --file <文章路径> <标题>
"""

import json
import sys
import os
import struct
import zlib
import urllib.request
import urllib.error
from io import BytesIO

# ── 配置 ──
# 代理设置：如果需要通过代理访问微信 API，设置 HTTP_PROXY 环境变量
# 例如：HTTP_PROXY=http://127.0.0.1:<port> python3 wechat_publish.py --file ...
PROXY = os.environ.get("HTTP_PROXY") or os.environ.get("HTTPS_PROXY")

if PROXY:
    _proxy_handler = urllib.request.ProxyHandler({
        "http": PROXY,
        "https": PROXY
    })
    _opener = urllib.request.build_opener(_proxy_handler)
else:
    _opener = urllib.request.build_opener()


def _open(url, data=None, method=None, timeout=30):
    """统一走代理（如有配置）的 urlopen"""
    import urllib.request as _ur
    if isinstance(url, _ur.Request):
        req = url
    else:
        req = _ur.Request(url, data=data, method=method)
    return _opener.open(req, timeout=timeout)


# ── 凭证 ──
COVER_PATH = None
DIGEST = None
for i, arg in enumerate(sys.argv):
    if arg == "--cover" and i + 1 < len(sys.argv):
        COVER_PATH = sys.argv[i + 1]
    if arg == "--digest" and i + 1 < len(sys.argv):
        DIGEST = sys.argv[i + 1]

# 尝试从环境变量读取
APPID = os.environ.get("WECHAT_APPID")
APPSECRET = os.environ.get("WECHAT_APPSECRET")

if not APPID or not APPSECRET:
    # 尝试从凭证文件读取
    creds = {}
    cred_file = os.environ.get("WECHAT_CREDENTIALS_FILE", "wechat_credentials.env")
    if os.path.exists(cred_file):
        with open(cred_file) as f:
            for line in f:
                line = line.strip()
                if "=" in line and not line.startswith("#"):
                    k, v = line.split("=", 1)
                    creds[k] = v.strip('"').strip("'")
    APPID = creds.get("WECHAT_APPID", APPID)
    APPSECRET = creds.get("WECHAT_APPSECRET", APPSECRET)

if not APPID or not APPSECRET:
    raise Exception("缺少微信公众号凭证，请设置 WECHAT_APPID 和 WECHAT_APPSECRET 环境变量")


# ── 生成一个 16:9 纯白占位 PNG（418x235，微信封面需要）──
def create_white_png(width=418, height=235):
    """创建一个最简单的纯白色 PNG 图片（不含任何库依赖）"""
    def make_chunk(chunk_type, data):
        chunk = chunk_type + data
        crc = struct.pack(">I", zlib.crc32(chunk) & 0xffffffff)
        size = struct.pack(">I", len(data))
        return size + chunk + crc

    # PNG signature
    sig = b"\x89PNG\r\n\x1a\n"

    # IHDR
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    ihdr = make_chunk(b"IHDR", ihdr_data)

    # IDAT - raw pixel data (RGB, white)
    raw = b""
    for y in range(height):
        raw += b"\x00"  # filter byte
        raw += b"\xff\xff\xff" * width

    compressed = zlib.compress(raw)
    idat = make_chunk(b"IDAT", compressed)

    # IEND
    iend = make_chunk(b"IEND", b"")

    return sig + ihdr + idat + iend


def get_access_token():
    url = f"https://api.weixin.qq.com/cgi-bin/token?grant_type=client_credential&appid={APPID}&secret={APPSECRET}"
    with _open(url) as resp:
        data = json.loads(resp.read())
    if "access_token" in data:
        return data["access_token"]
    raise Exception(f"获取 token 失败: {data}")


def upload_image(token, image_data):
    """上传图片到微信永久素材，返回 thumb_media_id"""
    boundary = "----WebKitFormBoundary7MA4YWxkTrZu0gW"
    body = BytesIO()

    # file part
    body.write(f"--{boundary}\r\n".encode())
    body.write(b'Content-Disposition: form-data; name="media"; filename="cover.png"\r\n')
    body.write(b"Content-Type: image/png\r\n\r\n")
    body.write(image_data)
    body.write(b"\r\n")

    # close
    body.write(f"--{boundary}--\r\n".encode())

    url = f"https://api.weixin.qq.com/cgi-bin/material/add_material?access_token={token}&type=image"
    req = urllib.request.Request(url, data=body.getvalue(), method="POST")
    req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    with _open(req) as resp:
        data = json.loads(resp.read())

    if "media_id" in data:
        return data["media_id"]
    raise Exception(f"上传封面失败: {data}")


def load_layout():
    """加载排版配置"""
    layout_file = os.environ.get("WECHAT_LAYOUT_FILE", "wechat_layout.json")
    if os.path.exists(layout_file):
        with open(layout_file) as f:
            cfg = json.load(f).get("layout", {})
            return cfg
    return {}


LAYOUT = load_layout()
PRIMARY = LAYOUT.get("primary_color", "#BF5E1C")
BODY_SIZE = LAYOUT.get("body_font_size", "16px")
BODY_COLOR = LAYOUT.get("body_color", "#333333")
PADDING = LAYOUT.get("side_padding", "12px")
PARA_SPACING = LAYOUT.get("paragraph_spacing", "24px")
LINE_HEIGHT = LAYOUT.get("line_height", "1.8")
FOOTER_IMG = LAYOUT.get("footer_image", "")
USE_DIVIDERS = LAYOUT.get("use_dividers", False)


def _primary_rgba(alpha):
    """从 PRIMARY hex 颜色生成 rgba 字符串"""
    c = PRIMARY.lstrip('#')
    r, g, b = int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
    return f'rgba({r},{g},{b},{alpha})'


def _lighten_hex(hex_color, factor=0.3):
    """将 hex 颜色提亮，factor 0~1，值越大越亮"""
    c = hex_color.lstrip('#')
    r, g, b = int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
    r = min(255, int(r + (255 - r) * factor))
    g = min(255, int(g + (255 - g) * factor))
    b = min(255, int(b + (255 - b) * factor))
    return f'#{r:02x}{g:02x}{b:02x}'


def _process_inline(text):
    """处理行内标注：~~金句~~ → 主色虚线下划线"""
    import re
    def replace_highlight(m):
        inner = m.group(1)
        return (
            f'<span style="border-bottom:1.5px dashed {PRIMARY};padding-bottom:2px;'
            f'display:inline;background:{_primary_rgba(0.07)};">{inner}</span>'
        )
    return re.sub(r'~~(.+?)~~', replace_highlight, text)


def markdown_to_wechat_html(text):
    """把Markdown转成微信HTML，支持标题/代码块/表格/列表/引用/链接/分割线/加粗/金句"""
    import re

    # ── Step 1: 提取并保存代码块 ──
    code_blocks = []
    def _save_code(m):
        code_blocks.append(m.group(2).strip())
        return f"\x00CODEBLOCK_{len(code_blocks)-1}\x00"
    text_raw = text
    text_raw = re.sub(r'```(\w*)\n(.*?)```', _save_code, text_raw, flags=re.DOTALL)

    # ── Step 2: 提取行内代码为占位符 ──
    inline_codes = []
    def _save_inline(m):
        code = m.group(1)
        inline_codes.append(code)
        return f"\x00INLINECODE_{len(inline_codes)-1}\x00"
    text_raw = re.sub(r'`([^`]+)`', _save_inline, text_raw)

    # ── Step 3: 分割段落 ──
    paragraphs = text_raw.strip().split("\n\n")
    body_parts = []

    def _safe(s):
        """HTML转义 + 金句处理"""
        s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        import sys
        mod = sys.modules.get(__name__)
        if mod and hasattr(mod, '_process_inline'):
            s = mod._process_inline(s)
        return s

    def _restore_inline(s):
        """恢复行内代码占位符 → <code>标签"""
        while "\x00INLINECODE_" in s:
            s = re.sub(r'\x00INLINECODE_(\d+)\x00', lambda m: (
                f'<code style="background:#f7f2f9;color:#b347ea;padding:2px 6px;'
                f'border-radius:4px;font-size:0.88em;font-family:"Fira Code",'
                f'"Cascadia Code","SF Mono",Consolas,monospace;'
                f'border:1px solid #edd9f5;">'
                f'{inline_codes[int(m.group(1))]}</code>'
            ), s)
        return s

    def _restore_code(s):
        """恢复代码块占位符 → <pre><code>"""
        while "\x00CODEBLOCK_" in s:
            s = re.sub(r'\x00CODEBLOCK_(\d+)\x00', lambda m: (
                f'<div style="margin:{PARA_SPACING} 0;border-radius:8px;overflow:hidden;'
                f'box-shadow:0 2px 8px rgba(0,0,0,0.08);">'
                f'<div style="background:#2d2d2d;padding:10px 16px;display:flex;align-items:center;gap:8px;">'
                f'<span style="width:10px;height:10px;border-radius:50%;background:#ff5f57;"></span>'
                f'<span style="width:10px;height:10px;border-radius:50%;background:#febc2e;"></span>'
                f'<span style="width:10px;height:10px;border-radius:50%;background:#28c840;"></span>'
                f'<span style="color:#aaa;font-size:12px;margin-left:8px;font-family:monospace;">CODE</span>'
                f'</div>'
                f'<pre style="background:#1e1e1e;color:#d4d4d4;padding:16px 20px;'
                f'font-size:14px;line-height:1.8;overflow-x:auto;'
                f'white-space:pre-wrap;word-break:break-all;margin:0;'
                f'font-family:"Fira Code","Cascadia Code","JetBrains Mono",'
                f'"SF Mono","Source Code Pro",Consolas,monospace;">'
                f'<code>{_safe(code_blocks[int(m.group(1))])}</code></pre></div>'
            ), s)
        return s

    def _process_inline_md(s):
        """段落内的行内标记：**加粗** [链接](url) 以及裸链接自动蓝色"""
        s = re.sub(r'\*\*(.+?)\*\*', lambda m: f'<strong style="color:{BODY_COLOR};font-weight:800;background:linear-gradient(180deg,transparent 60%,{_primary_rgba(0.08)} 60%);padding:0 2px;">{m.group(1)}</strong>', s)
        # Markdown 链接 [文字](url)
        s = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', r'<a href="\2" style="color:#2979ff;text-decoration:none;font-weight:500;border-bottom:1.5px solid rgba(41,121,255,0.5);padding-bottom:1px;">\1</a>', s)
        # 裸 https:// 链接 → 蓝色文本，小两号
        s = re.sub(r'(https?://[^\s<>\"）】]+)', r'<span style="color:#2979ff;font-weight:500;font-size:14px;">\1</span>', s)
        return s

    def _is_list_line(line):
        return bool(re.match(r'^[-*+]\s', line) or re.match(r'^\d+\.\s', line))

    def _is_ordered(line):
        return bool(re.match(r'^\d+\.\s', line))

    for i, para in enumerate(paragraphs):
        p = para.strip()
        if not p:
            continue

        # ── 图片: ![alt](url) ──
        if p.startswith("![") and "](" in p:
            close_paren = p.find(")", p.index("]("))
            if close_paren != -1:
                alt = p[2:p.index("](")]
                img_url = p[p.index("](")+2:close_paren]
                body_parts.append(
                    f"<figure style='margin:{PARA_SPACING} 0;text-align:center;'>"
                    f"<img src='{img_url}' style='width:100%;max-width:600px;border-radius:10px;"
                    f"box-shadow:0 4px 16px rgba(0,0,0,0.08);' />"
                    f"</figure>"
                )
                # Check if there's a ^caption after the image on the next line
                rest = p[close_paren+1:].strip()
                if rest.startswith("^"):
                    caption_text = rest[1:].strip()
                    body_parts.append(
                        f"<p style='margin:-12px 0 22px 0;font-size:13px;"
                        f"line-height:1.6;color:#999999;text-align:center;'>{caption_text}</p>"
                    )
            continue

        # ── 参考资料行: ^^ 开头 → 12px 浅灰色 ──
        if p.startswith("^^"):
            inner = p[2:].strip()
            safe = _safe(inner)
            safe = _restore_inline(safe)
            safe = _process_inline_md(safe)
            # 名称和链接换行显示
            link_match = re.search(r'(https?://\S+)', safe)
            if link_match:
                name_part = safe[:link_match.start()].strip().rstrip(':').rstrip('：')
                link_part = link_match.group(1)
                safe = f"{name_part}<br>{link_part}"
            body_parts.append(
                f"<p style='margin:0 0 4px 0;font-size:12px;"
                f"line-height:1.5;color:#BBBBBB;text-align:left;'>{safe}</p>"
            )
            continue

        # ── 标题处理（五级）──
        # # H1 标题
        if p.startswith("# ") and not p.startswith("## "):
            inner = p[2:].strip()
            safe = _safe(inner)
            safe = _restore_inline(safe)
            safe = _process_inline_md(safe)
            body_parts.append(
                f"<p style='margin:36px 0 16px;font-size:0;'>"
                f"<span style='display:inline-block;width:6px;height:22px;"
                f"background:{PRIMARY};border-radius:2px;vertical-align:middle;'></span>"
                f"<span style='font-size:22px;font-weight:800;letter-spacing:0.5px;color:{PRIMARY};"
                f"vertical-align:middle;'>&nbsp;{safe}</span></p>"
            )
            continue
        # ## H2 标题
        if p.startswith("## ") and not p.startswith("### "):
            inner = p[3:].strip()
            safe = _safe(inner)
            safe = _restore_inline(safe)
            safe = _process_inline_md(safe)
            body_parts.append(
                f"<p style='margin:{PARA_SPACING} 0 12px;font-size:18px;font-weight:700;"
                f"color:{PRIMARY};'>{safe}</p>"
            )
            continue
        # ### H3 标题
        if p.startswith("### ") and not p.startswith("#### "):
            inner = p[4:].strip()
            safe = _safe(inner)
            safe = _restore_inline(safe)
            safe = _process_inline_md(safe)
            body_parts.append(
                f"<p style='margin:{PARA_SPACING} 0 10px;font-size:16px;font-weight:400;"
                f"color:{_primary_rgba(0.85)};'>{safe}</p>"
            )
            continue
        # #### H4 标题
        if p.startswith("#### ") and not p.startswith("##### "):
            inner = p[5:].strip()
            safe = _safe(inner)
            safe = _restore_inline(safe)
            safe = _process_inline_md(safe)
            body_parts.append(
                f"<p style='margin:{PARA_SPACING} 0 8px;font-size:16px;font-weight:700;"
                f"color:#444;background:#f5f5f5;display:inline-block;"
                f"padding:4px 14px;border-radius:4px;'>{safe}</p>"
            )
            continue
        # ##### H5 标题
        if p.startswith("##### "):
            inner = p[6:].strip()
            safe = _safe(inner)
            safe = _restore_inline(safe)
            safe = _process_inline_md(safe)
            body_parts.append(
                f"<p style='margin:{PARA_SPACING} 0 8px;font-size:15px;font-weight:700;"
                f"color:#666;text-transform:uppercase;letter-spacing:1px;'>{safe}</p>"
            )
            continue

        # ── 整行 **加粗** ──
        if p.startswith("**") and p.endswith("**") and "\n" not in p:
            inner = p[2:-2]
            safe = _safe(inner)
            safe = _restore_inline(safe)
            safe = _process_inline_md(safe)
            body_parts.append(
                f"<p style='margin:{PARA_SPACING} 0 4px;font-size:{BODY_SIZE};font-weight:700;"
                f"color:{BODY_COLOR};'>{safe}</p>"
            )
            continue

        # ── 多行列表 ──
        lines = p.split("\n")
        list_lines = [l for l in lines if _is_list_line(l)]
        if list_lines and len(list_lines) > 1:
            is_ordered = _is_ordered(list_lines[0])
            tag = "ol" if is_ordered else "ul"
            items = []
            for line in lines:
                line = line.strip()
                if _is_list_line(line):
                    content = re.sub(r'^[-*+]\s+|^\d+\.\s+', '', line).strip()
                    safe = _safe(content)
                    safe = _restore_inline(safe)
                    safe = _process_inline_md(safe)
                    items.append(
                        f"<li style='margin:8px 0;font-size:{BODY_SIZE};"
                        f"line-height:{LINE_HEIGHT};color:{BODY_COLOR};"
                        f"padding-left:4px;'>{safe}</li>"
                    )
            if items:
                tag_style = (
                    f"<{tag} style='margin:{PARA_SPACING} 0;padding-left:24px;"
                    f"list-style-position:outside;'>{''.join(items)}</{tag}>"
                )
                body_parts.append(tag_style)
                continue

        # ── 单行列表 ──
        if len(lines) == 1 and _is_list_line(p):
            is_ordered = _is_ordered(p)
            tag = "ol" if is_ordered else "ul"
            content = re.sub(r'^[-*+]\s+|^\d+\.\s+', '', p).strip()
            safe = _safe(content)
            safe = _restore_inline(safe)
            safe = _process_inline_md(safe)
            body_parts.append(
                f"<{tag} style='margin:{PARA_SPACING} 0;padding-left:24px;list-style-position:outside;'>"
                f"<li style='margin:8px 0;font-size:{BODY_SIZE};"
                f"line-height:{LINE_HEIGHT};color:{BODY_COLOR};padding-left:4px;'>{safe}</li>"
                f"</{tag}>"
            )
            continue

        # ── 引言卡片（>> 双大于号）──
        intro_lines = [l for l in lines if l.strip().startswith(">>")]
        if intro_lines and len(intro_lines) == len(lines) and len(lines) > 0:
            intro_text = ""
            for line in lines:
                q = re.sub(r'^>>\s?', '', line.strip())
                safe = _safe(q)
                safe = _restore_inline(safe)
                safe = _process_inline_md(safe)
                intro_text += safe + "<br>"
            intro_text = intro_text.rstrip("<br>")
            body_parts.append(
                f"<div style='margin:{PARA_SPACING} 0;padding:20px 24px;"
                f"background:{_primary_rgba(0.06)};"
                f"border-radius:10px;"
                f"font-size:{BODY_SIZE};line-height:{LINE_HEIGHT};color:#555;"
                f"box-shadow:0 1px 4px rgba(0,0,0,0.04);'>{intro_text}</div>"
            )
            continue

        # ── 引用块 ──
        quote_lines = [l for l in lines if l.strip().startswith(">")]
        if quote_lines and len(quote_lines) == len(lines) and len(lines) > 0:
            quote_text = ""
            for line in lines:
                q = re.sub(r'^>\s?', '', line.strip())
                safe = _safe(q)
                safe = _restore_inline(safe)
                safe = _process_inline_md(safe)
                quote_text += safe + "<br>"
            quote_text = quote_text.rstrip("<br>")
            body_parts.append(
                f"<blockquote style='margin:{PARA_SPACING} 0;padding:18px 20px 18px 24px;"
                f"border-left:4px solid {_primary_rgba(0.55)};"
                f"background:{_primary_rgba(0.06)};"
                f"border-radius:0 8px 8px 0;"
                f"font-size:{BODY_SIZE};line-height:{LINE_HEIGHT};color:#555;"
                f"box-shadow:0 1px 4px rgba(0,0,0,0.04);'>"
                f"<span style='display:block;font-size:28px;line-height:1;"
                f"color:{_primary_rgba(0.55)};opacity:1;margin-bottom:6px;'>❝</span>"
                f"{quote_text}</blockquote>"
            )
            continue

        # ── 分割线 ──
        if re.match(r'^[-*_]{3,}\s*$', p):
            body_parts.append(
                f"<hr style='margin:{PARA_SPACING} 0;border:none;"
                f"height:2px;background:linear-gradient(90deg,transparent,#e0e0e0,transparent);' />"
            )
            continue

        # ── 代码块 ──
        if "\x00CODEBLOCK_" in p:
            safe = _safe(p)
            safe = _restore_code(safe)
            body_parts.append(safe)
            continue

        # ── 表格 ──
        if "|" in p and "\n" in p:
            tbl_lines = p.strip().split("\n")
            has_pipe = all("|" in l for l in tbl_lines)
            has_sep = any(re.match(r'^[\s\|:\-]+$', l) for l in tbl_lines)
            if has_pipe and has_sep:
                headers = []
                rows = []
                for j, line in enumerate(tbl_lines):
                    cells = [c.strip() for c in line.split("|") if c.strip()]
                    if re.match(r'^[\s\|:\-]+$', line):
                        continue
                    if not headers:
                        headers = cells
                    else:
                        rows.append(cells)
                table_html = (
                    f"<table style='width:100%;border-collapse:collapse;margin:{PARA_SPACING} 0;"
                    f"font-size:14px;line-height:1.8;border-radius:8px;overflow:hidden;"
                    f"box-shadow:0 1px 6px rgba(0,0,0,0.04);'>"
                )
                if headers:
                    table_html += "<thead><tr>"
                    for h in headers:
                        safe_h = _safe(h)
                        safe_h = _restore_inline(safe_h)
                        safe_h = _process_inline_md(safe_h)
                        table_html += (
                            f"<th style='border:1px solid #e0e0e0;padding:10px 14px;"
                            f"background:#f5f2ee;font-weight:700;text-align:left;"
                            f"color:#333;'>{safe_h}</th>"
                        )
                    table_html += "</tr></thead>"
                if rows:
                    table_html += "<tbody>"
                    for ri, row in enumerate(rows):
                        row_bg = "#fafafa" if ri % 2 == 0 else "#fff"
                        table_html += f"<tr style='background:{row_bg};'>"
                        for cell in row:
                            safe_c = _safe(cell)
                            safe_c = _restore_inline(safe_c)
                            safe_c = _process_inline_md(safe_c)
                            table_html += (
                                f"<td style='border:1px solid #e8e8e8;padding:10px 14px;'>{safe_c}</td>"
                            )
                        table_html += "</tr>"
                    table_html += "</tbody>"
                table_html += "</table>"
                body_parts.append(table_html)
                continue

        # ── 免责声明小字 ──
        safe = _safe(p)
        safe = _restore_inline(safe)
        safe = _process_inline_md(safe)
        if "图片来源于网络" in p or "免责声明" in p:
            body_parts.append(
                f"<p style='margin:0 0 8px 0;font-size:11px;"
                f"line-height:1.4;color:#999999;text-align:center;'>{safe}</p>"
            )
            continue

        # ── 普通段落 ──
        body_parts.append(
            f"<p style='margin:0 0 {PARA_SPACING} 0;font-size:{BODY_SIZE};"
            f"line-height:{LINE_HEIGHT};color:{BODY_COLOR};'>{safe}</p>"
        )

    # ── 组装 ──
    body_html = "".join(body_parts)
    container_html = (
        f"<section style='padding:0 {PADDING};'>"
        f"{body_html}"
        f"</section>"
    )
    html = container_html

    # 暗色模式修正
    DARK_ACCENT = _lighten_hex(PRIMARY, 0.45)
    dark_style = (
        "<style>"
        "@media (prefers-color-scheme:dark){"
        f"[style*='border-bottom:1.5px dashed {PRIMARY}']{{"
        f"border-bottom-color:{DARK_ACCENT}!important}}"
        f"[style*='border-bottom:1.5px solid rgba(41,121,255,0.5)']{{"
        f"border-bottom-color:{DARK_ACCENT}!important}}"
        "}"
        "</style>"
    )
    html = dark_style + html

    # Footer image
    if FOOTER_IMG:
        html += (
            f"<p style='margin:{PARA_SPACING} 0 0;text-align:center;'>"
            f"<img src='{FOOTER_IMG}' style='width:100%;max-width:100%;margin-top:16px;' />"
            f"</p>"
        )

    return html


def upload_article_image(token, image_path):
    """上传文章内嵌图片到微信，返回 WeChat 托管的图片 URL"""
    boundary = "----WebKitFormBoundary7MA4YWxkTrZu0gW"
    with open(image_path, "rb") as f:
        image_data = f.read()

    body = BytesIO()
    body.write(f"--{boundary}\r\n".encode())
    body.write(b'Content-Disposition: form-data; name="media"; filename="img.jpg"\r\n')
    body.write(b"Content-Type: image/jpeg\r\n\r\n")
    body.write(image_data)
    body.write(b"\r\n")
    body.write(f"--{boundary}--\r\n".encode())

    url = f"https://api.weixin.qq.com/cgi-bin/media/uploadimg?access_token={token}"
    req = urllib.request.Request(url, data=body.getvalue(), method="POST")
    req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    with _open(req) as resp:
        data = json.loads(resp.read())

    if "url" in data:
        return data["url"]
    raise Exception(f"上传文章图片失败: {data}")


def list_drafts(token, offset=0, count=20):
    """获取草稿列表"""
    url = f"https://api.weixin.qq.com/cgi-bin/draft/batchget?access_token={token}"
    payload = json.dumps({
        "offset": offset,
        "count": count,
        "no_content": 1
    }, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST")
    req.add_header("Content-Type", "application/json")
    with _open(req) as resp:
        return json.loads(resp.read())


def find_draft_by_title(token, title):
    """遍历全部草稿，找标题完全匹配的，返回 (media_id, article_index) 或 None"""
    offset = 0
    while True:
        data = list_drafts(token, offset=offset, count=20)
        if "errcode" in data and data["errcode"] != 0:
            return None
        for item in data.get("item", []):
            mid = item.get("media_id", "")
            news_items = item.get("content", {}).get("news_item", [])
            for idx, article in enumerate(news_items):
                if article.get("title") == title:
                    return (mid, idx)
        if len(data.get("item", [])) < 20:
            break
        offset += 20
    return None


def update_draft(token, media_id, article_index, title, html_content, thumb_media_id):
    """覆盖已有草稿（draft/update API）"""
    url = f"https://api.weixin.qq.com/cgi-bin/draft/update?access_token={token}"
    payload = json.dumps({
        "media_id": media_id,
        "index": article_index,
        "articles": {
            "title": title,
            "content": html_content,
            "thumb_media_id": thumb_media_id
        }
    }, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST")
    req.add_header("Content-Type", "application/json")
    with _open(req) as resp:
        data = json.loads(resp.read())
    if "errcode" in data and data["errcode"] == 0:
        return media_id
    raise Exception(f"更新草稿失败: {data}")


def create_draft(token, title, html_content, thumb_media_id, digest=None):
    url = f"https://api.weixin.qq.com/cgi-bin/draft/add?access_token={token}"
    article = {
        "title": title,
        "content": html_content,
        "thumb_media_id": thumb_media_id,
        "need_open_comment": 1,
        "only_fans_can_comment": 0
    }
    if digest:
        article["digest"] = digest
    payload = json.dumps({
        "articles": [article]
    }, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST")
    req.add_header("Content-Type", "application/json")
    with _open(req) as resp:
        data = json.loads(resp.read())
    if "media_id" in data:
        return data["media_id"]
    raise Exception(f"创建草稿失败: {data}")


def delete_draft(token, media_id):
    """删除已有草稿"""
    url = f"https://api.weixin.qq.com/cgi-bin/draft/delete?access_token={token}"
    payload = json.dumps({"media_id": media_id}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST")
    req.add_header("Content-Type", "application/json")
    with _open(req) as resp:
        data = json.loads(resp.read())
    if "errcode" in data and data["errcode"] == 0:
        print(f"    已删除旧草稿")
    else:
        print(f"    删除旧草稿失败（跳过）: {data}")


def upsert_draft(token, title, html_content, thumb_media_id, digest=None):
    """同标题则删除旧稿再新建，否则直接创建新草稿"""
    existing = find_draft_by_title(token, title)
    if existing:
        media_id, article_idx = existing
        print(f"   🔄 找到同标题草稿，删除旧稿后新建...")
        delete_draft(token, media_id)
    else:
        print(f"   🆕 未发现同标题草稿，新建...")
    return create_draft(token, title, html_content, thumb_media_id, digest=digest)


def main():
    if len(sys.argv) < 2:
        print("用法：python3 wechat_publish.py --file <文件路径> <标题> [--cover 封面图路径] [--digest 摘要]")
        print("  标题必传，不会从正文提取")
        print("  --cover 可选自定义封面图路径（不传则生成白色占位封面）")
        print("  --digest 可选文章摘要，限64字以内")
        sys.exit(1)

    # 过滤参数
    filtered = []
    skip_next = False
    for arg in sys.argv[1:]:
        if skip_next:
            skip_next = False
            continue
        if arg == "--cover" or arg == "--digest":
            skip_next = True
            continue
        filtered.append(arg)

    content = ""
    title = None

    if filtered and filtered[0] == "--file":
        filepath = filtered[1]
        with open(filepath, "r") as f:
            content = f.read()
        title = filtered[2] if len(filtered) > 2 else None
    elif filtered:
        content = filtered[0]
        title = filtered[1] if len(filtered) > 1 else None

    if not title:
        print("❌ 必须传标题参数：python3 wechat_publish.py --file <文件路径> <标题>")
        sys.exit(1)

    print(f"📝 标题：{title}")
    print(f"📄 正文：{len(content)} 字")
    if DIGEST:
        print(f"📋 摘要：{DIGEST}")

    # 生成封面
    if COVER_PATH and os.path.exists(COVER_PATH):
        print(f"🖼️  使用自定义封面: {COVER_PATH}")
        with open(COVER_PATH, "rb") as f:
            cover_data = f.read()
    else:
        if COVER_PATH:
            print(f"   ⚠️  自定义封面不存在: {COVER_PATH}，回退到白色占位封面")
        print("🖼️  生成白色占位封面...")
        cover_data = create_white_png()

    # 获取 token
    print("🔑 获取 access_token...")
    token = get_access_token()

    # 上传封面
    print("☁️  上传封面到素材库...")
    thumb_media_id = upload_image(token, cover_data)
    print(f"   thumb_media_id: {thumb_media_id}")

    # 扫描文章中引用的本地图片并上传到微信
    import re
    img_refs = re.findall(r'!\[.*?\]\(([^)]+)\)', content)
    local_imgs = [ref for ref in img_refs if not ref.startswith("http")]
    if local_imgs:
        base_dir = os.path.dirname(filepath) if filtered and filtered[0] == "--file" and os.path.isfile(filepath) else os.getcwd()
        print(f"🖼️  发现 {len(local_imgs)} 张本地图片待上传...")
        url_map = {}
        for ref in local_imgs:
            img_path = ref
            if not os.path.isabs(img_path):
                img_path = os.path.join(base_dir, img_path)
            if os.path.exists(img_path):
                print(f"   ☁️  上传 {ref}...")
                try:
                    wx_url = upload_article_image(token, img_path)
                    url_map[ref] = wx_url
                    print(f"      → {wx_url}")
                except Exception as e:
                    print(f"      ❌ 上传失败: {e}")
            else:
                print(f"      ⚠️  文件不存在: {img_path}")
        for local_path, wx_url in url_map.items():
            content = content.replace(f"]({local_path})", f"]({wx_url})")

    # 转 HTML
    print("🔧 转换 HTML...")
    html = markdown_to_wechat_html(content)

    # 创建/更新草稿
    print("📮 发送到草稿箱...")
    media_id = upsert_draft(token, title, html, thumb_media_id, digest=DIGEST)

    print(f"\n✅ 已发送到微信公众号草稿箱")
    print(f"   Media ID: {media_id}")
    print(f"   标题：{title}")
    print(f"   去公众号后台 → 草稿箱查看并发布")


if __name__ == "__main__":
    main()
