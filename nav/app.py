"""Nav page for cpl.zin7.de — lists the user's services, forwards /proxy-test/,
login = same username/password as cp.zin7.de (mac-compute auth.json, PBKDF2)."""
import hashlib
import hmac
import os
import secrets
import sys
import time

sys.path.insert(0, "/Users/zin/mac-compute")
import auth_store  # noqa: E402 — identical PBKDF2 verification as mac-compute

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

SECRET_FILE = "/Users/zin/nav/session_secret"
COOKIE_NAME = "nav_session"
SESSION_DAYS = 30

app = FastAPI()


def _secret():
    if os.path.exists(SECRET_FILE):
        with open(SECRET_FILE) as f:
            return f.read().strip()
    s = secrets.token_hex(32)
    with open(SECRET_FILE, "w") as f:
        f.write(s)
    os.chmod(SECRET_FILE, 0o600)
    return s


SECRET = _secret()


def make_session(username):
    exp = int(time.time()) + SESSION_DAYS * 86400
    payload = "%s.%d" % (username, exp)
    sig = hmac.new(SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return "%s.%s" % (payload, sig)


def check_session(cookie):
    try:
        username, exp, sig = cookie.rsplit(".", 2)
        payload = "%s.%s" % (username, exp)
        expected = hmac.new(SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        if int(exp) < time.time():
            return None
        return username
    except Exception:
        return None


def current_user(request):
    return check_session(request.cookies.get(COOKIE_NAME, "") or "")


SERVICES = [
    # (分类, 名称, 链接, 说明)
    ("知识与书籍", "书籍 PDF 处理", "/books", "上传书籍源文件（EPUB/PDF）→ 处理生成文字层 PDF 电子版，直接下载"),
    ("知识与书籍", "知乎提取", "/zhihu/", "知乎文章/回答提取 + YouTube/Bilibili 视频转文字"),
    ("知识与书籍", "TeleAI 生成", "/teleai/", "TeleAI 文本生成：本地内核转发，令牌 API 调用，积分基准 24 任务=220 分"),
    ("代理与网络", "proxy-test 代理测试", "/proxy-test/", "订阅节点测试：直连 / 中继、速度对比"),
    ("代理与网络", "sub-convert 订阅转换", "/convert/", "订阅转换：每小时自动测速，延迟最低的 3 个节点进「精选」"),
    ("代理与网络", "节点测速", "/speedtest/", "纯节点测速：延迟/抖动/真实下载速度/出口地区，可被其他节点 API 调用"),
    ("代理与网络", "华为云 VLESS 订阅", "/s/ed68e78e2336457d9ea5d703082e1fae.yaml", "华为云广州节点 VLESS 订阅（Tailscale 直连），复制到 Clash 使用"),
    ("媒体", "dy 115 视频筛选", "/dy/", "115 云端视频预筛：在线播放、打标、结算归档"),
    ("媒体", "DJI 视频压缩", "/dji/", "DJI 视频压缩：HEVC 硬件加速，上传或指定 Mac 上的路径"),
    ("媒体", "zipview 压缩包图片浏览", "/zipview/", "压缩包里的图片浏览：按文件夹分组，按需取图，不解压"),
    ("媒体", "抖音视频流", "/douyin/", "上下滑动的短视频流：电脑上的视频，浏览器直接播"),
    ("系统与家居", "mac-compute", "/service/mac-compute", "Mac 上的计算服务：ASR、视频转码、OCR、VPS 探测；详情页有各项目的订阅链接"),
    ("系统与家居", "Home Assistant", "https://ha.zin7.de/", "智能家居（华为云，Mac 转发）"),
    ("系统与家居", "Status 状态面板", "https://status.mac.zin7.de/", "路由器和设备状态"),
    ("系统与家居", "路况监测", "/traffic/", "指定路段/路线拥堵监测：实时状态、今日曲线、历史与热力图"),
    ("系统与家居", "青龙面板", "https://ql.zin7.de/", "定时任务管理：签到脚本、环境变量、日志"),
]

# mac-compute per-project token links (same scopes as mac-compute's
# TOKEN_SCOPES). The nav detail page reads these token files at render
# time, so a regeneration updates the displayed link automatically.
MC_TOKEN_SCOPES = [
    ("asr", "语音转文字 (ASR)", "音频 / 视频转文字"),
    ("video_transcode", "视频转码", "视频转码 / 压缩"),
    ("ocr", "OCR 图片转文字", "图片 / PDF 转文字"),
]


def _mc_token(scope):
    """Current mac-compute token for one project (read at render time)."""
    try:
        with open("/Users/zin/mac-compute/token_%s" % scope) as f:
            tok = f.read().strip()
        if len(tok) == 32 and all(c in "0123456789abcdef" for c in tok):
            return tok
    except Exception:
        pass
    return None


SERVICE_DETAIL_HTML = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__NAME__ · 导航</title>
<style>body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"PingFang SC","Microsoft YaHei",sans-serif;max-width:640px;margin:40px auto;padding:0 16px;color:#222;background:#fafafa}
h1{font-size:22px}h2{font-size:17px}a{color:#0b5fff;text-decoration:none}
.card{background:#fff;border:1px solid #e3e3e3;border-radius:10px;margin:12px 0;padding:14px 16px}
p{margin:6px 0;color:#666;font-size:14px}code{background:#f0f0f0;padding:2px 6px;font-size:13px;word-break:break-all}
button{margin-left:8px;padding:4px 10px;border:1px solid #ccc;border-radius:6px;background:#fff;font-size:13px}
.top{text-align:right;font-size:13px}.top a{color:#888}</style></head><body>
<div class="top"><a href="/">← 导航</a> · <a href="/logout">退出登录</a></div>
<h1>__NAME__</h1>
<p>__DESC__</p>
<div class="card"><a href="__URL__">打开控制台 →</a></div>
__BODY__
<script>
async function copyLink(url,btn){try{await navigator.clipboard.writeText(url);btn.textContent='已复制';setTimeout(()=>btn.textContent='复制',1500);}catch(e){prompt('复制这个链接：',url);}}
</script></body></html>"""

LANDING_HTML = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>导航 · zin7.de</title>
<style>body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"PingFang SC","Microsoft YaHei",sans-serif;max-width:640px;margin:40px auto;padding:0 16px;color:#222;background:#fafafa}
h1{font-size:22px}h2{font-size:17px;margin:26px 0 4px;color:#333;border-bottom:2px solid #0b5fff;padding-bottom:4px}ul{list-style:none;padding:0}li{background:#fff;border:1px solid #e3e3e3;border-radius:10px;margin:12px 0;padding:14px 16px}
a{color:#0b5fff;text-decoration:none;font-size:17px;font-weight:600}
p{margin:6px 0 0;color:#666;font-size:14px}.top{text-align:right;font-size:13px}
.top a{color:#888;font-weight:400}</style></head><body>
<div class="top"><a href="/logout">退出登录</a></div>
<h1>导航</h1>
""" + "".join(
    "<h2>%s</h2><ul>%s</ul>" % (
        cat,
        "".join('<li><a href="%s">%s</a><p>%s</p></li>' % (url, name, desc)
                for c, name, url, desc in SERVICES if c == cat),
    )
    for cat in dict.fromkeys(c for c, _, _, _ in SERVICES)
) + """</body></html>"""

LOGIN_HTML = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>登录 · zin7.de</title>
<style>body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"PingFang SC","Microsoft YaHei",sans-serif;max-width:360px;margin:80px auto;padding:0 16px;color:#222;background:#fafafa}
h1{font-size:20px}form{background:#fff;border:1px solid #e3e3e3;border-radius:10px;padding:20px}
label{display:block;font-size:14px;margin:10px 0 4px}
input{width:100%;box-sizing:border-box;padding:9px;border:1px solid #ccc;border-radius:6px;font-size:15px}
button{margin-top:16px;width:100%;padding:10px;border:0;border-radius:6px;background:#0b5fff;color:#fff;font-size:15px}
.err{color:#c00;font-size:14px}</style></head><body>
<h1>登录</h1>
<p style="color:#666;font-size:14px">和 cp.zin7.de 同一个账号密码。</p>
<form method="post" action="/login">
<label>用户名</label><input name="username" autocomplete="username">
<label>密码</label><input name="password" type="password" autocomplete="current-password">
{err}
<button type="submit">登录</button>
</form></body></html>"""


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/auth-check")
def auth_check(request: Request):
    if current_user(request):
        return JSONResponse({"ok": True})
    return JSONResponse({"ok": False}, status_code=401)



def _ping_token():
    """Current ping-test token (read at render time, so a regeneration
    updates the nav link automatically)."""
    try:
        with open("/Users/zin/ping-test/token") as f:
            tok = f.read().strip()
        if len(tok) == 32 and all(c in "0123456789abcdef" for c in tok):
            return tok
    except Exception:
        pass
    return None


def _dji_token():
    """Current dji-compress token (read at render time, so a
    regeneration updates the nav link automatically)."""
    try:
        with open("/Users/zin/dji-compress/token") as f:
            tok = f.read().strip()
        if len(tok) == 32 and all(c in "0123456789abcdef" for c in tok):
            return tok
    except Exception:
        pass
    return None


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    if not current_user(request):
        return RedirectResponse("/login", status_code=302)
    html = LANDING_HTML
    tok = _ping_token()
    if tok:
        li = ('<li><a href="https://cpl.zin7.de/ping/%s/">ping-test IP 延迟测试</a>'
              '<p>测 IP / 域名延迟：ping + TCP，10 线程并行；公开 token 链接，打开就能测</p></li>') % tok
        html = html.replace("</ul>", li + "</ul>")
    return html


@app.get("/service/{name}", response_class=HTMLResponse)
def service_detail(name: str, request: Request):
    """Minimal per-service detail view (login-gated). The nav previously
    had no detail page — just the landing list. mac-compute's detail
    page lists its per-project token links (read from the token files
    at render time) so the user can copy a link and hand it to other
    callers; other services show their info and a note that they have
    no token link yet."""
    if not current_user(request):
        return RedirectResponse("/login", status_code=302)
    svc = None
    for _cat, n, url, desc in SERVICES:
        if n == name:
            svc = (n, url, desc)
            break
    if not svc:
        return HTMLResponse("没有这个服务。", status_code=404)
    n, url, desc = svc
    console = "https://cp.zin7.de/" if n == "mac-compute" else url
    if n == "mac-compute":
        cards = []
        for scope, label, sdesc in MC_TOKEN_SCOPES:
            tok = _mc_token(scope)
            if tok:
                link = "https://cp.zin7.de/t/%s/%s/" % (scope, tok)
                cards.append(
                    '<div class="card"><b>%s</b><p>%s</p>'
                    '<code>%s</code>'
                    '<button onclick="copyLink(\'%s\',this)">复制</button>'
                    '<p>只读：看这个项目的任务、进度和调用说明，不用登录；不能提交、不能下载。</p></div>'
                    % (label, sdesc, link, link))
            else:
                cards.append(
                    '<div class="card"><b>%s</b><p>%s</p>'
                    '<p>还没有生成这个项目的订阅链接：先打开控制台一次（会自动生成）。</p></div>'
                    % (label, sdesc))
        body = ('<h2>订阅链接（token 链接）</h2>'
                '<p>把链接发给别人，对方打开就能看这个项目的任务和进度，不用登录。链接里的 token 就是凭证，别公开贴出去；想换 token，去控制台的“订阅链接”里点“重新生成”。</p>'
                + "".join(cards))
    elif n == "DJI 视频压缩":
        tok = _dji_token()
        if tok:
            link = "https://cpl.zin7.de/djit/%s/" % tok
            body = ('<h2>订阅链接（token 链接）</h2>'
                    '<p>把链接发给别人，对方打开就能用这个压缩工具，不用登录。链接里的 token 就是凭证，别公开贴出去；想换 token，删掉 Mac 上 /Users/zin/dji-compress/token 后重启服务，会自动生成新的。</p>'
                    '<div class="card"><b>DJI 视频压缩</b><p>上传视频或指定 Mac 上的路径，HEVC 硬件加速压缩</p>'
                    '<code>%s</code>'
                    '<button onclick="copyLink(\'%s\',this)">复制</button></div>'
                    % (link, link))
        else:
            body = '<p>还没有生成这个服务的订阅链接：先打开一次 /dji/（会自动生成）。</p>'
    else:
        body = '<p>这个服务还没有订阅链接。</p>'
    html = (SERVICE_DETAIL_HTML.replace("__NAME__", n)
            .replace("__DESC__", desc).replace("__URL__", console)
            .replace("__BODY__", body))
    return html




UPLOAD_DIR = "/Users/zin/mac-upload/inbox"


@app.get("/upload", response_class=HTMLResponse)
def upload_page(request: Request, msg: str = ""):
    return RedirectResponse("/books", status_code=302)
    if not current_user(request):
        return RedirectResponse("/login", status_code=302)
    import os as _os
    _os.makedirs(UPLOAD_DIR, exist_ok=True)
    items = "".join(
        f"<li>{f} ({_os.path.getsize(_os.path.join(UPLOAD_DIR, f)) // 1024} KB)</li>"
        for f in sorted(_os.listdir(UPLOAD_DIR)))
    return f"""<!DOCTYPE html><html lang=zh><meta charset=utf-8>
<title>文件上传</title>
<link href="https://cdn.jsdelivr.net/npm/@uppy/core@4/dist/style.min.css" rel="stylesheet">
<link href="https://cdn.jsdelivr.net/npm/@uppy/dashboard@4/dist/style.min.css" rel="stylesheet">
<style>body{{font-family:system-ui;max-width:760px;margin:32px auto;padding:0 16px}}li{{margin:3px 0}}</style>
<h2>上传文件到 Mac</h2>
<div id="uppy"></div>
<p>已接收文件（~/mac-upload/inbox/）：</p><ul id="filelist">{items or '<li>（暂无）</li>'}</ul>
<p><a href=/>返回导航</a></p>
<script type="module">
import {{ Uppy }} from "https://cdn.jsdelivr.net/npm/@uppy/core@4/+esm";
import Dashboard from "https://cdn.jsdelivr.net/npm/@uppy/dashboard@4/+esm";
import XHRUpload from "https://cdn.jsdelivr.net/npm/@uppy/xhr-upload@4/+esm";
const uppy = new Uppy({{ autoProceed: false, restrictions: {{ maxFileSize: 2 * 1024 * 1024 * 1024 }} }});
uppy.use(Dashboard, {{ inline: true, target: "#uppy", height: 420, showProgressDetails: true,
  locale: {{ strings: {{ dropPasteFiles: "拖拽文件到此处，或选择文件", browseFiles: "选择文件" }} }} }});
uppy.use(XHRUpload, {{ endpoint: "/upload", fieldName: "files", formData: true, bundle: false, limit: 3 }});
uppy.on("complete", (result) => {{
  if (result.successful.length) setTimeout(() => location.reload(), 1200);
}});
</script></html>"""


@app.post("/upload")
async def upload_files(request: Request, files: list[UploadFile] = File(...)):
    if not current_user(request):
        return RedirectResponse("/login", status_code=302)
    import os as _os, time as _time
    _os.makedirs(UPLOAD_DIR, exist_ok=True)
    saved = []
    for f in files:
        name = _os.path.basename(f.filename or "")
        if not name:
            continue
        dest = _os.path.join(UPLOAD_DIR, name)
        if _os.path.exists(dest):
            stem, ext = _os.path.splitext(name)
            dest = _os.path.join(UPLOAD_DIR, f"{stem}-{int(_time.time())}{ext}")
        with open(dest, "wb") as out:
            while True:
                chunk = await f.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
        saved.append(_os.path.basename(dest))
    from urllib.parse import quote as _q
    return {"ok": True, "saved": saved}



BOOKS_DIR = "/Users/zin/book-texts/pdf"
BOOK_TITLES = {
    "posner-economic-analysis-of-law-9e.pdf": "Economic Analysis of Law, 9th ed. (Posner) — EPUB 直转",
    "ostrom-governing-the-commons.pdf": "Governing the Commons (Ostrom) — OCR 文字层",
    "barnard-functions-of-the-executive.pdf": "The Functions of the Executive (Barnard) — OCR 文字层",
    "fukuyama-origins-of-political-order.pdf": "The Origins of Political Order (Fukuyama) — 原 PDF 文字层提取",
    "yanbuke-pinwei-yu-zhiwei.pdf": "品位与职位：秦汉魏晋南北朝官阶制度研究（阎步克）— EPUB 直转",
    "zhoulian-zhuanxing-zhong-de-difang-zhengfu.pdf": "转型中的地方政府：官员激励与治理（周黎安）— EPUB 直转",
    "qutongzu-law-and-society.pdf": "中国法律与中国社会（瞿同祖）— EPUB 直转",
}


@app.get("/books", response_class=HTMLResponse)
def books_page(request: Request):
    if not current_user(request):
        return RedirectResponse("/login", status_code=302)
    import os as _os
    _os.makedirs(BOOKS_DIR, exist_ok=True)
    rows = []
    for f in sorted(_os.listdir(BOOKS_DIR)):
        if not f.endswith(".pdf"):
            continue
        size = _os.path.getsize(_os.path.join(BOOKS_DIR, f)) / 1048576
        title = BOOK_TITLES.get(f, f)
        rows.append(f"<li><a href='/books/{f}'>{title}</a>（{size:.1f} MB）</li>")
    import os as _os2
    _os2.makedirs(UPLOAD_DIR, exist_ok=True)
    inbox_items = "".join(
        f"<li>{f} ({_os2.path.getsize(_os2.path.join(UPLOAD_DIR, f)) // 1024} KB)</li>"
        for f in sorted(_os2.listdir(UPLOAD_DIR)))
    return f"""<!DOCTYPE html><html lang=zh><meta charset=utf-8><title>书籍 PDF 处理</title>
<link href="https://cdn.jsdelivr.net/npm/@uppy/core@4/dist/style.min.css" rel="stylesheet">
<link href="https://cdn.jsdelivr.net/npm/@uppy/dashboard@4/dist/style.min.css" rel="stylesheet">
<style>body{{font-family:system-ui;max-width:760px;margin:32px auto;padding:0 16px}}li{{margin:6px 0}}h2{{margin-top:28px}}</style>
<h2>书籍 PDF 处理</h2>
<p>上传书籍源文件（EPUB/PDF 扫描件）→ 处理生成带书签目录和可检索文字层的 PDF 电子版。</p>
<div id="uppy"></div>
<p>已接收源文件（~/mac-upload/inbox/）：</p><ul>{inbox_items or '<li>（暂无）</li>'}</ul>
<h2>PDF 电子版下载</h2>
<ul>{''.join(rows) or '<li>（暂无，处理中）</li>'}</ul>
<p><a href=/>返回导航</a></p>
<script type="module">
import {{ Uppy }} from "https://cdn.jsdelivr.net/npm/@uppy/core@4/+esm";
import Dashboard from "https://cdn.jsdelivr.net/npm/@uppy/dashboard@4/+esm";
import XHRUpload from "https://cdn.jsdelivr.net/npm/@uppy/xhr-upload@4/+esm";
const uppy = new Uppy({{ autoProceed: false, restrictions: {{ maxFileSize: 2 * 1024 * 1024 * 1024 }} }});
uppy.use(Dashboard, {{ inline: true, target: "#uppy", height: 380, showProgressDetails: true,
  locale: {{ strings: {{ dropPasteFiles: "拖拽文件到此处，或选择文件", browseFiles: "选择文件" }} }} }});
uppy.use(XHRUpload, {{ endpoint: "/upload", fieldName: "files", formData: true, bundle: false, limit: 3 }});
uppy.on("complete", (result) => {{
  if (result.successful.length) setTimeout(() => location.reload(), 1200);
}});
</script></html>"""


@app.get("/books/{name}")
def books_download(name: str, request: Request):
    if not current_user(request):
        return RedirectResponse("/login", status_code=302)
    import os as _os
    from fastapi.responses import FileResponse
    safe = _os.path.basename(name)
    path = _os.path.join(BOOKS_DIR, safe)
    if not safe.endswith(".pdf") or not _os.path.exists(path):
        return HTMLResponse("not found", status_code=404)
    display = BOOK_TITLES.get(safe, safe[:-4])
    display = display.split("—")[0].strip().rstrip("-").strip()
    import re as _re
    display = _re.sub(r'[\\/:*?"<>|]', "_", display)
    return FileResponse(path, media_type="application/pdf", filename=f"{display}.pdf")

@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request, error: str = ""):
    err = '<p class="err">用户名或密码不对，请重试。</p>' if error else ""
    return LOGIN_HTML.replace("{err}", err)


@app.post("/login")
def login(username: str = Form(...), password: str = Form(...)):
    if auth_store.verify_credentials(username, password):
        resp = RedirectResponse("/", status_code=302)
        resp.set_cookie(
            COOKIE_NAME, make_session(username.strip()),
            max_age=SESSION_DAYS * 86400, httponly=True, secure=True,
            samesite="lax", path="/",
        )
        return resp
    return RedirectResponse("/login?error=1", status_code=302)


@app.get("/logout")
def logout():
    resp = RedirectResponse("/login", status_code=302)
    resp.delete_cookie(COOKIE_NAME, path="/")
    return resp
