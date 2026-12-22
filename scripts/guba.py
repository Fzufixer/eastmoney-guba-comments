"""Collect visible Eastmoney Guba replies with a resumable SQLite job."""
import argparse
import csv
import hashlib
import html
import json
import re
import shutil
import sqlite3
import subprocess
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen

HOST = "https://guba.eastmoney.com"
CHINA = timezone(timedelta(hours=8))
ROWS = ".allReplyList > .replylist_content > .reply_item"
MORE = re.compile(r"^(?:查看|展开|加载)(?:全部|更多|其余|剩余|\s*\d+\s*条|子)?\s*(?:条)?\s*(?:评论|回复)(?:\s*[›>])?$")
NEXT = re.compile(r"^下一页\s*[›>»]?$")
STAMP = re.compile(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2})?")


class Incomplete(Exception):
    pass


class AccessBlocked(Incomplete):
    pass


def require_public(page):
    if re.search(r"身份核实|访问验证|安全验证|请完成验证|访问受限", page.title()):
        raise AccessBlocked("东方财富要求身份核实或限制访问，采集已暂停")


def navigate(page, path, delay):
    time.sleep(delay)
    response = page.goto(HOST + path, wait_until="domcontentloaded")
    require_public(page)
    if not response or not response.ok or not page.url.startswith(HOST + "/"):
        raise Incomplete(f"页面不可读：{path}，HTTP {response.status if response else '?'}")


def parse_posts(html):
    match = re.search(r'\b(?:var|let|const)\s+article_list\s*=\s*', html)
    if not match:
        raise Incomplete("帖子列表结构无法识别")
    payload, _ = json.JSONDecoder().raw_decode(html, match.end())
    if not isinstance(payload, dict) or not isinstance(payload.get("re"), list):
        raise Incomplete("帖子列表结构无法识别")
    return payload["re"]


def get_action(scope, pattern):
    for item in scope.get_by_text(pattern).all():
        if item.is_visible() and item.is_enabled() and not item.evaluate(
            "(e) => !!e.closest('.disabled,.disable,[aria-disabled=true]')"
        ):
            return item
    return None


def reply_rows(page):
    return page.locator(ROWS).evaluate_all("""rows => rows.flatMap(parent => {
        const read = (node, level, parentKey) => {
            const text = sel => node.querySelector(sel)?.innerText?.trim() || "";
            const content = level === 1
                ? text(".recont_right > .reply_title")
                : text(".reply_title");
            const posted = level === 1 ? text(".publishtime .pubtime") : text(".pubtime");
            return {id: node.getAttribute("data-reply-id") || node.getAttribute("replyid")
                || node.getAttribute("data-id") || node.id || "",
                level, parent: parentKey, content, posted};
        };
        const top = read(parent, 1, "");
        const key = top.id || JSON.stringify([top.posted, top.content]);
        return [top, ...Array.from(parent.querySelectorAll(".reply_item_l2"),
                                   node => read(node, 2, key))];
    })""")


def wait_change(page, before, delay):
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        page.wait_for_timeout(300)
        require_public(page)
        after = reply_rows(page)
        if after and after != before:
            time.sleep(delay)
            return reply_rows(page)
    raise Incomplete("点击后评论未更新")


def replies(page, path, expected, delay, save):
    navigate(page, path, delay)
    page.locator(ROWS).first.wait_for(timeout=12000)
    collected = {}
    signatures = set()
    while True:
        raw = reply_rows(page)
        if not raw:
            raise Incomplete("评论区域未加载")
        action = get_action(page.locator(".allReplyList"), MORE)
        while action is not None:
            time.sleep(delay)
            action.click(timeout=5000)
            updated = wait_change(page, raw, delay)
            if len(updated) <= len(raw):
                raise Incomplete("二级回复展开后覆盖了原列表，无法确认完整性")
            raw = updated
            action = get_action(page.locator(".allReplyList"), MORE)
        signature = json.dumps(raw, ensure_ascii=False)
        if signature in signatures:
            raise Incomplete("评论翻页重复")
        signatures.add(signature)
        occurrences = {}
        for row in raw:
            stamp = STAMP.search(row["posted"])
            if not stamp or not row["content"]:
                raise Incomplete("评论正文或完整日期无法解析")
            timestamp = datetime.fromisoformat(stamp.group()).isoformat(sep=" ")
            key = row["id"]
            if not key:
                basis = json.dumps([row["level"], row["parent"], row["posted"], row["content"]])
                occurrences[basis] = occurrences.get(basis, 0) + 1
                key = "local:" + hashlib.sha256(f"{basis}:{occurrences[basis]}".encode()).hexdigest()
            collected[(row["level"], row["parent"], key)] = (key, timestamp, row["level"], row["content"])
        save(collected.values())
        paginator = page.locator(".allReplyList")
        action = get_action(paginator, NEXT)
        if action is None:
            action = get_action(paginator, re.compile(r"^(?:加载更多|查看更多评论|查看更多回复)$"))
        if action is None:
            if len(collected) < expected:
                raise Incomplete(f"显示有 {expected} 条回复，实际可读 {len(collected)} 条")
            return collected.values()
        time.sleep(delay)
        action.click(timeout=5000)
        wait_change(page, raw, delay)


API = "https://gbapi.eastmoney.com/"
LIST_ENDPOINT = "webarticlelist/api/Article/Articlelist"
REPLIES_ENDPOINT = "reply/api/Reply/ArticleNewReplyList"
CHILD_ENDPOINT = "reply/api/Reply/ArticleReplyDetail"


def download(url, delay):
    time.sleep(delay)
    try:
        with urlopen(url, timeout=15) as response:
            return response.read()
    except HTTPError as exc:
        if exc.code in (401, 403, 429):
            raise AccessBlocked(f"东财接口返回 HTTP {exc.code}，已暂停") from None
        raise Incomplete(f"东财接口返回 HTTP {exc.code}") from None
    except (URLError, TimeoutError) as exc:
        raise AccessBlocked(f"暂时无法连接东财接口，已暂停（{exc}）") from None


def get_api(endpoint, delay, **params):
    query = urlencode(dict(deviceid=100, version=200, product="Guba", plat="Web", **params))
    data = download(API + endpoint + "?" + query, delay)
    try:
        payload = json.loads(data)
    except ValueError:
        raise AccessBlocked("东财接口返回了非 JSON 页面，已暂停") from None
    if not isinstance(payload, dict) or payload.get("rc") != 1:
        raise AccessBlocked("东财接口未确认读取成功，已暂停") from None
    return payload


def api_posts(stock, index, delay):
    payload = get_api(LIST_ENDPOINT, delay, code=stock, type=0, p=index, ps=80)
    rows = payload.get("re")
    if str(payload.get("bar_code")) != stock or not isinstance(rows, list):
        raise Incomplete("股吧列表接口返回了无法确认的股票或数据结构")
    return rows


def public_posts(stock, index, delay):
    url = f"https://gubaposthk.eastmoney.com/list,{stock}_{index}.html"
    source = download(url, delay).decode("utf-8")
    pager = re.search(r'data-pager="list,(\d+)_\|(\d+)\|(\d+)\|(\d+)"', source)
    if not pager or pager[1] != stock or int(pager[4]) != index:
        raise Incomplete("公开列表页码或股票未能核实，已暂停")
    total, size = int(pager[2]), int(pager[3])
    if size < 1:
        raise Incomplete("公开列表分页信息异常")
    posts = []
    for block in re.findall(r'<div class="articleh [^"]*">(.*?)</div>', source, re.S):
        link = re.search(r'href="/news,([a-zA-Z0-9_]+),(\d+)\.html"', block)
        if not link or link[1] != stock:
            continue
        count = re.search(r'<span class="l2 a2">\s*([0-9,]+)\s*</span>', block)
        title = re.search(r'title="([^"]*)"', block[link.end():])
        # A rounded display count cannot establish completeness. Read the JSON total.
        posts.append(dict(post_id=link[2], stockbar_code=stock,
                          post_title=html.unescape(title[1]) if title else "",
                          post_comment_count=int(count[1].replace(",", "")) if count else 0,
                          check_count=count is None))
    if not posts and (index - 1) * size < total:
        raise Incomplete("公开列表未解析到同股吧帖子，保留当前页")
    return posts, index * size >= total


def api_page(endpoint, post, index, delay, **params):
    return get_api(endpoint, delay, postid=post, sort=1, sorttype=1, p=index, ps=20, **params)


def api_children(post, parent, expected, delay):
    seen = set()
    index = 1
    while len(seen) < expected:
        payload = api_page(CHILD_ENDPOINT, post, index, delay, replyid=parent)
        detail = payload.get("re")
        rows = detail.get("child_replys") if isinstance(detail, dict) else None
        if not isinstance(rows, list):
            raise Incomplete("楼中楼接口结构无法识别")
        batch = {str(row.get("reply_id")) for row in rows}
        if not batch - seen:
            raise Incomplete("楼中楼已无新增，但未读到接口显示的回复数")
        seen.update(batch)
        yield rows
        index += 1


def api_replies(post, expected, delay, save):
    seen = set()
    parents = set()
    index = 1
    while True:
        payload = api_page(REPLIES_ENDPOINT, post, index, delay)
        rows = payload.get("re")
        if not isinstance(rows, list):
            raise Incomplete("评论接口结构无法识别")
        expected = max(expected, payload.get("reply_total_count") or 0)
        if not rows:
            if len(seen) < expected or len(parents) < (payload.get("count") or 0):
                raise Incomplete(f"显示有 {expected} 条回复，实际可读 {len(seen)} 条")
            return

        def record(items, level, root=None):
            records = []
            for row in items:
                key = str(row.get("reply_id", ""))
                posted = row.get("reply_publish_time")
                text = row.get("reply_text")
                stamp = STAMP.fullmatch(posted) if isinstance(posted, str) else None
                if not key.isdigit() or not stamp or not isinstance(text, str):
                    raise Incomplete("评论编号、正文或发表时间无法解析")
                if str(row.get("source_post_id")) != post:
                    raise Incomplete("评论所属的原帖编号不匹配")
                if row.get("reply_hide") not in (None, 0) or row.get("reply_state") not in (None, 0):
                    continue
                if not text.strip() and row.get("reply_picture"):
                    text = "[图片评论]"
                if not text.strip():
                    raise Incomplete("评论正文为空")
                item = (key, datetime.fromisoformat(posted).isoformat(sep=" "), level, text.strip())
                if key in seen:
                    continue
                seen.add(key)
                sources = row.get("source_reply") or []
                direct = sources[0] if len(sources) == 1 and isinstance(sources[0], dict) else {}
                author = (row.get("reply_user") or {}).get("user_nickname")
                records.append((*item, root, direct.get("source_reply_id"),
                                direct.get("source_reply_user_nickname"), author,
                                row.get("reply_like_count")))
            if records:
                save(records)

        new_parents = {str(row.get("reply_id")) for row in rows} - parents
        if not new_parents:
            raise Incomplete("评论接口重复返回同一批回复")
        parents.update(new_parents)
        record(rows, 1)
        for parent in rows:
            embedded = parent.get("child_replys") or []
            if not isinstance(embedded, list):
                raise Incomplete("内嵌楼中楼结构无法识别")
            record(embedded, 2, parent["reply_id"])
            child_count = max(parent.get("child_reply_count") or 0, parent.get("reply_count") or 0)
            if child_count > len(embedded):
                for children in api_children(post, parent["reply_id"], child_count, delay):
                    record(children, 2, parent["reply_id"])
        published_count = payload.get("count")
        if type(published_count) is int and len(parents) >= published_count and len(seen) >= expected:
            return
        index += 1


SCHEMA = """
CREATE TABLE IF NOT EXISTS boundary (id INTEGER PRIMARY KEY, older INTEGER, reached INTEGER);
INSERT OR IGNORE INTO boundary VALUES(1,0,0);
CREATE TABLE IF NOT EXISTS listing (id INTEGER PRIMARY KEY, mode TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY, spec TEXT, page INTEGER, ended INTEGER);
CREATE TABLE IF NOT EXISTS posts (id TEXT PRIMARY KEY, code TEXT, title TEXT, expected INTEGER,
                                   done INTEGER DEFAULT 0, problem TEXT);
CREATE TABLE IF NOT EXISTS pages (signature TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS comments (post TEXT, id TEXT, timestamp TEXT, level INTEGER, content TEXT,
                                    PRIMARY KEY(post,id,level));
CREATE INDEX IF NOT EXISTS comments_by_time ON comments(timestamp,post,id);
CREATE INDEX IF NOT EXISTS pending_posts ON posts(done) WHERE done=0;
"""


def upgrade(db):
    # SQLite DDL and the cursor reset must succeed together.
    with db:
        db.execute("BEGIN IMMEDIATE")
        for table, columns in (
            ("posts", ("published TEXT", "author TEXT", "views INTEGER", "shares INTEGER", "updated TEXT")),
            ("comments", ("root TEXT", "direct TEXT", "recipient TEXT", "author TEXT", "likes INTEGER")),
        ):
            existing = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
            for column in columns:
                if column.split()[0] not in existing:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
                    if column == "published TEXT":
                        db.execute("DELETE FROM pages")
                        db.execute("DELETE FROM listing")
                        db.execute("UPDATE state SET page=1,ended=0")
                        db.execute("UPDATE posts SET done=0,problem=NULL")


def save_comments(db, post, rows, args):
    records = []
    for row in rows:
        if args.start <= row[1][:10] <= args.end:
            records.append((post, *row, *([None] * (9 - len(row)))))
    with db:
        db.executemany("""INSERT OR REPLACE INTO comments
            (post,id,timestamp,level,content,root,direct,recipient,author,likes)
            VALUES(?,?,?,?,?,?,?,?,?,?)""", records)


def run(db, page, args):
    spec = job_spec(args)
    state = db.execute("SELECT spec,page,ended FROM state").fetchone()
    if state and state[0] != spec:
        raise Incomplete("此 SQLite 属于其他股票或时间范围，请用不同的 --db")
    if not state:
        with db:
            db.execute("INSERT INTO state VALUES(1,?,1,0)", (spec,))
    mode = args.source
    if mode == "http":
        listing = db.execute("SELECT mode FROM listing WHERE id=1").fetchone()
        if listing:
            mode = listing[0]
        else:
            # Older versions used different page parameters. Preserve all collected replies.
            with db:
                db.execute("INSERT INTO listing VALUES(1,'http')")
                db.execute("DELETE FROM pages")
                db.execute("UPDATE state SET page=1,ended=0")
    _, current, ended = db.execute("SELECT spec,page,ended FROM state").fetchone()
    attempted = 0
    older, reached = db.execute("SELECT older,reached FROM boundary").fetchone()

    def process_pending():
        nonlocal attempted
        if args.mode == "posts":
            return True
        pending = db.execute(
            "SELECT id,code,expected FROM posts WHERE done=0 AND problem IS NULL ORDER BY rowid"
        ).fetchall()
        for post, code, expected in pending:
            if attempted >= args.post_batch:
                return False
            attempted += 1
            if attempted == 1 or attempted % 5 == 0:
                print(f"处理第 {current} 页之前的待查帖，本批第 {attempted} 帖", file=sys.stderr, flush=True)
            def save(rows):
                save_comments(db, post, rows, args)

            try:
                if args.source == "http":
                    api_replies(post, expected, args.delay, save)
                else:
                    replies(page, f"/news,{code},{post}.html", expected, args.delay, save)
            except Exception as exc:
                if not isinstance(exc, Incomplete) or isinstance(exc, AccessBlocked):
                    raise
                with db:
                    db.execute("UPDATE posts SET problem=? WHERE id=?", (str(exc), post))
                continue
            with db:
                db.execute("UPDATE posts SET done=1,problem=NULL WHERE id=?", (post,))
        return True

    if not process_pending():
        return "已达到本批帖子数"
    for _ in range(args.list_batch):
        if ended:
            break
        print(f"读取 {mode} 列表第 {current} 页", file=sys.stderr, flush=True)
        last = False
        if mode == "http":
            posts = api_posts(args.stock, current, args.delay)
        elif mode == "public":
            posts, last = public_posts(args.stock, current, args.delay)
        else:
            navigate(page, f"/list,{args.stock}_{current}.html", args.delay)
            posts = parse_posts(page.content())
        signature = json.dumps([str(row.get("post_id")) for row in posts])
        repeated = db.execute("SELECT 1 FROM pages WHERE signature=?", (signature,)).fetchone()
        if repeated and mode == "http":
            # The public list has independent page boundaries. Start at its first page.
            mode, current = "public", 1
            with db:
                db.execute("UPDATE listing SET mode='public' WHERE id=1")
                db.execute("UPDATE state SET page=1")
                db.execute("DELETE FROM pages")
            posts, last = public_posts(args.stock, current, args.delay)
            signature = json.dumps([str(row.get("post_id")) for row in posts])
        elif repeated:
            return "股吧重复返回同一列表页，疑似已触及翻页上限"
        if not posts:
            with db:
                db.execute("UPDATE state SET ended=1")
            ended = True
            break
        # Only the API exposes year-qualified last activity for the whole page.
        if mode == "http" and not args.full_scan:
            dates = [row.get("post_last_time") for row in posts]
            outside = all(isinstance(t, str) and STAMP.fullmatch(t) and t[:10] < args.start
                          for t in dates)
            older = older + 1 if outside else 0
            reached = older >= 2
        batch = []
        for row in posts:
            post = str(row.get("post_id", ""))
            expected = row.get("post_comment_count")
            code = str(row.get("stockbar_code") or args.stock)
            if not re.fullmatch(r"[A-Za-z0-9_]{1,32}", code):
                code = args.stock
            if args.source == "http" and code != args.stock:
                continue
            if not post.isdigit():
                raise Incomplete("列表含无法识别的帖子编号")
            if type(expected) is not int or expected < 0:
                raise Incomplete("列表返回了无法识别的评论数量")
            published = row.get("post_publish_time")
            if isinstance(published, str) and STAMP.fullmatch(published) and published[:10] > args.end:
                continue
            if not isinstance(published, str) or not STAMP.fullmatch(published):
                published = None
            updated = row.get("post_last_time")
            if (not args.full_scan and mode == "http" and published and published[:10] < args.start
                    and isinstance(updated, str) and STAMP.fullmatch(updated) and updated[:10] < args.start):
                continue
            needs_comments = bool(expected or row.get("check_count"))
            batch.append((post, code, str(row.get("post_title") or ""), expected,
                          int(not needs_comments), published, row.get("user_nickname"),
                          row.get("post_click_count"), row.get("post_forward_count"), updated))
        with db:
            db.executemany(
                """INSERT INTO posts(id,code,title,expected,done,published,author,views,shares,updated)
                   VALUES(?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET
                     done=CASE WHEN excluded.expected>posts.expected THEN 0 ELSE posts.done END,
                     problem=CASE WHEN excluded.expected>posts.expected THEN NULL ELSE posts.problem END,
                     expected=max(posts.expected,excluded.expected),
                     published=coalesce(excluded.published,posts.published),
                     author=coalesce(excluded.author,posts.author),
                     views=coalesce(excluded.views,posts.views),
                     shares=coalesce(excluded.shares,posts.shares),
                     updated=coalesce(excluded.updated,posts.updated)""", batch)
            db.execute("INSERT INTO pages VALUES(?)", (signature,))
            current += 1
            ended = last or reached
            db.execute("UPDATE boundary SET older=?,reached=?", (older, int(reached)))
            db.execute("UPDATE state SET page=?,ended=?", (current, int(ended)))
        if not process_pending():
            return "已达到本批帖子数"
    if reached:
        return "已连续两页早于起始日"
    return "已到达网站可见列表末尾" if ended else "已达到本批列表页数"


BATCH_LIMITS = {"已达到本批帖子数", "已达到本批列表页数"}


def collect(db, page, args):
    with db:
        if args.retry_failed:
            db.execute("UPDATE posts SET problem=NULL WHERE done=0")
    previous = None
    while True:
        reason = run(db, page, args)
        if args.single_batch or reason not in BATCH_LIMITS:
            return reason
        progress = db.execute("""SELECT page,ended,(SELECT mode FROM listing),
            (SELECT count(*) FROM posts WHERE done=0 AND problem IS NULL) FROM state""").fetchone()
        if progress == previous:
            return "页码与待查数量未变化，停止重复执行"
        previous = progress
        export(db, args.csv, args)


def safe_cell(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def export(db, target, args):
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    counts = [0, 0, 0]
    query = """
        SELECT p.id,p.title,p.code,NULL,NULL,0,NULL,p.published,p.author,p.views,
               p.expected,p.shares,p.updated,NULL,NULL,NULL,NULL,NULL
        FROM posts p WHERE ?!='comments' AND substr(p.published,1,10) BETWEEN ? AND ?
        UNION ALL
        SELECT p.id,p.title,p.code,c.id,c.timestamp,c.level,c.content,p.published,p.author,p.views,
               p.expected,p.shares,p.updated,c.root,c.direct,c.recipient,c.author,c.likes
        FROM comments c JOIN posts p ON p.id=c.post WHERE ?!='posts'
    """
    if args.mode == "comments":
        query += " ORDER BY 5,1,4"
    else:
        query += " ORDER BY 8 DESC,1,6,5,4"
    with temp.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(("post_id", "post_title", "post_url", "comment_id", "comment_time_cn",
                         "level", "comment_text", "post_time_cn", "post_author", "views",
                         "post_comment_count", "shares", "last_update_cn", "root_comment_id",
                         "reply_to_comment_id", "reply_to_user", "comment_author", "likes"))
        for record in db.execute(query, (args.mode, args.start, args.end, args.mode)):
            row = list(record)
            row[2] = f"{HOST}/news,{row[2]},{row[0]}.html"
            counts[row[5]] += 1
            writer.writerow(map(safe_cell, row))
    temp.replace(target)
    return counts


def launch_browser(chromium, executable_path, auto_install):
    if executable_path:
        return chromium.launch(executable_path=executable_path)

    from playwright.sync_api import Error

    options = [{}, {"channel": "chrome"}, {"channel": "msedge"}]
    for binary in ("chromium", "chromium-browser", "google-chrome"):
        path = shutil.which(binary)
        if path:
            options.append({"executable_path": path})
    for option in options:
        try:
            return chromium.launch(**option, timeout=10000)
        except Error:
            continue

    if not auto_install:
        raise Incomplete("找不到可用的 Chromium、Chrome 或 Edge")
    try:
        subprocess.run(
            [sys.executable, "-m", "playwright", "install", "chromium", "--only-shell"],
            check=True,
            capture_output=True,
            timeout=90,
        )
    except subprocess.TimeoutExpired:
        raise Incomplete("自动下载 Chromium 超时，无法加载楼内评论") from None
    except subprocess.CalledProcessError as exc:
        log = (exc.stdout or b"") + (exc.stderr or b"")
        if b"code 403" in log or b"403 Forbidden" in log:
            raise Incomplete("Chromium 下载被当前环境拦截（HTTP 403）") from None
        raise Incomplete("自动安装 Chromium 失败，无法加载楼内评论") from None
    try:
        return chromium.launch(timeout=15000)
    except Error:
        raise Incomplete("Chromium 已下载，但当前环境无法启动浏览器") from None


def job_spec(args):
    fields = [args.stock, args.start, args.end]
    if args.source == "http":
        fields.append("http")
    if args.full_scan:
        fields.append("full-scan")
    return json.dumps(fields)


def main():
    today = datetime.now(CHINA).date()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stock")
    parser.add_argument("--start", type=date.fromisoformat, default=today - timedelta(days=6))
    parser.add_argument("--end", type=date.fromisoformat, default=today)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--csv", required=True, type=Path)
    parser.add_argument("--list-batch", type=int, default=10)
    parser.add_argument("--post-batch", type=int, default=50)
    parser.add_argument("--single-batch", action="store_true", help="只处理一批")
    parser.add_argument("--retry-failed", action="store_true", help="重新检查有缺口的帖子一次")
    parser.add_argument("--full-scan", action="store_true", help="关闭日期提前终止，使用独立数据库")
    parser.add_argument("--delay", type=float, default=1.5)
    parser.add_argument("--mode", choices=("all", "posts", "comments"), default="all")
    parser.add_argument("--source", choices=("http", "browser"), default="http")
    parser.add_argument("--chromium-path")
    parser.add_argument("--no-browser-install", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9]{6}", args.stock):
        parser.error("股票代码应为六位数字")
    if args.start > args.end or min(args.list_batch, args.post_batch) < 1 or not 1 <= args.delay < float("inf"):
        parser.error("日期或批次参数无效，delay 至少一秒")
    if args.db.resolve() in {args.csv.resolve(), args.csv.with_name(args.csv.name + ".tmp").resolve()}:
        parser.error("SQLite 和 CSV 必须使用不同路径")
    args.start, args.end = args.start.isoformat(), args.end.isoformat()
    args.db.parent.mkdir(parents=True, exist_ok=True)
    # A separate SQLite lock lets the main job commit checkpoints independently.
    lock_path = args.db.resolve().with_name(args.db.resolve().name + ".lock")
    if args.csv.resolve() == lock_path:
        parser.error("CSV 路径与进度锁冲突")
    with closing(sqlite3.connect(lock_path, timeout=0)) as lock:
        try:
            lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower():
                raise
            print(json.dumps(dict(status="running", auto_retry=False,
                                  reason="同一任务仍在运行，请等待原进程"), ensure_ascii=False))
            return 0
        return execute(args, parser)


def execute(args, parser):
    with closing(sqlite3.connect(args.db)) as db:
        db.executescript(SCHEMA)
        state = db.execute("SELECT spec FROM state").fetchone()
        if state and state[0] != job_spec(args):
            parser.error("SQLite 属于其他股票、日期区间或采集模式，请换一个 --db")
        upgrade(db)
        reason = ""
        try:
            if args.source == "http":
                reason = collect(db, None, args)
            else:
                from playwright.sync_api import sync_playwright

                with sync_playwright() as playwright:
                    browser = launch_browser(playwright.chromium, args.chromium_path, not args.no_browser_install)
                    reason = collect(db, browser.new_page(), args)
        except KeyboardInterrupt:
            reason = "用户中断"
        except Exception as exc:
            reason = str(exc)
        roots, first, nested = export(db, args.csv, args)
        unknown = db.execute("SELECT count(*) FROM posts WHERE published IS NULL").fetchone()[0]
        if args.mode == "comments":
            unknown = 0
        state = db.execute("SELECT page,ended FROM state").fetchone()
        pending, problems = db.execute("SELECT count(*),count(problem) FROM posts WHERE done=0").fetchone()
        if args.mode == "posts":
            pending = problems = 0
        count = first + nested
        mode = db.execute("SELECT mode FROM listing WHERE id=1").fetchone()
        scanned = bool(state and state[1] and not pending and not unknown)
        if scanned:
            status = "complete"
        elif args.single_batch and reason in BATCH_LIMITS:
            status = "paused"
        elif state and state[1] and (problems or unknown):
            status = "partial"
            reason = f"{reason}，{problems} 帖回复有缺口，{unknown} 帖缺少时间"
        else:
            status = "stopped"
        print(json.dumps(dict(status=status, auto_retry=False, stock=args.stock, source=args.source, mode=args.mode, post_count=roots,
                              first_level=first, nested=nested, unknown_post_dates=unknown,
                              start=args.start, end=args.end, comment_count=count,
                              listing_mode=mode[0] if mode else args.source,
                              next_list_page=state[0] if state else 1, pending_posts=pending,
                              problem_posts=problems, visible_scan_finished=scanned,
                              reason=reason, csv=str(args.csv), db=str(args.db)), ensure_ascii=False))
        return 0 if status in ("complete", "partial") else 2


if __name__ == "__main__":
    sys.exit(main())
