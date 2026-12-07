#!/usr/bin/env python3
"""把一個專案能拿到的素材收成一包，附上出處與取得日期。

這是 AI insight 管線的第一步（採集）。**刻意不含「產生 insight」那一步**——
那一步要能被任何人、任何 AI 拿去跑，才接得上「社群貢獻算力」那條線。

用法：python3 scripts/insight-harvest.py <專案名稱的一部分>
環境變數：CIVICTECH_DATA（資料目錄，預設是本 repo 的 data/v0/tech）

設計上的四個前提，全部是 2026-09-19 試點實際撞出來的：

  1. **欄位名稱不可信。** 「臺灣好植地」的 github 欄位裝的是 Facebook 群組網址，
     「零時空汙觀測網」的是使用者帳號頁。一律看網址本身，不看它放在哪一欄。
  2. **抓不到要講出來。** 沒被記錄的失敗會讓後面的 AI 以為「沒有這個東西」，
     而不是「這個東西拿不到」——前者會讓它自己補一個。
  3. **抓到了不等於可信。** 見 relevance_guard()。這是整支腳本最重要的一段。
  4. 每段素材都要帶出處與取得日期，否則產出的 insight 無法被查證。
"""
import csv, gzip, io, json, os, re, subprocess, sys, tempfile, time, urllib.parse, urllib.request, urllib.error
from datetime import datetime, timezone, timedelta

TW = timezone(timedelta(hours=8))
TODAY = datetime.now(TW).strftime("%Y-%m-%d")
UA = {"User-Agent": "civictech.tw-insight/0.1 (+https://civictech.tw)"}
BROWSER_UA = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/140.0 Safari/537.36",
    "Accept-Language": "zh-TW,zh;q=0.9",
}
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("CIVICTECH_DATA") or os.path.join(REPO, "data", "v0", "tech")


def get(url, timeout=20, accept=None, browser=False):
    h = dict(BROWSER_UA if browser else UA)
    if accept:
        h["Accept"] = accept
    # 匿名呼叫 GitHub API 每小時只有 60 次，一次跑完全部專案會撞上限；有 token 就帶上
    if url.startswith("https://api.github.com/") and os.environ.get("GITHUB_TOKEN"):
        h["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
        charset = r.headers.get_content_charset()
    # 檔案館的 id_ 快照照原樣回傳當年的壓縮內容，沒解壓就會是一堆亂碼
    if body[:2] == b"\x1f\x8b":
        body = gzip.decompress(body)
    # 早年的台灣網站常是 Big5，編碼寫在 header 或 <meta> 裡
    if not charset:
        m = re.search(rb"charset=[\"']?([\w-]+)", body[:4096], re.I)
        charset = m.group(1).decode() if m else "utf-8"
    try:
        return body.decode(charset, "replace")
    except LookupError:
        return body.decode("utf-8", "replace")


def get_page(url, timeout=20):
    """先用老實的 UA，被擋再換瀏覽器 UA 試一次。
    有些站台擋的是沒見過的 UA 而不是機器本身。"""
    try:
        return get(url, timeout)
    except urllib.error.HTTPError as e:
        if e.code in (403, 406, 429):
            return get(url, timeout, browser=True)
        raise


CHROME = os.environ.get("CHROME") or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
NEEDS_JS = re.compile(r"enable JavaScript|JavaScript (must be|is required)|without JavaScript|啟用 JavaScript|\{\{")


def render(url):
    """用 headless Chrome 把頁面的 JS 跑完再取 DOM。沒有 Chrome 就回空字串，由呼叫端保留原本的結果。"""
    if not os.path.exists(CHROME):
        return ""
    with tempfile.TemporaryDirectory() as profile:
        try:
            r = subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--no-first-run",
                                f"--user-data-dir={profile}", "--virtual-time-budget=8000",
                                "--dump-dom", url], capture_output=True, timeout=90)
        except subprocess.TimeoutExpired:
            return ""
    return strip_html(r.stdout.decode("utf-8", "replace"))


def page_text(url, rendered_url=None):
    """一般網頁的正文。很多專案站是單頁應用，原始 HTML 只有「請啟用 JavaScript」或
    {{ 模板 }}；這種就交給 render() 再跑一次，取比較長的那份。"""
    text = strip_html(get_page(url))
    if BOT_WALL.search(text[:500]):
        return text  # 不交給瀏覽器去解驗證，由呼叫端記成「抓不到」
    if len(text) < 300 or NEEDS_JS.search(text[:500]):
        full = render(rendered_url or url)
        if len(full) > len(text):
            text = full
    return text


EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")


def get_hackmd(url):
    """HackMD 的頁面是 JS 編輯器，直接抓只拿到外殼；加 /download 才是原始 Markdown。
    共筆裡常留聯絡 email，先遮掉，免得一路被抄進 insight。"""
    base = re.sub(r"[?#].*$", "", url).rstrip("/")
    # 書本模式的子頁長這樣：/@user/book/%2F<note id>，或把整個網址編碼進路徑
    inner = urllib.parse.unquote(base.split("/", 3)[3]) if base.count("/") >= 3 else ""
    if "http" in inner:
        base = re.sub(r"[?#].*$", "", inner[inner.index("http"):]).rstrip("/")
    elif "//" in inner or re.search(r"/@[^/]+/[^/]+//?[\w-]{20,}$", "/" + inner):
        base = base.split("/", 3)[0] + "//" + base.split("/")[2] + "/" + inner.rstrip("/").split("/")[-1]
    return EMAIL.sub("[email]", get(base + "/download"))


GDOC = re.compile(r"https://docs\.google\.com/(document|presentation|spreadsheets)/d/([\w-]{20,})")


def get_gdoc(url):
    """Google 文件、簡報、試算表都有官方的純文字匯出，公開的不用登入就拿得到。"""
    kind, doc_id = GDOC.match(url).groups()
    export = {"document": "export?format=txt", "presentation": "export/txt",
              "spreadsheets": "export?format=csv"}[kind]
    return EMAIL.sub("[email]", get(f"https://docs.google.com/{kind}/d/{doc_id}/{export}", timeout=60))


# 共筆裡的這些連結追下去也不會有專案說明
NOT_FOLLOW = re.compile(r"youtube\.com|youtu\.be|imgur|/uploads?/|\.(png|jpe?g|gif)$")


def doc_text(url):
    kind = classify(url)
    if kind == "hackmd":
        text = get_hackmd(url)
        # 只放了幾個連結的短共筆（2026-10 有好幾個專案是這樣），往下追一層，最多兩個
        if len(text) < 500:
            links = [u.rstrip(").,") for u in re.findall(r"https?://[^\s)\]>\"']+", text)]
            links = [u for u in dict.fromkeys(links) if not NOT_FOLLOW.search(u) and "hackmd.io/_" not in u]
            for u in links[:2]:
                try:
                    k = classify(u)
                    sub = get_hackmd(u) if k == "hackmd" else get_facebook(u) if k == "facebook" else EMAIL.sub("[email]", page_text(u))
                    text += f"\n\n共筆連到的 {u}：{sub[:1200]}"
                except Exception as e:
                    text += f"\n\n共筆連到的 {u} 抓不到（{type(e).__name__}）"
        return text
    if kind == "gdoc":
        return get_gdoc(url)
    return EMAIL.sub("[email]", page_text(url))


def harvest_hackfoldr(url):
    """hackfoldr 是一份「連結＋標題」的清單，頁面本身由 JS 組出來。
    清單存在 Google 試算表（長 ID）或 EtherCalc（短名稱），直接讀那份 CSV，
    再順著抓第一份共筆——它通常就是專案的概念說明。"""
    m = re.search(r"hackfoldr\.org/([^/?#)\s]+)", url)
    if not m:
        raise ValueError("網址裡沒有 hackfoldr 名稱")
    fid = m.group(1)
    src = (f"https://docs.google.com/spreadsheets/d/{fid}/export?format=csv" if len(fid) >= 40
           else f"https://ethercalc.net/_/{fid}/csv")
    raw = get(src, timeout=60)
    # 早期的 EtherCalc 清單後來搬去 Google 試算表，原處只留一行「請改到…」
    moved = re.search(r"\b(1[\w-]{39,})\b", raw)
    if moved and re.search(r"此後台停止更新|has been moved to", raw):
        src = f"https://docs.google.com/spreadsheets/d/{moved.group(1)}/export?format=csv"
        raw = get(src, timeout=60)
    rows = [r for r in csv.reader(io.StringIO(raw))
            if len(r) > 1 and r[1].strip() and not r[0].startswith("#")]
    titles = [r[1].strip() for r in rows]
    text = f"目錄：{'、'.join(titles[:30])}"
    # 不往試算表追：災害類 hackfoldr 常掛著傷患、聯絡人名單
    first = next((r[0].strip() for r in rows if classify(r[0].strip()) in ("hackmd", "gdoc")
                  and "/spreadsheets/" not in r[0]), None)
    if first:
        try:
            text += f"\n\n第一份共筆（{first}）：{doc_text(first)}"
        except Exception as e:
            text += f"\n\n第一份共筆（{first}）抓不到：{type(e).__name__}"
    return {"來源": url, "清單來源": src, "正文前 3000 字": text[:3000], "全文長度": len(text)}


# 網站明擺著不讓自動程式讀（Anubis 這類擋 AI 爬蟲的驗證頁）。這是站方的選擇，不去繞過它。
BOT_WALL = re.compile(r"正在確認你是不是機器人|Making sure you're not a bot|Access Denied: error code")


# 網站還回 200，但內容已經不是專案本身：伺服器預設頁、停放網域
DEAD_PAGE = re.compile(r"(?i)Apache2 \w+ Default Page|Welcome to nginx|^Laravel |domain (is|may be) for sale|This domain has expired|domain name has been registered")


# 拆專案名稱時太常見、證明不了任何事的詞
GENERIC = {"台灣", "臺灣", "taiwan", "資料", "平台", "平臺", "專案", "系統", "計畫", "計劃", "網站", "工具", "政府", "中文", "the", "and"}


def name_terms(name, name_en=""):
    """專案名稱拆成可以拿來比對的詞：英文整詞，中文另切 2 字一組。"""
    terms = {w for t in (name, name_en) for w in re.split(r"[\s／/｜|、,，_:：()（）-]+", (t or "").lower()) if len(w) >= 2}
    low = (name or "").lower()
    terms |= {low[i:i + 2] for i in range(len(low) - 1) if re.match(r"[一-鿿]{2}", low[i:i + 2])}
    return terms - GENERIC


def wayback(url, terms=None):
    """網站失效時，到網際網路檔案館找最近一個「還是這個專案」的快照。

    不能直接拿最後一個快照：網域過期後常被別人接手。2026-10 實測，
    立委投票指南的網域變成博弈站、享食台灣的變成小說站，檔案館照樣收。
    所以由新到舊往回找，跳過伺服器預設頁，並要求內文提到專案名稱裡的詞。
    快照日期一定要帶著走：它描述的是那一天的專案，不是現在的。"""
    api = ("https://web.archive.org/cdx/search/cdx?output=json&limit=-10&collapse=digest"
           "&filter=statuscode:200&filter=mimetype:text/html&url=" + urllib.parse.quote(url, safe=""))
    for wait in (0, 30, 90):  # 檔案館很容易回 429 或拒絕連線，等一下通常就好
        time.sleep(wait)
        try:
            rows = json.loads(get(api, timeout=30) or "[]")
            break
        except urllib.error.HTTPError as e:
            if e.code != 429:
                raise
            last = e
        except urllib.error.URLError as e:  # 連續查詢太多次時，檔案館會直接拒絕連線
            last = e
    else:
        # 連不上不等於沒有快照，兩者要分開講，否則就是把「拿不到」寫成「不存在」
        raise RuntimeError(f"網際網路檔案館暫時連不上（{last}），沒查到有沒有快照")
    if len(rows) < 2:
        return None
    failed = 0
    for ts, original in [(r[1], r[2]) for r in reversed(rows[1:])]:
        snap = f"https://web.archive.org/web/{ts}/{original}"
        # id_ 拿到的是原始 HTML；要跑 JS 時改開一般的快照頁，它的 JS 也是從檔案館載入
        try:
            text = page_text(f"https://web.archive.org/web/{ts}id_/{original}", rendered_url=snap)
        except Exception:
            failed += 1  # 抓不下來的不能算成「不像」，最後要分開講
            time.sleep(10)
            continue
        # 比對時去掉檔案館自己的工具列，它會印出原網址，什麼都對得上
        body = re.sub(r"The Wayback Machine - \S+", " ", text).lower()
        if DEAD_PAGE.search(body[:500]) or (terms and not any(t in body for t in terms)):
            continue
        return {"來源": snap, "快照日期": f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}",
                "正文前 3000 字": text[:3000], "全文長度": len(text)}
    seen = len(rows) - 1 - failed
    raise RuntimeError(f"網際網路檔案館最近 {len(rows) - 1} 個快照：{seen} 個不像這個專案（預設頁或內文沒提到專案名稱）"
                       + (f"，{failed} 個抓不下來，沒能確認" if failed else ""))


ARCHIVE_INDEX = "https://raw.githubusercontent.com/g0v-data/g0v-hackmd-archive/main/posts.json"
ARCHIVE_CACHE = os.path.expanduser("~/.cache/civictech-insight/hackmd-posts.json")
_archive = None


def norm_title(t):
    return re.sub(r"[\s#＃「」『』\"'（）()]+", "", (t or "").lower())


def cjk_parts(t):
    return {x for x in re.split(r"[\s_/｜|:：，,、（）()「」\-–—]+", t or "") if len(x) >= 4 and re.fullmatch(r"[\u4e00-\u9fff]+", x)}


def archive_notes(name, name_en=""):
    """在 g0v HackMD 封存的標題索引（約 5 萬篇，只有標題沒有內文）裡找這個專案的共筆。

    比對刻意很嚴：標題整串等於專案名稱，或用 // ｜ | : 切開後有一段相等，或有一段四字以上的中文相等。
    寬鬆比對試過，「公民記者證產生器」的英文名 reporter 會配到一封外國記者的來信。
    索引 24MB，快取一週。"""
    global _archive
    if _archive is None:
        fresh = os.path.exists(ARCHIVE_CACHE) and time.time() - os.path.getmtime(ARCHIVE_CACHE) < 7 * 86400
        if not fresh:
            os.makedirs(os.path.dirname(ARCHIVE_CACHE), exist_ok=True)
            with open(ARCHIVE_CACHE, "w") as fh:
                fh.write(get(ARCHIVE_INDEX, timeout=120))
        _archive = list(json.load(open(ARCHIVE_CACHE)).values())
    keys = {norm_title(k) for k in (name, name_en) if len(norm_title(k)) >= 3}
    # 中文名常是「代號 + 中文名」（g0v-shadow 影子政府網站 ↔ g0v shadowcat 影子政府網站），
    # 所以再用空白切出四字以上的純中文段落比對。只認中文：英文單字太常撞名。
    keys |= {k for k in cjk_parts(name) if k not in GENERIC}
    hits = []
    for n in _archive:
        t = n.get("title") or ""
        parts = {norm_title(x) for x in re.split(r"//|｜|\||：|:", t)} | {norm_title(t)} | cjk_parts(t)
        if keys & parts:
            hits.append({"網址": f"https://g0v.hackmd.io/{n['id']}", "標題": n["title"], "最後修改": n.get("lastchangeAt")})
    return sorted(hits, key=lambda h: h["最後修改"] or "", reverse=True)[:2]


SLACK_ARCHIVE = "https://g0v-slack-archive.g0v.ronny.tw"
SLACK_CACHE = os.path.expanduser("~/.cache/civictech-insight/slack-channels.json")
_channels = None


def slack_channels():
    """封存站首頁列出全部頻道，每個連結的 title 帶著頻道的 JSON（含 purpose、topic）。首頁 2MB，快取一週。"""
    global _channels
    if _channels is None:
        fresh = os.path.exists(SLACK_CACHE) and time.time() - os.path.getmtime(SLACK_CACHE) < 7 * 86400
        if not fresh:
            import html as _html
            page = get(SLACK_ARCHIVE + "/", timeout=60)
            chans = {}
            for cid, meta, name in re.findall(r'href="/index/channel/(\w+)" title="([^"]*)">#([^<]+)</a>', page):
                m = json.loads(_html.unescape(meta))
                chans[name.strip()] = {"id": cid, "purpose": m.get("purpose", {}).get("value", ""),
                                       "topic": m.get("topic", {}).get("value", "")}
            os.makedirs(os.path.dirname(SLACK_CACHE), exist_ok=True)
            json.dump(chans, open(SLACK_CACHE, "w"), ensure_ascii=False)
        _channels = json.load(open(SLACK_CACHE))
    return _channels


def slack_archive(channel):
    """讀頻道最早兩個月的對話：專案剛開的時候，最常有人解釋「這是什麼、要做什麼」。
    不拿來判斷死活（加入／離開訊息會偽裝成活動），只拿來描述專案。
    略過加入訊息，email 一律遮掉。"""
    import html as _html
    ch = slack_channels().get(channel)
    if not ch:
        raise RuntimeError("封存站找不到這個頻道")
    base = f"{SLACK_ARCHIVE}/index/channel/{ch['id']}"
    months = sorted(set(re.findall(rf'href="/index/channel/{ch["id"]}/(\d{{4}}-\d\d)"', get(base))))
    text = " ".join(x for x in (ch["purpose"], ch["topic"]) if x)
    for m in months[:2]:
        page = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", get(f"{base}/{m}"), flags=re.S)
        lines = _html.unescape(re.sub(r"<[^>]+>", "\n", page)).split("\n")
        body = [l.strip() for l in lines if l.strip() and "has joined the channel" not in l
                and not re.fullmatch(r"[\d:\- ]+|@\S+|\S{1,20}", l.strip())]
        body = [l for l in body if l not in ("Slack archive", "Source Code", "Login with Slack") and "| slack archive" not in l]
        text += f"\n[{m}] " + " ".join(body)[:1800]
    text = EMAIL.sub("[email]", text)
    return {"來源": base, "取得方式": f"g0v Slack 封存，頻道最早的 {min(2, len(months))} 個月", "正文前 3000 字": text[:3000]}


def get_facebook(url):
    """公開的貼文與粉專，Facebook 會對沒登入的請求回一份分享預覽（og:title／og:description），
    內文只有前三百字左右，但已經夠說出是誰、在哪個社團、做什麼。要登入的貼文就沒有這兩欄。"""
    import html as _html
    page = get(url)
    meta = {k: _html.unescape(v) for k, v in
            re.findall(r'<meta property="og:(title|description)" content="([^"]*)"', page)}
    # 不公開或不存在的貼文，預覽會換成登入提示，不能當內容
    if not meta.get("description") or re.search(r"登入或註冊|Log in or sign up|到 Facebook 上查看", meta.get("title", "") + meta["description"]):
        raise RuntimeError("沒有公開預覽，大概要登入才看得到")
    return f"{meta.get('title', '')}\n\n{meta['description']}"


def classify(url):
    u = url.strip()
    if re.match(r"https?://([\w-]+\.)?hackmd\.io/(?!\?)[^?#]+", u):
        return "hackmd"
    if GDOC.match(u):
        return "gdoc"
    if re.match(r"https?://(www\.)?github\.com/[^/]+/[^/]+", u):
        return "github_repo"
    if re.match(r"https?://(www\.)?github\.com/[^/]+/?$", u):
        return "github_user"
    if "facebook.com" in u:
        return "facebook"
    if "hackfoldr" in u:
        return "hackfoldr"
    if u.startswith("http"):
        return "web"
    return "other"


def strip_html(html):
    html = re.sub(r"<!--.*?-->", " ", html, flags=re.S)  # 註解：有些站在這裡寫了整段開發筆記
    html = re.sub(r"<(script|style|nav|footer|header)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
    html = re.sub(r"<[^>]+>", " ", html)
    html = re.sub(r"&nbsp;?", " ", html).replace("&amp;", "&")
    return re.sub(r"\s+", " ", html).strip()


def harvest_github_repo(url):
    m = re.search(r"github\.com/([^/]+)/([^/?#]+)", url)
    owner, repo = m.group(1), m.group(2).removesuffix(".git")
    api = f"https://api.github.com/repos/{owner}/{repo}"
    meta = json.loads(get(api, accept="application/vnd.github+json"))
    pushed = meta.get("pushed_at")
    days = None
    if pushed:
        days = (datetime.now(timezone.utc) - datetime.fromisoformat(pushed.replace("Z", "+00:00"))).days
    out = {"repo": {
        "來源": api, "描述": meta.get("description"), "主要語言": meta.get("language"),
        "星數": meta.get("stargazers_count"), "主題標籤": meta.get("topics"),
        "最後 push": pushed, "距今天數": days,
        "已封存": meta.get("archived"), "授權": (meta.get("license") or {}).get("spdx_id"),
    }}
    for branch in (meta.get("default_branch"), "master", "main"):
        if not branch:
            continue
        try:
            raw = f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/README.md"
            out["readme"] = {"來源": raw, "內容": get(raw)[:6000]}
            break
        except urllib.error.HTTPError:
            continue
    return out


def harvest_github_user(url):
    who = re.search(r"github\.com/([^/?#]+)", url).group(1)
    api = f"https://api.github.com/users/{who}/repos?sort=pushed&per_page=10"
    repos = json.loads(get(api, accept="application/vnd.github+json"))
    out = {"user_repos": {"來源": api, "帳號": who, "repo": [
        {"名稱": r["full_name"], "描述": r.get("description"), "語言": r.get("language"),
         "星數": r["stargazers_count"], "最後 push": r["pushed_at"]} for r in repos]}}
    # github 欄位只給帳號頁時，往下抓星數最高的那個 repo——
    # 否則 org 只會留下十個名字，沒有任何可讀的內容。抓到的東西交給 relevance_guard 判斷。
    if repos:
        top = max(repos, key=lambda r: r["stargazers_count"])
        try:
            got = harvest_github_repo(top["html_url"])
            got["repo"]["註記"] = f"這是帳號 {who} 底下星數最高的 repo，不是資料庫直接指定的"
            got["repo"]["可信度"] = "待驗證"
            out.update(got)
        except Exception as e:
            out["user_repos"]["最熱門 repo 抓取失敗"] = f"{type(e).__name__}: {e}"
    return out


# Google、Dropbox 的登入頁沒有「密碼」兩個字（要先輸入帳號才出現），用它們固定的字樣認（2026-11-16 第一輪漏了 7 則）
LOGIN_WALL = re.compile(r"sign in to continue to google|google drive: sign-in|使用 ?google 帳戶登入|登入或免費註冊|log in or sign up to dropbox", re.I)


def relevance_guard(pack):
    """標出「抓到了、但可能不是這個專案」的素材。

    實證（2026-09-19）：零時空汙觀測網的 github 欄位填的是個人帳號頁，
    往下抓星數最高的 repo 會抓到 ASPER HALO——開發者另一個跟空汙完全無關的專案，
    README 有 3354 字。素材如果只標「抓到了」，AI 會很有自信地把它寫成這個專案的介紹。

    判準刻意很笨：專案名、英文名、標籤裡的詞，有沒有出現在 repo 的名稱或描述裡。
    笨的判準會誤標一些其實相關的，那沒關係——**誤標的代價是「人去看一眼」，
    漏標的代價是「網站上出現一篇查不出錯的假介紹」。這個站的全部資產就是可信度。**
    """
    name = pack["專案"]
    fields = pack["資料庫欄位"]
    terms = set()
    for t in [name, fields.get("project name EN", "")] + fields.get("標籤", []):
        for w in re.split(r"[\s／/｜|、,，_-]+", (t or "").lower()):
            if len(w) >= 2:
                terms.add(w)
    # 中文再切成 2 字一組：「零時空汙觀測網」不會整串出現在 repo 名稱裡
    low = (name or "").lower()
    for i in range(len(low) - 1):
        if re.match(r"[一-鿿]{2}", low[i:i + 2]):
            terms.add(low[i:i + 2])

    # 網址導到登入頁時，抓到的是表單欄位，不是專案（2026-11-16 潛海戰將回報 → 海保署後台登入頁）。
    # 「密碼」跟「登入」或「帳號」同時出現在開頭幾百字，就當成登入頁
    for key, m in pack["素材"].items():
        if not key.startswith("網頁:") or not isinstance(m, dict):
            continue
        head = str(m.get("正文前 3000 字", ""))[:400].lower()
        if ("密碼" in head and ("登入" in head or "帳號" in head)) or ("password" in head and ("log in" in head or "sign in" in head)) \
                or LOGIN_WALL.search(head):
            m["可信度"] = "⚠️ 看起來是登入頁，不是專案內容，產生 insight 時不得引用"
        # 正文裡連專案名稱的任何一個詞都沒有：可能抓到別的東西（鸚鵡領養文、Penguin Watch、網域易主後的貪食蛇頁），
        # 也可能只是英文頁配中文名。2026-11-16 試掃 524 則網頁素材有 46 則命中，其中不少其實相關（SmellPGH、MyShake），
        # 所以只標「待確認」讓寫的人看一眼，不像登入頁那樣直接禁用
        elif "可信度" not in m and not any(t in str(m.get("正文前 3000 字", "")).lower() for t in terms):
            m["可信度"] = "待確認：正文裡找不到專案名稱的任何字，引用前先確認講的是同一件事"

    # 一個專案可能有好幾個 repo（見 merge_github），每個都要各自判斷
    for key in [k for k in pack["素材"] if k == "repo" or k.startswith("repo:")]:
        repo = pack["素材"][key]
        if repo.get("可信度") != "待驗證":
            continue
        hay = f"{repo.get('來源','')} {repo.get('描述','') or ''} {' '.join(repo.get('主題標籤') or [])}".lower()
        hit = sorted(t for t in terms if t and t in hay)
        if hit:
            repo["可信度"] = f"名稱或描述對得上專案（命中：{'、'.join(hit[:5])}）"
        else:
            repo["可信度"] = "⚠️ 對不上專案名稱或標籤——很可能不是這個專案，產生 insight 時不得引用"
            readme = pack["素材"].get("readme" + key[len("repo"):])
            if readme:
                readme["可信度"] = "⚠️ 同上，來源 repo 的歸屬未能確認"
    return pack


def merge_github(pack, got):
    """把 GitHub 採集結果併進素材包，不蓋掉先前抓到的 repo。

    實證（2026-12-07）：vTaiwan 事實查核 API 的 github 欄位是 fact-check-api，
    Intro 又貼了 fact-check-core。兩個都叫 repo／readme，後抓的把先抓的蓋掉，
    素材包只剩下核心元件的 README，資料庫指定的那個 repo 反而不見了。

    第一個照舊叫 repo／readme（舊的整理腳本只認這兩個名字），
    之後的加上「:擁有者/名稱」，例如 repo:g0v/fact-check-core。
    """
    m = pack["素材"]
    # 同一個 repo 的 releases 頁、檔案連結也會被認成 repo（大台北交通流量模擬 Intro 裡貼了三個），抓過就不再收
    src_of = lambda d: (d.get("repo") or {}).get("來源")
    if src_of(got) and any(isinstance(v, dict) and v.get("來源") == src_of(got) for v in m.values()):
        return
    if not any(k in m for k in got):
        m.update(got)
        return
    src = (got.get("repo") or got.get("user_repos") or {}).get("來源", "")
    label = re.sub(r"^https://api\.github\.com/(repos|users)/", "", src).split("/repos?")[0]
    for k, v in got.items():
        m[f"{k}:{label}"] = v


def fetch_into(pack, url, field, name, f):
    kind = classify(url)
    try:
        if kind == "github_repo":
            got = harvest_github_repo(url)
            merge_github(pack, got)
            # README 只有一句「詳見某某共筆」的（例如 g0v/cchelper），跟著連結讀一層，最多兩個。
            # hackpad.com 已關站，g0v 的共筆在 g0v.hackpad.tw 有鏡像。
            readme = (got.get("readme") or {}).get("內容", "")
            if readme and len(readme) < 300:
                links = [u.rstrip(").,") for u in re.findall(r"https?://[^\s)\]>\"']+", readme)]
                links = [u.replace("g0v.hackpad.com", "g0v.hackpad.tw") for u in dict.fromkeys(links)
                         if re.search(r"hackpad|hackmd\.io|docs\.google\.com", u)]
                for u in links[:2]:
                    try:
                        text = doc_text(u)
                        pack["素材"][f"網頁:{u}"] = {"來源": u, "取得方式": "README 很短，跟著它的連結讀",
                                                  "正文前 3000 字": text[:3000], "全文長度": len(text)}
                    except Exception as e:
                        pack["抓不到"].append(f"{u}（README 連到的共筆，{type(e).__name__}: {e}）")
        elif kind == "github_user":
            merge_github(pack, harvest_github_user(url))
        elif kind in ("hackmd", "gdoc"):
            text = doc_text(url)
            pack["素材"][f"網頁:{url}"] = {"來源": url, "正文前 3000 字": text[:3000], "全文長度": len(text)}
        elif kind == "web":
            try:
                text = page_text(url)
                if BOT_WALL.search(text[:500]):
                    pack["抓不到"].append(f"{url}（{field} 欄位，站方用驗證頁擋自動程式，依其意願不繞過）")
                    return
                dead = DEAD_PAGE.search(text[:500])
            except Exception as e:
                text, dead = "", f"{type(e).__name__}: {e}"
            if dead:
                if not isinstance(dead, str):
                    dead = f"只剩「{dead.group(0)}」"
                try:
                    snap = wayback(url, name_terms(name, f.get("project name EN", "")))
                except Exception as e:
                    raise RuntimeError(f"{dead}；{e}") from e
                if not snap:
                    raise RuntimeError(f"{dead}；網際網路檔案館也沒有快照")
                pack["抓不到"].append(f"{url}（{field} 欄位，{dead}；改用 {snap['快照日期']} 的快照）")
                pack["素材"][f"網頁:{snap['來源']}"] = snap
            else:
                pack["素材"][f"網頁:{url}"] = {"來源": url, "正文前 3000 字": text[:3000], "全文長度": len(text)}
        elif kind == "facebook":
            text = get_facebook(url)
            pack["素材"][f"網頁:{url}"] = {"來源": url, "取得方式": "Facebook 公開分享預覽（只有開頭）", "正文前 3000 字": text[:3000]}
        elif kind == "hackfoldr":
            pack["素材"][f"網頁:{url}"] = harvest_hackfoldr(url)
    except Exception as e:
        pack["抓不到"].append(f"{url}（{field} 欄位，{type(e).__name__}: {e}）")


INTRO_URL = re.compile(r"https?://[^\s<>\"'）)\]]+")
INTRO_SKIP = re.compile(r"youtube\.com|youtu\.be|figma\.com|bit\.ly|linktr\.ee|\.(png|jpe?g|gif)$")


SCIENCE_FIELDS = ("社團", "相關機構單位", "國際地區", "縣市", "鄉鎮市區", "時段時節時機",
                  "資料彙整技術方案", "關鍵設備與物質", "製作過哪些禮品與回饋品", "禮品與回饋品_相關內容描述",
                  "相關文獻與探討", "補充內容筆記區")


def harvest(project):
    f = project["fields"]
    name = (f.get("project name") or "").strip()
    pack = {"專案": name, "取得日期": TODAY, "資料庫欄位": {}, "素材": {}, "抓不到": []}

    for k in ("Intro", "project name EN"):
        if (f.get(k) or "").strip():
            pack["資料庫欄位"][k] = f[k].strip()
    pack["資料庫欄位"]["影響力類別"] = [c["name"] for c in f.get("影響力類別", [])]
    pack["資料庫欄位"]["標籤"] = [t["name"] for t in f.get("標籤", [])]
    # 公民科學計畫 2026-11-16 併進來時帶著的欄位。它們的官網多半是臉書社團，抓不到內容，
    # 這些由維護者整理過的欄位常是唯一的素材：誰在做、怎麼回報、在哪裡、什麼季節
    for k in SCIENCE_FIELDS:
        v = f.get(k)
        if isinstance(v, list):
            v = [x["name"] if isinstance(x, dict) else x for x in v]
        elif isinstance(v, str):
            v = v.strip()[:1500]
        if v:
            pack["資料庫欄位"][k] = v

    # 有些專案把網址寫在 Intro 而不是網址欄位（例如只貼一則 FB 社團貼文）。
    # 欄位裡已有的就不重抓；影片、簡報、短網址跟著也讀不到正文，跳過。
    seen = {(f.get(k) or "").strip().rstrip("/") for k in ("github", "Website URL", "document", "Facebook Page Link")}
    intro_urls = []
    # 補充內容筆記區常是維護者貼的報導或貼文連結（2026-11-16 公民科學計畫），跟 Intro 裡的網址一樣處理
    for u in INTRO_URL.findall((f.get("Intro") or "") + "\n" + (f.get("補充內容筆記區") or "")):
        u = u.rstrip(".,，。")
        if u.rstrip("/") not in seen and not INTRO_SKIP.search(u) and u not in intro_urls:
            intro_urls.append(u)

    # 討論在哪裡：insight 的「討論在哪裡」那一行主要靠這兩欄（2026-10-19）。
    # 頻道的「最後發言」不能當活動訊號（多半是加入／離開訊息）；頻道內容只在素材太少時才讀，見下方。
    slack = (f.get("slack channel") or "").strip().lstrip("#")
    if slack:
        pack["資料庫欄位"]["slack channel"] = f"#{slack}（g0v Slack）"
    if f.get("non-slack"):
        pack["資料庫欄位"]["non-slack"] = f["non-slack"]

    for field in ("github", "Website URL", "document", "Facebook Page Link"):
        url = (f.get(field) or "").strip()
        if not url:
            continue
        fetch_into(pack, url, field, name, f)

    for url in intro_urls[:3]:
        fetch_into(pack, url, "Intro", name, f)

    # 素材太少的專案（沒網址，或網址只抓到一句話），退而求其次：用專案名稱去比對 g0v HackMD 封存的共筆標題。
    # 2026-10-23 前只在完全沒網址時才找；g0v-shadow 的 repo README 只有一行，真正的說明在封存共筆裡。
    if sum(len(str(v)) for v in pack["素材"].values()) < 800:
        for note in archive_notes(name, f.get("project name EN", "")):
            try:
                text = get_hackmd(note["網址"])
            except Exception as e:
                pack["抓不到"].append(f"{note['網址']}（封存比對到的共筆，{type(e).__name__}: {e}）")
                continue
            pack["素材"][f"網頁:{note['網址']}"] = {
                "來源": note["網址"], "取得方式": f"專案沒有任何網址；以名稱比對 g0v HackMD 封存標題「{note['標題']}」",
                "正文前 3000 字": text[:3000], "全文長度": len(text)}

    # 其他地方幾乎沒東西時，才去讀 Slack 封存（2026-10-20）：Holopolis 只有頻道，讀了就寫得出來。
    if slack and sum(len(str(v)) for v in pack["素材"].values()) < 800:
        try:
            pack["素材"]["Slack 頻道"] = slack_archive(slack)
        except Exception as e:
            pack["抓不到"].append(f"#{slack} 的 Slack 封存（{type(e).__name__}: {e}）")

    # 大松發表紀錄：專案的歷程（event+date）與人力需求（manpower）。
    # 只涵蓋得到三、四十個專案，但那是現成的、不需要抓網頁的。
    talks = json.load(open(os.path.join(DATA, "talks.json")))["records"]
    hits = []
    for t in talks:
        tf = t["fields"]
        if (tf.get("related project") and name in str(tf["related project"])) \
           or (tf.get("presentation name") or "").strip() == name:
            hits.append({"場次": tf.get("event name"), "日期": tf.get("date"),
                         "需要的人力": tf.get("manpower"), "影片": tf.get("video link")})
    if hits:
        pack["素材"]["大松發表紀錄"] = {"來源": "civictech-tw-data / talks.json", "場次": hits}

    return relevance_guard(pack)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("用法：python3 scripts/insight-harvest.py <專案名稱的一部分>")
    projs = json.load(open(os.path.join(DATA, "projects.json")))["records"]
    key = sys.argv[1]
    hit = [p for p in projs if key in (p["fields"].get("project name") or "")]
    if not hit:
        sys.exit(f"找不到符合「{key}」的專案")
    print(json.dumps(harvest(hit[0]), ensure_ascii=False, indent=1))
