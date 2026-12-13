import gzip
import http.client
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import quote

from judge import judge


ROOT = Path(__file__).resolve().parents[1]
STATIC_DIR = ROOT / "static"

# 认证提交这条链路要真的走进判题器，所以题号必须选数据已入库的（`*_made/`）；
# `data/openjudge/tests/**` 下抓取的数据不入库，用它会让新克隆的仓库跑不通。
SUBMIT_BOOK = "pctbook"
SUBMIT_PROBLEM = "E03406"

# 内容哈希命名的题面图片。取自镜像清单而不是写死一个文件名：
# 清单变了这里跟着变，图片被换名也不会变成一条假绿的用例。
MIRROR_IMAGE_PATH = next(
    entry["path"] for entry in sorted(
        json.loads((STATIC_DIR / "openjudge" / "images" / "manifest.json")
                   .read_text(encoding="utf-8"))["assets"].values(),
        key=lambda item: item["path"])
    if "/images/mirror/" in entry["path"])


def request(port, method, path, body=None, cookie=None, extra_headers=None):
    # 8 秒对判题类请求太紧：一次提交要真的跑完全部测试点，编译型语言还要先编译，
    # 而闸门是全量跑（`full_sweep` 之后机器正忙）。2026-07-28 就这么假红过一次。
    # 服务端启动等待早已因同样的原因从 8 秒放宽到 30 秒，这里一直没跟上。
    # **一个偶尔发红的闸门，正是让真红被忽略的机制** —— 宁可等久一点。
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    headers = {"Content-Type": "application/json"}
    if cookie:
        headers["Cookie"] = cookie
    if extra_headers:
        headers.update(extra_headers)
    payload = json.dumps(body).encode() if body is not None else None
    connection.request(method, path, payload, headers)
    response = connection.getresponse()
    raw = response.read()
    response_headers = dict(response.getheaders())
    connection.close()
    return response.status, response_headers, raw


# 复核撤下、等返工的 Codeforces 题：903C/2140B 是数据或 checker 造错（2026-09-10 Codex 止血），
# 其余 17 道是判别力为零 —— 21 组期望输出完全相同，或整题只有 1 组样例数据，
# 一个不读输入、只 print 常量的程序就能拿 Accepted。集合本身也是判据：谁加谁减都要动这里。
# 2026-09-17 最后六道也按单题流水线重建接回，撤下集合清空；以后再撤题要同步写进这里。
WITHHELD_CODEFORCES = set()
# 同日按单题流水线（samplecode + producecase + valid + 暴力 oracle）补到 21 组的 17 道。
REBUILT_2026_09_17_CODEFORCES = (
    "894E", "1000E", "986D", "1970E2", "1970E3", "2167F", "2171G", "2192D", "2194E",
    "2195E", "2205D", "2218G", "2227D", "2227E", "2227F", "2227H", "2228D",
)
# 同日判题器支持特判与交互后接回的 12 道：7 道答案不唯一（checker.py）、5 道交互（interactor.py）。
# 2201G 题面只允许 n∈{5,1001}，整个输入域只有 2 组。
SPECIAL_JUDGE_CODEFORCES = {"37C": "checker", "1793C": "checker", "2146D1": "checker", "2171F": "checker",
                            "2195H": "checker", "2201G": "checker", "2208D1": "checker",
                            "2109C1": "interactor", "2109C2": "interactor", "2109C3": "interactor",
                            "2173E": "interactor", "2209C": "interactor"}


class ServerApiTests(unittest.TestCase):
    def registration_payload(self, username, password):
        return self.registration_payload_for(self.port, username, password)

    def registration_payload_for(self, port, username, password):
        _, _, page = request(port, "GET", "/register/")
        html = page.decode("utf-8")
        token = re.search(r'name="captcha_token" value="([^"]+)"', html).group(1)
        left, right = map(int, re.search(r'class="captcha-question">(\d+) \+ (\d+)', html).groups())
        return {"email": username + "@example.com", "username": username,
                "password": password, "confirm_password": password,
                "captcha_token": token, "captcha_answer": str(left + right)}

    def register_and_login(self, username, password):
        status, _, body = request(self.port, "POST", "/api/user/register",
                                  self.registration_payload(username, password))
        self.assertEqual(status, 200)
        result = json.loads(body)
        if "activation_link" in result:
            query = result["activation_link"].split("?", 1)[1]
            status, _, _ = request(self.port, "GET", "/auth/activate/?" + query)
            self.assertEqual(status, 200)
        status, headers, _ = request(self.port, "POST", "/api/user/login",
                                     {"username": username, "password": password})
        self.assertEqual(status, 200)
        return headers["Set-Cookie"].split(";", 1)[0]

    @classmethod
    def setUpClass(cls):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            cls.port = sock.getsockname()[1]
        cls.db_file = tempfile.NamedTemporaryFile(prefix="cs101-t001-", suffix=".db", delete=False)
        cls.db_file.close()
        cls.addClassCleanup(os.unlink, cls.db_file.name)
        environment = os.environ.copy()
        environment.update({
            "CS101_HOST": "127.0.0.1",
            "CS101_PORT": str(cls.port),
            "CS101_DB": cls.db_file.name,
            "CS101_ADMIN_PASSWORD": "T001-admin-only",
            # 套件靠响应里的 activation_link 完成激活；生产上这条兜底是关着的
            # （开着等于「知道邮箱就能拿到该邮箱的账号链接」），所以测试里显式打开，
            # 让「这是开发专用行为」在代码里看得见，而不是依赖它恰好默认开着。
            "CS101_SHOW_ACCOUNT_LINKS": "1",
            # 私有题库用夹具（编的题），不用本机 data/private/ 里的真私有题：CI 上没有它，
            # 本机有也不该让测试结果随私有题增减而变
            "CS101_PRIVATE_DIR": str(ROOT / "tests" / "fixtures" / "private_book"),
        })
        for key in ("CS101_SMTP_HOST", "CS101_SMTP_PORT", "CS101_SMTP_USER",
                    "CS101_SMTP_PASSWORD", "CS101_SMTP_FROM", "CS101_PUBLIC_URL"):
            environment.pop(key, None)
        environment["CS101_PUBLIC_URL"] = "http://10.129.81.235:8000"
        environment["CS101_LOAD_DOTENV"] = "0"
        # 服务端日志写文件而不是 PIPE，有两个理由：
        # ①**留现场**。闸门偶发 `errors=1`，而 PIPE 里的内容只在启动失败时被读，
        #   跑到一半出错的话服务端当时在做什么就永远丢了 —— 前两次假红都是这么查不下去的。
        #   路径固定，跑完还在，下次红了直接看它。
        # ②不占管道缓冲区。PIPE 从不排空，写满（约 64 KiB）服务端就会阻塞在 write 上。
        #   实测当前一轮约 14 KiB、余量还够，但用例只会越来越多，没必要留这颗雷。
        cls.log_path = Path(tempfile.gettempdir()) / "cs101-test-server.log"
        cls.log_file = cls.log_path.open("w", encoding="utf-8")
        cls.addClassCleanup(cls.log_file.close)
        cls.process = subprocess.Popen(
            [sys.executable, "server.py"], cwd=ROOT, env=environment,
            stdout=cls.log_file, stderr=subprocess.STDOUT, text=True,
        )
        # 先登记清理再等待：即使服务端起不来、setUpClass 抛异常，
        # addClassCleanup 也会跑，不会漏下孤儿进程和临时库文件。
        cls.addClassCleanup(cls._stop_server)
        # 8 秒在单跑这个文件时够用，但闸门是 `unittest discover` 全量跑（64 项），
        # 机器有负载时服务端启动会慢过去 —— 2026-07-27 就这么假红过一次。
        # **一个偶尔发红的闸门，正是让真红被忽略的机制**：swiftc 那次红了四个提交
        # 没人管，靠的就是「反正它有时会抽风」这种心理。宁可等久一点。
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                status, _, _ = request(cls.port, "GET", "/api/me")
                if status == 200:
                    cls._unthrottle_registration()
                    return
            except (ConnectionRefusedError, OSError):
                time.sleep(0.05)
        cls._stop_server()
        cls.log_file.flush()
        tail = cls.log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
        raise RuntimeError(f"server did not start；日志见 {cls.log_path}\n{tail or '<空>'}")

    @classmethod
    def _unthrottle_registration(cls):
        """整个套件都从 127.0.0.1 注册，会撞上注册限频（默认按来源地址计数）。

        所以这里显式把它关掉，让套件不依赖默认额度是多少；
        专门测限频的那条用例自己再把额度调回小值。
        """
        status, headers, _ = request(cls.port, "POST", "/api/login",
                                     {"username": "GMyhf", "password": "T001-admin-only"})
        if status != 200:
            return
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        request(cls.port, "POST", "/api/settings",
                {"quotas": {"register": {"limit": 0, "window": 600}}}, cookie=cookie)

    @classmethod
    def _stop_server(cls):
        if cls.process.poll() is None:
            cls.process.terminate()
            try:
                cls.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                cls.process.kill()
                cls.process.wait()

    def test_submit_requires_authentication(self):
        status, _, body = request(self.port, "POST", "/api/submit", {
            "book": SUBMIT_BOOK, "problem": SUBMIT_PROBLEM, "language": "python", "source": "print(1)",
        })
        self.assertEqual(status, 401)
        self.assertIn(b"Unauthorized", body)

    def test_activation_link_uses_configured_public_url(self):
        result = self.registration_payload("LanLinkUser", "T001-password")
        status, _, body = request(self.port, "POST", "/api/user/register", result)
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertTrue(payload["activation_link"].startswith("http://10.129.81.235:8000/auth/activate/"))

    def test_home_navigation_has_submission_user_link_and_account_menu(self):
        status, _, body = request(self.port, "GET", "/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8", errors="replace")
        # 2026-07-26：导航重构后容器 id 是 account-control（原 user-menu），
        # 登录后 #account 的 href 由前端脚本改成 /history/?mine=1。断言跟着改成
        # **功能仍在**的证据，而不是旧的 DOM 名字。
        self.assertIn('id="account-control"', text)
        self.assertIn('id="account"', text)
        self.assertIn('href="/settings/">个人信息</a>', text)
        self.assertIn('href="/account/">账户设置</a>', text)
        self.assertIn('id="logout"', text)

    def test_register_login_session_and_authenticated_submit(self):
        username = "t001_user"
        cookie = self.register_and_login(username, "T001-password")

        status, _, body = request(self.port, "GET", "/api/me", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"authenticated": True, "user": username})

        status, _, _ = request(self.port, "POST", "/api/logout", cookie=cookie)
        self.assertEqual(status, 200)
        status, _, body = request(self.port, "GET", "/api/me", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["authenticated"], False)

        status, headers, _ = request(self.port, "POST", "/api/user/login", {
            "username": username.upper(), "password": "T001-password",
        })
        self.assertEqual(status, 200)
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        status, _, body = request(self.port, "GET", "/api/me", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"authenticated": True, "user": username})
        duplicate = self.registration_payload("T001_USER", "T001-other-password")
        status, _, _ = request(self.port, "POST", "/api/user/register", duplicate)
        self.assertEqual(status, 409)
        status, _, body = request(self.port, "POST", "/api/submit", {
            "book": SUBMIT_BOOK, "problem": SUBMIT_PROBLEM, "language": "python",
            "source": "print('wrong')",
        }, cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["status"], "Wrong Answer")

    def test_account_settings_changes_password(self):
        username = "t006_account"
        old_password = "T006-password"
        new_password = "T006-new-password"
        cookie = self.register_and_login(username, old_password)
        status, _, _ = request(self.port, "GET", "/account/", cookie=cookie)
        self.assertEqual(status, 200)
        status, _, _ = request(self.port, "POST", "/api/user/change-password", {
            "current_password": "wrong", "new_password": new_password,
            "confirm_password": new_password,
        }, cookie=cookie)
        self.assertEqual(status, 400)
        status, _, _ = request(self.port, "POST", "/api/user/change-password", {
            "current_password": old_password, "new_password": new_password,
            "confirm_password": new_password,
        }, cookie=cookie)
        self.assertEqual(status, 200)
        status, headers, _ = request(self.port, "POST", "/api/user/login", {
            "username": username, "password": new_password,
        })
        self.assertEqual(status, 200)

    def test_nickname_cannot_impersonate_another_account(self):
        """排名页显示的是昵称、链接才是用户名 —— 昵称能随便取，就能冒充同学。

        实测过：BobY 把昵称设成 AliceX，排行榜上就出现两个 AliceX。
        对课程排行榜来说这不是理论风险，学生看不出来，看出来了也说不清。
        只拦「别人的用户名」——自己的当然可以，那本来就是默认值。
        """
        first = self.register_and_login("t029_nick_a", "T029-password")
        second = self.register_and_login("t029_nick_b", "T029-password")

        for taken in ("t029_nick_a", "T029_NICK_A", "GMyhf"):
            status, _, body = request(self.port, "POST", "/api/profile",
                                      {"nickname": taken}, cookie=second)
            self.assertEqual(status, 409, f"{taken} 应被拦下：{body}")

        # 自己的用户名、以及普通昵称，都要照常能设
        for allowed in ("t029_nick_b", "鲍勃"):
            status, _, body = request(self.port, "POST", "/api/profile",
                                      {"nickname": allowed}, cookie=second)
            self.assertEqual(status, 200, body)
            self.assertEqual(json.loads(body)["nickname"], allowed)
        status, _, _ = request(self.port, "POST", "/api/profile",
                               {"nickname": "爱丽丝"}, cookie=first)
        self.assertEqual(status, 200)

    def test_nickname_is_escaped_where_it_is_shown(self):
        """昵称是用户可控文本，排名页要显示它 —— 渲染必须转义。"""
        _, _, body = request(self.port, "GET", "/book/pctbook/ranking/")
        text = body.decode("utf-8", errors="replace")
        self.assertIn("userLink(r.user, r.name)", text)
        self.assertIn("${esc(label)}</a>", text)

    def test_profile_nickname_defaults_updates_and_appears_in_ranking(self):
        username = "t006_profile"
        nickname = "算法练习生"
        cookie = self.register_and_login(username, "T006-password")

        with sqlite3.connect(self.db_file.name) as db:
            stored = db.execute("select nickname from users where username = ?", (username,)).fetchone()
        self.assertEqual(stored, (username,))

        status, _, body = request(self.port, "GET", "/settings/", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("个人信息", body.decode("utf-8"))
        status, _, body = request(self.port, "GET", "/api/profile", cookie=cookie)
        self.assertEqual(json.loads(body), {"username": username, "nickname": username})

        status, _, _ = request(self.port, "POST", "/api/profile", {"nickname": "   "}, cookie=cookie)
        self.assertEqual(status, 400)
        status, _, body = request(self.port, "POST", "/api/profile",
                                  {"nickname": "  " + nickname + "  "}, cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["nickname"], nickname)

        status, _, _ = request(self.port, "POST", "/api/submit", {
            "book": SUBMIT_BOOK, "problem": SUBMIT_PROBLEM, "language": "python",
            "source": "print('wrong')",
        }, cookie=cookie)
        self.assertEqual(status, 200)
        status, _, body = request(self.port, "GET", "/api/books/pctbook/", cookie=cookie)
        payload = json.loads(body)
        ranking_row = next(item for item in payload["ranking"] if item["user"] == username)
        status_row = next(item for item in payload["status"] if item["user"] == username)
        self.assertEqual(ranking_row["name"], nickname)
        self.assertEqual(status_row["name"], nickname)
        self.assertEqual(status_row["source_bytes"], len("print('wrong')".encode()))
        self.assertIn(SUBMIT_PROBLEM, status_row["title"])

        filters = f"?problem={SUBMIT_PROBLEM}&name={quote('练习生')}"
        status, _, body = request(self.port, "GET", "/api/books/pctbook/" + filters,
                                  cookie=cookie)
        self.assertEqual(status, 200)
        filtered = json.loads(body)
        self.assertEqual(filtered["filters"], {"problem": SUBMIT_PROBLEM, "name": "练习生"})
        self.assertTrue(filtered["status"])
        self.assertTrue(all(row["user"] == username and row["problem"] == SUBMIT_PROBLEM
                            for row in filtered["status"]))
        status, _, body = request(self.port, "GET", "/api/books/pctbook/?name=not-a-nickname",
                                  cookie=cookie)
        self.assertEqual(json.loads(body)["status"], [])

        page = (ROOT / "book.html").read_text(encoding="utf-8")
        self.assertIn("{text:'提交人'}", page)
        self.assertIn("userLink(r.user, r.name)", page)
        self.assertNotIn("{text:'用户'}", page)
        self.assertIn("userLink(s.user, s.name)", page)
        self.assertIn("{text:'代码长度'", page)
        self.assertIn('name="problem"', page)
        self.assertIn('name="name"', page)
        self.assertIn("${esc(s.problem)}:${esc(titleOf", page)

    def test_profile_requires_login(self):
        status, headers, _ = request(self.port, "GET", "/settings/")
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], "/auth/login/")
        status, _, _ = request(self.port, "POST", "/api/profile", {"nickname": "nobody"})
        self.assertEqual(status, 401)

    def test_admin_can_set_profile_nickname(self):
        status, headers, _ = request(self.port, "POST", "/api/login", {
            "username": "GMyhf", "password": "T001-admin-only",
        })
        self.assertEqual(status, 200)
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        status, _, body = request(self.port, "POST", "/api/profile",
                                  {"nickname": "课程管理员"}, cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["nickname"], "课程管理员")
        status, _, body = request(self.port, "GET", "/api/profile", cookie=cookie)
        self.assertEqual(json.loads(body), {"username": "GMyhf", "nickname": "课程管理员"})

    def test_problem_catalog_page_is_served(self):
        status, _, body = request(self.port, "GET", "/problems/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8", errors="replace")
        self.assertIn("题库目录", text)
        self.assertIn("/api/catalog", text)          # 目录页的数据来源

    def test_recent_page_is_served_with_filters_and_theme(self):
        status, _, body = request(self.port, "GET", "/recent/?range=10")
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        self.assertIn("最近 10 天", text)
        self.assertIn("最近 30 天", text)
        self.assertIn("最近 3 个月", text)
        self.assertIn("/static/recent.js", text)
        self.assertIn("/static/theme.css", text)
        self.assertNotIn("__THEME_HEAD__", text)

    def test_birthday_gift_book_entries_reuse_canonical_test_data(self):
        rows = json.loads((ROOT / "data/openjudge/catalog.json").read_text())["problems"]
        canonical = next(p for p in rows if (p["book"], p["id"]) == ("practice", "04107"))
        source = (ROOT / "data/openjudge/tests/4000-8210/04107_made/samplecode.py").read_text()
        for book, problem in (("pctbook", "E04107"), ("routine", "04107")):
            with self.subTest(book=book):
                row = next(p for p in rows if (p["book"], p["id"]) == (book, problem))
                self.assertEqual(row["test_cases"], canonical["test_cases"])
                self.assertEqual(row["global_number"], canonical["global_number"])
                status, _, body = request(self.port, "GET", f"/{book}/{problem}/")
                self.assertEqual(status, 200)
                self.assertIn("19岁生日礼物".encode(), body)
                result = judge(book, problem, "python", source)
                self.assertEqual((result["status"], result["cases"]),
                                 ("Accepted", len(canonical["test_cases"])))

    def test_catalog_exposes_display_book_names(self):
        status, _, body = request(self.port, "GET", "/api/catalog")
        self.assertEqual(status, 200)
        meta = json.loads(body)["book_meta"]
        self.assertEqual(meta["practice"]["name"], "题库（包括计概、数算题目）")
        catalog = json.loads((ROOT / "data/openjudge/catalog.json").read_text())
        self.assertEqual(meta["practice"]["count"], sum(
            item["book"] == "practice" for item in catalog["problems"]))
        status, _, summary = request(self.port, "GET", "/api/catalog?summary=1")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(summary)["book_meta"], meta)
        self.assertEqual(meta["pctbook"]["name"], "计算思维算法实践")

    def test_codeforces_4a_is_a_local_judgeable_problem(self):
        status, _, body = request(self.port, "GET", "/codeforces/4A/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8", errors="replace")
        self.assertIn("A. Watermelon", text)
        self.assertIn("Codeforces", text)

        status, _, body = request(self.port, "GET", "/api/catalog")
        payload = json.loads(body)
        catalog = json.loads((ROOT / "data/openjudge/catalog.json").read_text())
        self.assertEqual(payload["book_meta"]["codeforces"],
                         {"name": "Codeforces 题库", "count": sum(
                             item["book"] == "codeforces" for item in catalog["problems"])})
        row = next(item for item in payload["problems"]
                   if (item["book"], item["id"]) == ("codeforces", "4A"))
        self.assertEqual((row["title"], row["test_count"]), ("A. Watermelon", 21))
        self.assertEqual((row["source"], row["source_url"]),
                         ("codeforces", "https://codeforces.com/problemset/problem/4/A"))

        accepted = judge("codeforces", "4A", "python", """w = int(input())
print(\"YES\" if w > 2 and w % 2 == 0 else \"NO\")
""")
        self.assertEqual((accepted["status"], accepted["cases"]), ("Accepted", 21), accepted)
        mutant = judge("codeforces", "4A", "python", """w = int(input())
print(\"YES\" if w % 2 == 0 else \"NO\")
""")
        self.assertEqual((mutant["status"], mutant["case"]), ("Wrong Answer", 2), mutant)

    def test_practice_31378_is_mirrored_and_runs_its_sample(self):
        """31378 是私有题 1000000 发到平台后的公开版（2026-10-09）。

        题面是 oj-problem-tools 产的 OJ Inject 页：正文压在 gzip 里，这类页面出过两次
        「运行样例」拿不到样例的事（零宽空格、markdown-body 嵌套 div），所以把样例也钉住。
        """
        status, _, body = request(self.port, "GET", "/practice/31378/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8", errors="replace")
        self.assertIn("31378:KMP 字符比较次数（nextval）", text)
        self.assertIn("nextval[j] = nextval[next[j]]", text)
        samples = json.loads(re.search(r"const SAMPLES = (\{.*?\});\n", text).group(1))
        self.assertEqual(samples["cases"],
                         [{"input": "BAAABBBAA\nBAAABBBCDDDCCHHHHBBBAAABBBAADD", "output": "31 19"}])
        mirrored = (ROOT / "data/openjudge/pages/practice__31378.html").read_text(encoding="utf-8")
        self.assertRegex(mirrored, r"全局题号\s*</dt>\s*<dd>\s*31378")

        catalog = json.loads((ROOT / "data/openjudge/catalog.json").read_text(encoding="utf-8"))
        disk = [item for item in catalog["problems"] if item.get("global_number") == 31378]
        self.assertEqual([(item["book"], item["id"], item["test_count"]) for item in disk],
                         [("practice", "31378", 21)])

    def test_non_string_book_is_rejected_without_closing_the_connection(self):
        cookie = self._admin_cookie()
        for book in ([], {}, None, 123):
            for path in ("/api/run", "/api/submit"):
                with self.subTest(book=book, path=path):
                    status, _, body = request(self.port, "POST", path, {
                        "book": book, "problem": "1000000", "language": "python",
                        "source": "print(1)"}, cookie=cookie)
                    self.assertEqual(status, 404)
                    self.assertEqual(json.loads(body)["status"], "Problem Not Found")

    def test_offline_books_are_hidden_and_unavailable_to_all_users(self):
        offline = {"25dsapre", "dsapre"}
        raw = json.loads((ROOT / "data/openjudge/catalog.json").read_text())
        public = [p for p in raw["problems"] if p["book"] not in offline | {"private"}]
        def key(item):
            match = re.search(r"(\d+)$", item["id"])
            return int(match.group(1)) if match else (item["book"], item["id"])
        total = len({key(p) for p in public})
        tested = len({key(p) for p in public if p.get("test_count", 0) > 0})
        admin = self._admin_cookie()
        student = self.register_and_login("offline_viewer", "Offline-pass-123")
        for viewer in (None, student, admin):
            for query in ("/api/catalog", "/api/catalog?summary=1"):
                status, _, body = request(self.port, "GET", query, cookie=viewer)
                self.assertEqual(status, 200)
                payload = json.loads(body)
                self.assertTrue(offline.isdisjoint(payload["book_meta"]))
                self.assertFalse(any(p["book"] in offline for p in payload["problems"]))
                if "summary" in query:
                    self.assertEqual(payload["total"], total)
                    self.assertEqual(payload["tested_count"], tested)
                else:
                    self.assertEqual(payload["unique_total"], total)
                    self.assertEqual(payload["unique_tested_count"], tested)
            for book in offline:
                problem = next(p["id"] for p in raw["problems"] if p["book"] == book)
                for path in (f"/{book}", f"/{book}/", f"/{book}/{problem}/",
                             f"/{book}/{problem}/submit/", f"/{book}/{problem}/statistics/",
                             f"/book/{book}", f"/book/{book}/", f"/book/{book}/ranking/",
                             f"/book/{book}/status/", f"/book/{book}/user/GMyhf/",
                             f"/book/{book}/solution/1/", f"/api/books/{book}/",
                             f"/api/books/{book}/user/GMyhf/", f"/api/books/{book}/solution/1/",
                             f"/book/%{ord(book[0]):02x}{book[1:]}/"):
                    with self.subTest(viewer=viewer is not None, path=path):
                        self.assertEqual(request(self.port, "GET", path, cookie=viewer)[0], 404)
                if viewer:
                    for path in ("/api/run", "/api/submit"):
                        status, _, body = request(self.port, "POST", path, {
                            "book": book, "problem": problem, "language": "python",
                            "source": "print(1)", "stdin": ""}, cookie=viewer)
                        self.assertEqual(status, 404, path)
                        self.assertEqual(json.loads(body)["status"], "Problem Not Found")
        self.assertEqual(request(self.port, "GET", "/api/books/practice/")[0], 200)
        self.assertEqual(request(self.port, "GET", "/book/pctbook/")[0], 200)

    def test_private_book_is_visible_only_to_allowed_users(self):
        """私有题库仅对白名单内的用户开放。

        看不到的人在每条路上都得到「没有这东西」：目录、首页、题库页、题面、
        提交记录、运行样例、提交。漏一条就等于公开 —— 所以逐条钉。
        """
        # 私有题在夹具 tests/fixtures/private_book/（CS101_PRIVATE_DIR），线上在 data/private/
        PRIVATE_SOURCE = (ROOT / "tests/fixtures/private_book/tests/private/1000000_made/samplecode.py"
                          ).read_text(encoding="utf-8")
        admin = self._admin_cookie()
        member = self.register_and_login("RainFestival", "Member-pass-123")
        self.assertEqual(request(self.port, "GET", "/book/private/", cookie=member)[0], 200)
        student = self.register_and_login("private_peek", "Peek-pass-123")
        for viewer in (None, student):
            for path in ("/private/1000000/", "/private/1000000/submit/", "/book/private/",
                         "/book/private/status/", "/api/books/private/",
                         "/api/books/private/user/GMyhf/", "/api/books/private/solution/1/"):
                status, _, _ = request(self.port, "GET", path, cookie=viewer)
                self.assertEqual(status, 404, (viewer, path))
            for query in ("/api/catalog", "/api/catalog?summary=1"):
                payload = json.loads(request(self.port, "GET", query, cookie=viewer)[2])
                self.assertNotIn("private", payload["book_meta"], (viewer, query))
                self.assertFalse([p for p in payload["problems"] if p["book"] == "private"],
                                 (viewer, query))
            # 题面全文检索也是一条路：搜私有题题面里的词，看不到的人一条都不能命中
            hits = json.loads(request(self.port, "GET", "/api/search?q=privatefixture", cookie=viewer)[2])
            self.assertFalse([m for m in hits["matches"] if m["book"] == "private"], viewer)
        for path in ("/api/run", "/api/submit"):
            status, _, _ = request(self.port, "POST", path, {
                "book": "private", "problem": "1000000", "language": "python",
                "source": PRIVATE_SOURCE, "stdin": ""}, cookie=student)
            self.assertEqual(status, 404, path)

        # GMyhf 看得到、交得上
        status, _, body = request(self.port, "GET", "/private/1000000/", cookie=admin)
        self.assertEqual(status, 200)
        self.assertIn("夹具私有题：两数之和", body.decode("utf-8"))
        hits = json.loads(request(self.port, "GET", "/api/search?q=privatefixture", cookie=admin)[2])
        self.assertIn(("private", "1000000"), {(m["book"], m["id"]) for m in hits["matches"]})
        status, _, body = request(self.port, "GET", "/api/books/private/", cookie=admin)
        self.assertEqual(status, 200)
        self.assertEqual([p["id"] for p in json.loads(body)["problems"]], ["1000000"])
        full = json.loads(request(self.port, "GET", "/api/catalog", cookie=admin)[2])
        self.assertEqual(full["book_meta"]["private"], {"name": "私有题库", "count": 1})
        self.assertEqual([p["id"] for p in full["problems"] if p["book"] == "private"], ["1000000"])
        # 「收录 N 题」只算公开题：私有题不该让所有人看到的总数变
        anonymous = json.loads(request(self.port, "GET", "/api/catalog")[2])
        def key(item):
            match = re.search(r"(\d+)$", item["id"])
            return int(match.group(1)) if match else (item["book"], item["id"])
        self.assertEqual(len({key(p) for p in anonymous["problems"]}), anonymous["unique_total"])
        self.assertEqual(full["unique_total"], anonymous["unique_total"])
        summary = json.loads(request(self.port, "GET", "/api/catalog?summary=1", cookie=admin)[2])
        self.assertEqual(summary["total"], anonymous["unique_total"])
        status, _, body = request(self.port, "POST", "/api/submit", {
            "book": "private", "problem": "1000000", "language": "python",
            "source": PRIVATE_SOURCE}, cookie=admin)
        self.assertEqual(json.loads(body)["status"], "Accepted", body)

        # GMyhf 交过之后，别人按题库、按用户都翻不到这条记录
        for query in ("/api/submissions?book=private", "/api/submissions?user=GMyhf&limit=500"):
            rows = json.loads(request(self.port, "GET", query, cookie=student)[2])["submissions"]
            self.assertFalse([r for r in rows if r["book"] == "private"], query)
        rows = json.loads(request(self.port, "GET", "/api/submissions?book=private",
                                  cookie=admin)[2])["submissions"]
        self.assertEqual([(r["problem"], r["result"]) for r in rows][:1], [("1000000", "Accepted")])

    def test_codeforces_markdown_import_keeps_standard_and_excluded_sets_separate(self):
        catalog = json.loads((ROOT / "data/openjudge/catalog.json").read_text(encoding="utf-8"))
        entries = {item["id"]: item for item in catalog["problems"]
                   if item.get("source") == "codeforces"}
        # 158 道来自课程题解导入；另 6 道（116A 546A 617A 734A 791A 977A）是 2026-09-13
        # 按「800 分经典入门题」清单补的，走单题流水线，不在导入源里
        # 2254F was added after the original import.
        self.assertEqual(len(entries), 165)
        self.assertTrue({"1A", "2228D", "4A"}.issubset(entries))
        self.assertFalse({"2095A", "2214A"} & set(entries))
        self.assertEqual(entries["4A"]["test_count"], 21)
        self.assertTrue((ROOT / "data/openjudge/pages/codeforces__1A.html").is_file())
        report = (ROOT / "docs/codeforces-import.md").read_text(encoding="utf-8")
        self.assertIn("| 2095A |", report)
        self.assertIn("| 2214J |", report)

        status, _, body = request(self.port, "GET", "/codeforces/1A/")
        self.assertEqual(status, 200)
        self.assertIn("Theatre Square", body.decode("utf-8", errors="replace"))

    def test_codeforces_pages_carry_the_official_statement(self):
        """每页都是抓回来的原题题面，而不是题解摘录。

        旧页面把课程 Markdown 原样塞进 <pre>：正文停在第一个代码围栏（"Examples
        input"），`**Input**`/`*n*` 全裸着，样例和官方限制根本没上页。这条守的是
        那次回归不会再来：结构、限制、样例三样都要对得上抓回来的题面。
        """
        cache = ROOT / "data/openjudge/statements"
        catalog = json.loads((ROOT / "data/openjudge/catalog.json").read_text(encoding="utf-8"))
        entries = [item for item in catalog["problems"] if item.get("source") == "codeforces"]
        self.assertEqual({item["id"] for item in entries},
                         {path.stem for path in cache.glob("*.json")})

        for item in entries:
            problem_id = item["id"]
            statement = json.loads((cache / f"{problem_id}.json").read_text(encoding="utf-8"))
            page = (ROOT / f"data/openjudge/pages/codeforces__{problem_id}.html").read_text(encoding="utf-8")
            self.assertIn(f'<a href="{statement["source_url"]}"', page, problem_id)
            self.assertIn("<dt>Time limit</dt>", page, problem_id)
            self.assertIn("<dt>Memory limit</dt>", page, problem_id)
            self.assertIn("<dt>Description</dt>", page, problem_id)
            self.assertIn("<dt>样例输入</dt>", page, problem_id)
            prose = re.sub(r"<pre>.*?</pre>", "", page[page.index('class="problem-content"'):], flags=re.S)
            self.assertNotIn("$", prose, problem_id)
            self.assertIsNone(re.search(r"\\[A-Za-z]+", prose), problem_id)
            self.assertNotIn("题解摘要", page, problem_id)

    def test_codeforces_pages_hand_every_official_sample_to_the_runner(self):
        """页面上的样例要能被 `sample_io()` 原样切回来，多组样例也一样。"""
        sys.path.insert(0, str(ROOT))
        try:
            import server
        finally:
            sys.path.pop(0)
        handler = server.Handler.__new__(server.Handler)
        cache = ROOT / "data/openjudge/statements"
        for path in sorted(cache.glob("*.json")):
            statement = json.loads(path.read_text(encoding="utf-8"))
            page = ROOT / f"data/openjudge/pages/codeforces__{path.stem}.html"
            cases = handler.sample_io(page)["cases"]
            self.assertEqual([{"input": case["input"], "output": case["output"]} for case in cases],
                             [{"input": sample["input"].strip("\n"), "output": sample["output"].strip("\n")}
                              for sample in statement["samples"]], path.stem)

    def test_practice_31202_splits_delimited_samples(self):
        sys.path.insert(0, str(ROOT))
        try:
            import server
        finally:
            sys.path.pop(0)
        handler = server.Handler.__new__(server.Handler)
        cases = handler.sample_io(ROOT / "data/openjudge/pages/practice__31202.html")["cases"]
        self.assertEqual(cases, [
            {"input": "5\n4 8 2 6 2\n4 5 4 1 3", "output": "7"},
            {"input": "4\n1 3 2 4\n1 3 2 4", "output": "0"},
        ])

    def test_practice_31201_embedded_sample_is_available(self):
        sys.path.insert(0, str(ROOT))
        try:
            import server
        finally:
            sys.path.pop(0)
        handler = server.Handler.__new__(server.Handler)
        cases = handler.sample_io(ROOT / "data/openjudge/pages/practice__31201.html")["cases"]
        self.assertEqual(cases, [{"input": "100 500", "output": "153 370 371 407"}])

    def test_practice_31183_inline_gzip_samples_are_available(self):
        """31183 的题面压在内联脚本里，<dd><pre> 只有零宽空格；不能把 "\\u200b" 当样例下发。"""
        sys.path.insert(0, str(ROOT))
        try:
            import server
        finally:
            sys.path.pop(0)
        handler = server.Handler.__new__(server.Handler)
        sample = handler.sample_io(ROOT / "data/openjudge/pages/practice__31183.html")
        self.assertEqual(len(sample["cases"]), 9)
        self.assertEqual(sample["cases"][0], {"input": "1\nOpenJudge  is fun!", "output": "OpenJudge  is fun!"})
        self.assertEqual(sample["cases"][-1], {"input": "6\n10\n-3\n8\nEND", "output": "15"})
        self.assertEqual(sample["input"], sample["cases"][0]["input"])

    def test_nested_statement_keeps_input_output_and_samples(self):
        """描述里还套着一层 `<dl>` 的题，提交页也要给出输入、输出和样例。

        非贪婪的 `.*?</dl>` 停在内层，30887 等 13 题的提交页曾只剩描述。
        """
        sys.path.insert(0, str(ROOT))
        try:
            import server
        finally:
            sys.path.pop(0)
        wrap = '<dl class="problem-content">%s</dl><div class="problem-statistics"><dl><dt>通过率</dt></dl></div>'
        inner = '<dt>描述</dt><dd><dl class="problem-content"><dd>a</dd></dl></dd><dt>输入</dt><dd>b</dd>'
        self.assertEqual(server.problem_content(wrap % inner), inner)
        self.assertEqual(server.problem_content(wrap % "<dt>描述</dt><dd>a</dd>"), "<dt>描述</dt><dd>a</dd>")
        self.assertIsNone(server.problem_content("<p>没有题面</p>"))
        self.assertIsNone(server.problem_content('<dl class="problem-content"><dt>描述</dt><dd>没有闭合</dd>'))
        handler = server.Handler.__new__(server.Handler)
        # 全库都查：镜像页里有「输入」「输出」「样例」的，提交页一段都不能少。
        for page in sorted((ROOT / "data/openjudge/pages").glob("*__*.html")):
            book, problem = page.stem.split("__", 1)
            text = handler.local_page(page)
            content = handler.problem_parts(page, book, problem)[2]
            for heading in ("输入", "输出", "样例输入", "样例输出"):
                with self.subTest(page=page.stem, heading=heading):
                    self.assertEqual(f"<dt>{heading}</dt>" in content, f"<dt>{heading}</dt>" in text)
            self.assertNotIn("problem-statistics", content, page.stem)
        content = handler.problem_parts(ROOT / "data/openjudge/pages/practice__30887.html", "practice", "30887")[2]
        self.assertIn("ai <= 10^9", content)

    def test_codeforces_generated_data_has_twenty_one_distinct_cases(self):
        catalog = json.loads((ROOT / "data/openjudge/catalog.json").read_text(encoding="utf-8"))
        entries = [item for item in catalog["problems"] if item.get("source") == "codeforces"]
        sampled = [item for item in entries if item.get("data_status") == "sample_tests"]
        self.assertLess(len(sampled), 113)
        self.assertTrue(all((ROOT / "data/openjudge" / case["input"]).is_file()
                            and (ROOT / "data/openjudge" / case["output"]).is_file()
                            for item in sampled for case in item["test_cases"]))
        # 2026-09-17 判题器支持交互题后，原先 interactive_requires_judge 的 5 道已接回（interactor.py）
        self.assertEqual({item["id"] for item in entries
                         if item.get("data_status") == "interactive_requires_judge"}, set())
        self.assertEqual({item["id"] for item in entries if item.get("interactor")},
                         {"2109C1", "2109C2", "2109C3", "2173E", "2209C"})

        generated = [item for item in entries if item.get("data_status") == "generated_tests"]
        self.assertEqual(len(generated), 112)
        self.assertTrue({"1A", "25A", "50A", "58A", "69A", "71A", "96A", "112A", "118A",
                         "122A", "131A", "151A", "158A", "160A", "230A"}.issubset(
                             {item["id"] for item in generated}))
        self.assertTrue({"34B", "339B", "427A", "455A", "460A", "466A", "579A", "580A"}.issubset(
                             {item["id"] for item in generated}))
        self.assertTrue({"615A", "705A", "706B", "723A"}.issubset(
                             {item["id"] for item in generated}))
        self.assertTrue({"200B", "474A", "545D"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"1154A", "1221A", "1327A", "1328A", "1335A", "1352C"}.issubset(
                             {item["id"] for item in generated}))
        self.assertTrue({"158B", "189A", "368B", "431C", "433B", "466C"}.issubset(
                             {item["id"] for item in generated}))
        self.assertTrue({"230B", "474D", "489B", "1364A", "1398C", "1520D"}.issubset(
                             {item["id"] for item in generated}))
        self.assertTrue({"1195C", "1829E", "1850H", "1881C"}.issubset(
                             {item["id"] for item in generated}))
        self.assertTrue({"1425A", "1526C1", "1879B"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"1B", "460B", "580C", "893C"}.issubset(
                             {item["id"] for item in generated}))
        self.assertTrue({"1443C", "2033D"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"508A", "1163B2", "1427B", "2075C", "2132B"}.issubset(
                             {item["id"] for item in generated}))
        self.assertTrue({"986B", "1000B", "2196B"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"1875D", "1985H1", "2193D"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"803A", "2184F"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"20B", "492B"}.issubset({item["id"] for item in generated}))
        self.assertEqual({"20B", "200B", "492B"},
                         {item["id"] for item in generated
                          if item.get("comparison") == "float_tokens"})
        self.assertTrue({"2131C", "2193E", "2209E"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"2200G"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"313B", "1749C"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"363B"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"550C"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"584A"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"1352A"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"1366D"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"20C"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"1729C"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"1833B"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"1843D"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"2171D"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"2171E"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"1868A"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"2196A"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"2218A"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"2218B"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"2218E"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"2218C"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"2218D"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"2227A"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"2227C"}.issubset({item["id"] for item in generated}))
        self.assertTrue({"2218F"}.issubset({item["id"] for item in generated}))
        self.assertTrue(all(item["test_count"] == (22 if item["id"] in {"230B", "189A"} else 21)
                            for item in generated))
        self.assertTrue(all(len({(ROOT / "data/openjudge" / case["input"]).read_bytes()
                                 for case in item["test_cases"]}) == item["test_count"] for item in generated))
        rebuilt = [item for item in entries if item.get("data_status") == "rebuilt_tests"]
        self.assertEqual({item["id"] for item in rebuilt},
                         {"270A", "456A", "698A", "903C", "1374B", "1374C", "1475A", "1742A", "1764C", "1829D", "1883D", "1970E1", "2140B", "2208C", "2227B",
                          "116A", "545C", "546A", "617A", "734A", "791A", "977A", "2254F",
                          *REBUILT_2026_09_17_CODEFORCES, *SPECIAL_JUDGE_CODEFORCES})
        self.assertTrue(all(item["test_count"] == {"545C": 41, "2201G": 2, "2254F": 40}.get(item["id"], 21)
                            for item in rebuilt))
        for problem_id, field in SPECIAL_JUDGE_CODEFORCES.items():
            item = next(row for row in rebuilt if row["id"] == problem_id)
            self.assertEqual(item[field], f"tests/codeforces/{problem_id}_made/{field}.py")
        self.assertEqual(sum(item["test_count"] for item in entries if item["id"] != "4A"),
                         sum(item["test_count"] for item in sampled)
                         + sum(item["test_count"] for item in generated)
                         + sum(item["test_count"] for item in rebuilt))

        accepted = judge("codeforces", "1A", "python", """n, m, a = map(int, input().split())
print((n + a - 1) // a * ((m + a - 1) // a))
""")
        self.assertEqual((accepted["status"], accepted["cases"]), ("Accepted", 21), accepted)
        mutant = judge("codeforces", "1A", "python", """n, m, a = map(int, input().split())
print(n // a * (m // a))
""")
        self.assertEqual(mutant["status"], "Wrong Answer", mutant)

    def test_codeforces_short_problems_rebuilt_to_21_cases_anchor_every_official_sample(self):
        """原先 0 组（样例不足 20 组 / 缺样例 / 撤下待返工）的 17 道，补到 21 组。

        钉住：catalog 引用 21 组 `_made` 数据；页面上**每一组**官方样例都原样出现在数据里、
        第 0 组就是样例 1；常量程序挂。986D 另钉旧参考解的错：样例 `36` 旧解输出 6，正确是 10。
        """
        import server
        handler = server.Handler.__new__(server.Handler)
        catalog = json.loads((ROOT / "data/openjudge/catalog.json").read_text(encoding="utf-8"))
        entries = {item["id"]: item for item in catalog["problems"] if item.get("source") == "codeforces"}
        for problem_id in REBUILT_2026_09_17_CODEFORCES:
            item = entries[problem_id]
            self.assertEqual((item["data_status"], item["test_count"]), ("rebuilt_tests", 21), problem_id)
            data = ROOT / f"data/openjudge/tests/codeforces/{problem_id}_made/data"
            pairs = [((data / f"{i}.in").read_text(encoding="utf-8").split(),
                      (data / f"{i}.out").read_text(encoding="utf-8").split()) for i in range(21)]
            samples = handler.sample_io(ROOT / f"data/openjudge/pages/codeforces__{problem_id}.html")["cases"]
            self.assertTrue(samples, problem_id)
            self.assertEqual(pairs[0], (samples[0]["input"].split(), samples[0]["output"].split()), problem_id)
            for sample in samples:
                self.assertIn((sample["input"].split(), sample["output"].split()), pairs, problem_id)
            self.assertEqual("Wrong Answer", judge("codeforces", problem_id, "python", "print(0)\n")["status"])
        self.assertEqual((data.parent.parent / "986D_made/data/0.in").read_text(encoding="utf-8").split(), ["36"])
        self.assertEqual((data.parent.parent / "986D_made/data/0.out").read_text(encoding="utf-8").split(), ["10"])

    def test_codeforces_427a_generated_outputs_match_police_simulation(self):
        """427A 的每组答案必须与逐事件模拟一致，防止答案文件单独漂移。"""
        data = ROOT / "data/openjudge/tests/codeforces/427A_made/data"
        for index in range(21):
            values = list(map(int, (data / f"{index}.in").read_text(encoding="utf-8").split()))
            count, events = values[0], values[1:]
            self.assertEqual(len(events), count, index)
            officers = missing = 0
            for event in events:
                if event < 0:
                    if officers:
                        officers -= 1
                    else:
                        missing += 1
                else:
                    officers += event
            expected = (data / f"{index}.out").read_text(encoding="utf-8").split()
            self.assertEqual(expected, [str(missing)], index)

    def test_codeforces_rebuilt_problems_discriminate(self):
        """698A / 1374C 走单题流水线重建后必须真判得动。

        这两题此前是中央批量生成器造坏的：698A 的期望答案先是全 0、修补后又变成
        恒等于 n；1374C 漏写题面要求的 n 行、答案还是正确值的两倍。所以这里钉的不是
        「有 21 组数据」，而是**参考解过、那两种坏口径挂**。见 collab/HANDOFF.md 的 T-038。
        """
        for problem_id in ("698A", "903C", "1374C", "2140B"):
            reference = (ROOT / f"data/openjudge/tests/codeforces/{problem_id}_made"
                              / "samplecode.py").read_text(encoding="utf-8")
            verdict = judge("codeforces", problem_id, "python", reference)
            self.assertEqual((verdict["status"], verdict["cases"]), ("Accepted", 21), verdict)

        # 698A：旧生成器的「永远 0」与修补后的「永远 n」都要挂
        for source in ("import sys\nsys.stdin.read()\nprint(0)\n",
                       "import sys\nprint(int(sys.stdin.read().split()[0]))\n"):
            self.assertEqual("Wrong Answer", judge("codeforces", "698A", "python", source)["status"])

        # 1374C：答案翻倍的写法要挂；不读 n 的写法（旧数据的格式）也要挂
        doubled = """import sys
data = sys.stdin.read().split()
count, cursor, answers = int(data[0]), 1, []
for _ in range(count):
    text = data[cursor + 1]
    cursor += 2
    opened = removed = 0
    for char in text:
        if char == "(": opened += 1
        elif opened: opened -= 1
        else: removed += 1
    answers.append(str(removed + opened))
print("\\n".join(answers))
"""
        self.assertEqual("Wrong Answer", judge("codeforces", "1374C", "python", doubled)["status"])
        without_n = """import sys
data = sys.stdin.read().split()
answers = []
for text in data[1:int(data[0]) + 1]:
    balance = moves = 0
    for char in text:
        balance += 1 if char == "(" else -1
        if balance < 0:
            moves += 1
            balance = 0
    answers.append(str(moves))
print("\\n".join(answers))
"""
        self.assertEqual("Wrong Answer", judge("codeforces", "1374C", "python", without_n)["status"])

        self.assertEqual("Wrong Answer", judge("codeforces", "903C", "python", "print(1)\n")["status"])
        # 2140B now contains multi-test input. A solver that only produces a
        # witness for the first x must fail instead of silently passing t=1.
        self.assertEqual("Wrong Answer", judge("codeforces", "2140B", "python", "print(1)\n")["status"])

    def test_codeforces_800_basics_are_mirrored_and_discriminate(self):
        """按「800 分经典入门题」清单补的 6 道：题面在、数据是单题流水线造的、并且真判得动。

        钉的不是「有 21 组」，而是每题最常见的错法会挂（见各题 producecase.py 的 SHAPES）。
        数据由参考实现生成，所以另有一份算法不同的 oracle 在交接时逐组对过（T-043）。
        """
        basics = ("116A", "546A", "617A", "734A", "791A", "977A")
        catalog = json.loads((ROOT / "data/openjudge/catalog.json").read_text(encoding="utf-8"))
        rows = {item["id"]: item for item in catalog["problems"] if item.get("book") == "codeforces"}
        for problem_id in basics:
            self.assertEqual((rows[problem_id]["data_status"], rows[problem_id]["test_count"]),
                             ("rebuilt_tests", 21), problem_id)
            statement = json.loads((ROOT / f"data/openjudge/statements/{problem_id}.json").read_text(encoding="utf-8"))
            made = ROOT / f"data/openjudge/tests/codeforces/{problem_id}_made"
            # 第 0 组就是官方第一个样例，逐字
            self.assertEqual((made / "data/0.in").read_text(encoding="utf-8"), statement["samples"][0]["input"])
            self.assertEqual((made / "data/0.out").read_text(encoding="utf-8").strip(),
                             statement["samples"][0]["output"].strip())
            reference = (made / "samplecode.py").read_text(encoding="utf-8")
            verdict = judge("codeforces", problem_id, "python", reference)
            self.assertEqual((verdict["status"], verdict["cases"]), ("Accepted", 21), (problem_id, verdict))
        status, _, body = request(self.port, "GET", "/codeforces/116A/")
        self.assertEqual(status, 200)
        self.assertIn("Tram", body.decode("utf-8", errors="replace"))

        wrong = {
            # 先上后下：把容量算大
            "116A": "import sys\nv=list(map(int,sys.stdin.read().split()))\nc=m=0\n"
                    "for i in range(v[0]):\n    c+=v[2+2*i];m=max(m,c);c-=v[1+2*i]\nprint(m)\n",
            "617A": "print(int(input())//5)\n",                                   # 向下取整
            "791A": "a,b=map(int,input().split())\ny=0\nwhile a<b:\n    a*=3;b*=2;y+=1\nprint(y)\n",  # 非严格
            "977A": "n,k=map(int,input().split())\nprint(n-k)\n",
            "546A": "k,n,w=map(int,input().split())\nprint(k*w*(w+1)//2-n)\n",   # 忘了和 0 取 max
            "734A": "input();s=input()\nprint('Anton' if s.count('A')>s.count('D') else 'Danik')\n",  # 没有平局
        }
        for problem_id, source in wrong.items():
            self.assertEqual("Wrong Answer", judge("codeforces", problem_id, "python", source)["status"], problem_id)
        # 另一侧的取整错法也要挂：x // 5 + 1 在 5 的倍数上多算一步
        self.assertEqual("Wrong Answer",
                         judge("codeforces", "617A", "python", "print(int(input())//5+1)\n")["status"])

        # 数据形状：791A 的 4 个「某年恰好一样重」输入一个不漏；734A 三种结局各不少于 4 组
        inputs = {path.read_text(encoding="utf-8")
                  for path in (ROOT / "data/openjudge/tests/codeforces/791A_made/data").glob("*.in")}
        self.assertTrue({"2 3\n", "4 6\n", "4 9\n", "6 9\n"} <= inputs)
        answers = [path.read_text(encoding="utf-8").strip()
                   for path in (ROOT / "data/openjudge/tests/codeforces/734A_made/data").glob("*.out")]
        self.assertTrue(all(answers.count(name) >= 4 for name in ("Anton", "Danik", "Friendship")), answers)

    def test_codeforces_withheld_problems_stay_out_of_the_judge(self):
        catalog = json.loads((ROOT / "data/openjudge/catalog.json").read_text(encoding="utf-8"))
        entries = {item["id"]: item for item in catalog["problems"]
                   if item.get("source") == "codeforces"}
        self.assertEqual({item["id"] for item in catalog["problems"]
                          if item.get("data_status") == "withheld_pending_rework"},
                         WITHHELD_CODEFORCES)
        for problem_id in sorted(WITHHELD_CODEFORCES):
            item = entries[problem_id]
            self.assertFalse(item["tests"])
            self.assertEqual(0, item["test_count"])
            self.assertEqual([], item["test_cases"])
            self.assertEqual("withheld_pending_rework", item["data_status"])
            self.assertEqual("No Test Data",
                             judge("codeforces", problem_id, "python", "print(0)\n")["status"])

    def test_practice_02977_is_mirrored_by_global_number(self):
        status, _, body = request(self.port, "GET", "/practice/02977/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8", errors="replace")
        self.assertIn("02977:生理周期", text)
        mirrored = (ROOT / "data/openjudge/pages/practice__02977.html").read_text(encoding="utf-8")
        self.assertRegex(mirrored, r"全局题号\s*</dt>\s*<dd>\s*1978")

        status, _, body = request(self.port, "GET", "/api/catalog")
        entries = [item for item in json.loads(body)["problems"]
                   if item.get("global_number") == 1978]
        self.assertEqual({(item["book"], item["id"]) for item in entries},
                         {("practice", "02977"), ("pctbook", "M02977")})
        self.assertEqual({item["test_count"] for item in entries}, {40})
        # 「同一全局题号的两个别名指向同一份数据」这条性质在 catalog.json 上，
        # 不在接口上 —— 接口刻意不再透出 `test_cases`（见下面那条用例）。
        catalog = json.loads((ROOT / "data/openjudge/catalog.json").read_text(encoding="utf-8"))
        disk = [item for item in catalog["problems"] if item.get("global_number") == 1978]
        self.assertEqual(len(disk), 2)
        case_sets = {tuple((case["input"], case["output"]) for case in item["test_cases"])
                     for item in disk}
        self.assertEqual(len(case_sets), 1)

    def test_practice_02934_is_mirrored_and_its_data_pins_the_tie_rule(self):
        status, _, body = request(self.port, "GET", "/practice/02934/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8", errors="replace")
        self.assertIn("02934:字符串插入", text)
        mirrored = (ROOT / "data/openjudge/pages/practice__02934.html").read_text(encoding="utf-8")
        self.assertRegex(mirrored, r"全局题号\s*</dt>\s*<dd>\s*1936")

        catalog = json.loads((ROOT / "data/openjudge/catalog.json").read_text(encoding="utf-8"))
        disk = [item for item in catalog["problems"] if item.get("global_number") == 1936]
        self.assertEqual([(item["book"], item["id"], item["test_count"]) for item in disk],
                         [("practice", "02934", 40)])

        # 数据存在 ≠ 数据判得动。题面写「若有多个最大则只考虑第一个」，
        # 而「插在最后一个最大字符后面」是这题最常见的错法 —— 生成数据里必须真有
        # 最大字符重复出现的行，否则那种写法能拿满分，这份数据等于没测这条规则。
        made = ROOT / "data/openjudge/tests/2000-2999/02934_made/data"
        tied = 0
        for path in sorted(made.glob("*.in")):
            for line in path.read_text(encoding="utf-8").splitlines():
                head = line.split()[0]
                tied += head.count(max(head)) > 1
        self.assertGreater(tied, 0)

    def test_practice_01830_data_pins_the_self_toggle_diagonal(self):
        status, _, body = request(self.port, "GET", "/practice/01830/")
        self.assertEqual(status, 200)
        self.assertIn("01830:开关问题", body.decode("utf-8", errors="replace"))
        mirrored = (ROOT / "data/openjudge/pages/practice__01830.html").read_text(encoding="utf-8")
        self.assertRegex(mirrored, r"全局题号\s*</dt>\s*<dd>\s*832")

        catalog = json.loads((ROOT / "data/openjudge/catalog.json").read_text(encoding="utf-8"))
        disk = [item for item in catalog["problems"] if item.get("global_number") == 832]
        self.assertEqual([(item["book"], item["id"], item["test_count"]) for item in disk],
                         [("practice", "01830", 40)])

        # 第 0 组是**唯一一组有外部答案**的数据。2026-09-11 那版正是漏了跟题面对照这一步：
        # 参考实现没把「操作一个开关会翻转它自己」那条对角线放进方程，样例第一组从 4
        # 变成 impossible，21 组数据自洽地全错。这条断言把题面样例的答案钉死在数据里。
        made = ROOT / "data/openjudge/tests/1000-1999/01830_made/data"
        self.assertEqual((made / "0.out").read_text(encoding="utf-8"),
                         "4\nOh,it's impossible~!!\n")

        # 数据存在 ≠ 判得动。这题的错法都落在三类组上：没有「多解」组，「解数恒为 1」
        # 能满分；没有「无解」组，省掉相容性检查也能满分；N 不取到题面上界 28，规模那端
        # 根本没被走过。
        def group_sizes(text):
            tokens = iter(text.split())
            sizes = []
            for _ in range(int(next(tokens))):
                size = int(next(tokens))
                sizes.append(size)
                for _ in range(2 * size):
                    next(tokens)
                while True:
                    first, second = int(next(tokens)), int(next(tokens))
                    if first == 0 and second == 0:
                        break
            return sizes

        multi = impossible = 0
        sizes = []
        for path in sorted(made.glob("*.in")):
            sizes += group_sizes(path.read_text(encoding="utf-8"))
            answers = path.with_suffix(".out").read_text(encoding="utf-8").split()
            multi += sum(1 for answer in answers if answer.isdigit() and int(answer) > 1)
            impossible += sum(1 for answer in answers if answer.startswith("Oh,"))
        self.assertGreaterEqual(multi, 10)
        self.assertGreaterEqual(impossible, 3)
        self.assertIn(28, sizes)

    def test_practice_01610_data_obeys_the_stated_input_separator(self):
        status, _, body = request(self.port, "GET", "/practice/01610/")
        self.assertEqual(status, 200)
        self.assertIn("01610:四分树", body.decode("utf-8", errors="replace"))
        mirrored = (ROOT / "data/openjudge/pages/practice__01610.html").read_text(encoding="utf-8")
        self.assertRegex(mirrored, r"全局题号\s*</dt>\s*<dd>\s*612")

        catalog = json.loads((ROOT / "data/openjudge/catalog.json").read_text(encoding="utf-8"))
        disk = [item for item in catalog["problems"] if item.get("global_number") == 612]
        self.assertEqual([(item["book"], item["id"], item["test_count"]) for item in disk],
                         [("practice", "01610", 21)])

        made = ROOT / "data/openjudge/tests/1000-1999/01610_made/data"
        self.assertEqual((made / "0.out").read_text(encoding="utf-8"), "0\n114\n258C0511\n")

        # **这条是这道题的要害。** 题面写的是「每两个 0 和 1 之间至少有一个空格」，而
        # 2026-09-12 之前生成器把整行写成无分隔的 `10010111`，参考实现按 `input().split()`
        # 读就把一行读成单个整数 10010111 —— 21 组 `.out` 全是乱码，任何按题面写的正解
        # 反而全挂。数据自洽（重跑逐字节不变、参考解 21/21 AC），所以闸门一个都没红。
        # 这里把「每行恰好 N 个空格分隔的 0/1」逐组钉死，顺带钉住题面两端 N=512 与 k=100。
        sizes, counts = [], []
        for path in sorted(made.glob("*.in")):
            lines = path.read_text(encoding="utf-8").rstrip("\n").split("\n")
            position = 0
            pictures = int(lines[position]); position += 1
            counts.append(pictures)
            for _ in range(pictures):
                size = int(lines[position]); position += 1
                sizes.append(size)
                self.assertEqual(size & (size - 1), 0, f"{path.name}: N={size} 不是 2 的幂")
                for _row in range(size):
                    cells = lines[position].split(" ")
                    position += 1
                    self.assertEqual(len(cells), size,
                                     f"{path.name}: 矩阵行 {lines[position - 1]!r} 不是 {size} 个空格分隔的格子")
                    self.assertTrue(set(cells) <= {"0", "1"}, path.name)
            self.assertEqual(position, len(lines), f"{path.name}: 有没被契约消费掉的行")
        self.assertIn(512, sizes)
        self.assertIn(2, sizes)
        self.assertIn(100, counts)

    def test_practice_01002_data_exercises_no_duplicates(self):
        # 题面：没有重复号码时输出一行「No duplicates.」。2026-09-17 之前 21 组期望输出里
        # 一次都没出现这一行，漏写这个分支的解法照样 21/21。
        made = ROOT / "data/openjudge/tests/1000-1999/01002_made/data"
        outputs = {int(p.stem): p.read_text(encoding="utf-8") for p in made.glob("*.out")}
        self.assertEqual(len(outputs), 45)
        none = sorted(i for i, text in outputs.items() if text == "No duplicates.\n")
        self.assertTrue({5, 10, 15, 20}.issubset(none))
        self.assertEqual((made / "5.in").read_text(encoding="utf-8").split("\n")[0], "1")

        # 第 20 组：没跳过 Q 的 (ord-65)//3+2 映射把 S/V/Y 算成 8/9/10，会凭空造出重复。
        keypad = {c: str(2 + i // 3) for i, c in enumerate("ABCDEFGHIJKLMNOPRSTUVWXY")}
        for mapping, expect_duplicates in ((keypad, False),
                                           ({c: str((ord(c) - 65) // 3 + 2) for c in keypad}, True)):
            lines = (made / "20.in").read_text(encoding="utf-8").split()[1:]
            numbers = ["".join(mapping.get(c, c) for c in line if c != "-") for line in lines]
            self.assertEqual(len(set(numbers)) < len(numbers), expect_duplicates)

    def test_practice_01922_data_has_the_several_test_cases_the_statement_promises(self):
        status, _, body = request(self.port, "GET", "/practice/01922/")
        self.assertEqual(status, 200)
        self.assertIn("01922:Ride to School", body.decode("utf-8", errors="replace"))
        mirrored = (ROOT / "data/openjudge/pages/practice__01922.html").read_text(encoding="utf-8")
        self.assertRegex(mirrored, r"全局题号\s*</dt>\s*<dd>\s*924")

        catalog = json.loads((ROOT / "data/openjudge/catalog.json").read_text(encoding="utf-8"))
        disk = [item for item in catalog["problems"] if item.get("global_number") == 924]
        self.assertEqual(sorted((item["book"], item["id"], item["test_count"]) for item in disk),
                         [("pctbook", "M01922", 40), ("practice", "01922", 40)])

        made = ROOT / "data/openjudge/tests/1000-1999/01922_made/data"
        self.assertEqual((made / "0.out").read_text(encoding="utf-8"), "780\n771\n")

        # **这条是这道题的要害。** 题面第一句就是「There are several test cases」，N=0 才结束输入，
        # 而 2026-09-16 之前每份 `.in` 里只有**一组**数据（题面样例那份除外）—— 21 组里有 20 组
        # 对「要读到 0 为止」零判别力，一个读完一组就 break 的程序能拿 20/21。
        # 归档真数据 `tests/1000-1999/1922/ride.in` 一份里就有 10 组，形状照它重建。
        # 这里把「多组」「`Vi [TAB] Ti` 是制表符」「每组至少一个非负 Ti」逐组钉死，
        # 顺带钉住题面两端 N=1 与 N=10000。
        sizes, per_file = [], []
        for path in sorted(made.glob("*.in")):
            lines = path.read_text(encoding="utf-8").rstrip("\n").split("\n")
            position, groups = 0, 0
            while True:
                riders = int(lines[position])
                position += 1
                if riders == 0:
                    break
                self.assertLessEqual(riders, 10000, f"{path.name}: N={riders} 超过题面上界")
                sizes.append(riders)
                starts = []
                for _rider in range(riders):
                    row = lines[position]
                    position += 1
                    self.assertRegex(row, r"^\d+\t-?\d+$",
                                     f"{path.name}: {row!r} 不是 `Vi [TAB] Ti`")
                    speed, start = (int(x) for x in row.split("\t"))
                    self.assertTrue(1 <= speed <= 40, f"{path.name}: Vi={speed} 越出题面的 1..40")
                    starts.append(start)
                self.assertTrue(any(start >= 0 for start in starts),
                                f"{path.name}: 有一组全是负的 Ti，题面保证每组至少一个非负")
                groups += 1
            self.assertEqual(position, len(lines), f"{path.name}: 有没被契约消费掉的行")
            answers = path.with_suffix(".out").read_text(encoding="utf-8").split()
            self.assertEqual(len(answers), groups,
                             f"{path.name}: {groups} 组输入却有 {len(answers)} 行答案")
            per_file.append(groups)
        self.assertGreaterEqual(sum(1 for groups in per_file if groups > 1), 15,
                                f"多组的文件太少，抓不住「只读一组」的写法：{per_file}")
        self.assertGreaterEqual(sum(per_file), 70)
        self.assertIn(1, sizes)
        self.assertIn(10000, sizes)

    def test_practice_04093_data_obeys_the_guarantees_the_statement_makes(self):
        catalog = json.loads((ROOT / "data/openjudge/catalog.json").read_text(encoding="utf-8"))
        rows = [item for item in catalog["problems"] if item["id"] == "04093"]
        self.assertEqual(sorted((item["book"], item["test_count"]) for item in rows),
                         [("2024sp_routine", 21), ("practice", 21)])

        made = ROOT / "data/openjudge/tests/4000-8210/04093_made/data"
        self.assertEqual((made / "0.out").read_text(encoding="utf-8"), "NOT FOUND\n1 3\n1\n")

        # **题面明写两条保证**（镜像页里这两处的裸 `<` 被原站当标签吃掉了，要看 HTML 源码）：
        # `1 <= c_i <= 1000`，以及「数据保证每行至少出现一个1」。2026-09-12 之前生成器
        # 没有 `valid()`，21 组里有 13 处 `c_i = 0`、22 条查询行一个 1 都没有 —— 后者让
        # 「没有 1 就按全集减排除项」这种**同样正确**的写法挂了第 2 组。这里把两条保证
        # 逐组钉死，再钉住题面的三个上界和「编号不一定有序」那条判别力。
        shuffled = hits = misses = 0
        sizes, counts, lists, ids = [], [], [], []
        for path in sorted(made.glob("*.in")):
            tokens = iter(path.read_text(encoding="utf-8").split())
            words = int(next(tokens))
            self.assertTrue(1 <= words <= 100, f"{path.name}: N={words}")
            sizes.append(words)
            for _ in range(words):
                size = int(next(tokens))
                self.assertTrue(1 <= size <= 1000, f"{path.name}: c_i={size} 越过题面的 1..1000")
                lists.append(size)
                docs = [int(next(tokens)) for _ in range(size)]
                self.assertTrue(all(0 <= doc <= 2 ** 31 - 1 for doc in docs), path.name)
                ids += docs
                shuffled += docs != sorted(docs)
            queries = int(next(tokens))
            self.assertTrue(1 <= queries <= 100, f"{path.name}: M={queries}")
            counts.append(queries)
            for _ in range(queries):
                row = [int(next(tokens)) for _ in range(words)]
                self.assertTrue(set(row) <= {1, -1, 0}, path.name)
                self.assertIn(1, row, f"{path.name}: 查询行 {row} 一个 1 都没有")
            self.assertRaises(StopIteration, lambda: next(tokens))
            answers = path.with_suffix(".out").read_text(encoding="utf-8").rstrip("\n").split("\n")
            hits += sum(1 for answer in answers if answer != "NOT FOUND")
            misses += sum(1 for answer in answers if answer == "NOT FOUND")

        self.assertIn(100, sizes)                     # 题面上界 N = 100
        self.assertIn(100, counts)                    # 题面上界 M = 100
        self.assertIn(1000, lists)                    # 题面上界 c_i = 1000
        self.assertGreater(max(ids), 2 ** 31 - 6000)  # 文档编号是 32 位整数
        # 题面明写「编号不一定有序」：没有乱序的组，「完全不排序」的写法照样满分。
        self.assertGreater(shuffled, 0)
        self.assertGreater(hits, 0)
        self.assertGreater(misses, 0)

    def test_practice_02679_data_stays_inside_the_stated_range_for_k(self):
        catalog = json.loads((ROOT / "data/openjudge/catalog.json").read_text(encoding="utf-8"))
        rows = [item for item in catalog["problems"] if item["id"] == "02679"]
        self.assertEqual([(item["book"], item["test_count"]) for item in rows],
                         [("practice", 8)])

        # 题面（描述）明写 **1 < k < 10**，合法输入域就是 k = 2..9 这 8 个值 ——
        # 所以这题**凑不出 21 组互异数据**，凑出来的必然越界，2026-09-12 之前就是这样：
        # 生成器写 `r.randint(1, 10000)`，21 组里 20 组越界（最大 9982）。后果实测过：
        # 一份用 `int` 的 C++ 解（k<=9 时立方和最大 2025，完全正确）溢出挂第 2 组，
        # 一份 k=2..9 的查表解直接 Runtime Error。现在数据是**穷举整个合法域**，
        # 这两条断言把「不越界」和「不漏」同时钉住 —— 少一条都会让旧那种数据溜回来。
        made = ROOT / "data/openjudge/tests/2000-2999/02679_made/data"
        values = []
        for path in sorted(made.glob("*.in")):
            token = path.read_text(encoding="utf-8").strip()
            self.assertRegex(token, r"^\d+$", path.name)
            value = int(token)
            self.assertTrue(1 < value < 10, f"{path.name}: k={value} 越过题面的 1 < k < 10")
            values.append(value)
            expected = (value * (value + 1) // 2) ** 2          # 立方和的闭式
            self.assertEqual(path.with_suffix(".out").read_text(encoding="utf-8").strip(),
                             str(expected), path.name)
        self.assertEqual(sorted(values), list(range(2, 10)))
        self.assertEqual((made / "0.in").read_text(encoding="utf-8").strip(), "5")

    def test_practice_31183_to_31185_are_mirrored_with_discriminating_data(self):
        expected = {
            "31183": ("一道题搞懂输入", set(range(1, 9))),
            "31184": ("一道题搞懂输出", set(range(1, 10))),
            "31185": ("一道题搞懂内置排序函数", set(range(1, 7))),
        }
        catalog = json.loads((ROOT / "data/openjudge/catalog.json").read_text(encoding="utf-8"))
        rows = {item["id"]: item for item in catalog["problems"]
                if item["book"] == "practice" and item["id"] in expected}

        self.assertEqual(set(rows), set(expected))
        for problem_id, (title, modes) in expected.items():
            status, _, body = request(self.port, "GET", f"/practice/{problem_id}/")
            self.assertEqual(status, 200)
            self.assertIn(f"{problem_id}:{title}", body.decode("utf-8", errors="replace"))
            mirrored = (ROOT / f"data/openjudge/pages/practice__{problem_id}.html").read_text(
                encoding="utf-8")
            self.assertRegex(mirrored, rf"全局题号\s*</dt>\s*<dd>\s*{problem_id}")
            self.assertEqual(rows[problem_id]["test_count"], 40)
            data = ROOT / f"data/openjudge/tests/30000-/{problem_id}_made/data"
            found_modes = {int(path.read_text(encoding="utf-8").split()[0])
                           for path in data.glob("*.in")}
            self.assertEqual(found_modes, modes)

        input_cases = ROOT / "data/openjudge/tests/30000-/31183_made/data"
        self.assertTrue(any("  " in path.read_text(encoding="utf-8").splitlines()[1]
                            for path in input_cases.glob("*.in")
                            if path.read_text(encoding="utf-8").startswith("1\n")))
        self.assertTrue(any(path.read_text(encoding="utf-8") == "6\nEND\n"
                            for path in input_cases.glob("*.in")))

        output_cases = ROOT / "data/openjudge/tests/30000-/31184_made/data"
        output_inputs = [path.read_text(encoding="utf-8")
                         for path in output_cases.glob("*.in")]
        self.assertIn("5\n4\n10 20 30 40\n", output_inputs)
        self.assertTrue(any(text.startswith("5\n100\n") for text in output_inputs))
        outputs = [path.read_text(encoding="utf-8") for path in output_cases.glob("*.out")]
        self.assertTrue(any("#\n" in output for output in outputs))
        self.assertTrue(any(re.fullmatch(r"-?\d+\.\d{3}\n", output) for output in outputs))
        self.assertTrue(any("," in output and not output.rstrip().endswith(",") for output in outputs))

        reported_source = (ROOT / "tests/fixtures/regressions/31184_mode5_line_read.py").read_text(
            encoding="utf-8")
        verdict = judge("practice", "31184", "python", reported_source)
        self.assertEqual(verdict["status"], "Runtime Error", verdict)
        self.assertEqual(verdict["case"], 7, verdict)
        self.assertIn("invalid literal for int()", verdict["message"])

        sort_cases = ROOT / "data/openjudge/tests/30000-/31185_made/data"
        headers = [path.read_text(encoding="utf-8").splitlines()[0]
                   for path in sort_cases.glob("*.in")]
        self.assertEqual({int(header.split()[1]) for header in headers}, {1, 2})
        self.assertTrue(any("2 3\n1 4\n" in path.read_text(encoding="utf-8")
                            for path in sort_cases.glob("*.in")))

    def test_practice_31293_to_31298_are_mirrored_with_discriminating_data(self):
        """2026-10-08 新增的 6 道 OJ Inject 题：题面要看得见、样例要取得到、数据要判得动。"""
        sys.path.insert(0, str(ROOT))
        try:
            import server
        finally:
            sys.path.pop(0)
        handler = server.Handler.__new__(server.Handler)
        expected = {
            "31293": ("双十一凑单大作战", [("4\n3 2 1 10", "14"), ("7\n6 5 5 5 2 1 1", "19")]),
            "31294": ("大肥鱼卖白饭", [("5\n5 5 10 5 20", "YES"), ("4\n5 10 20 5", "NO")]),
            "31295": ("宿舍的空调", [("3\n18 25\n20 30\n16 22", "20"), ("2\n-5 0\n1 6", "-1")]),
            "31296": ("“淹园”救援", [("4 5\n3 2 2 1", "2"), ("5 3\n3 2 2 1 1", "3")]),
            "31297": ("恒星共振裂变", [("3\n4\n10\n16", "2 2\n5 5\n5 11")]),
            "31298": ("警察招募又来了", [("6 2\n1 1 -1 -1 -1 1", "2"), ("5 1\n5 -1 3 -1 -1", "3")]),
        }
        catalog = json.loads((ROOT / "data/openjudge/catalog.json").read_text(encoding="utf-8"))
        rows = {item["id"]: item for item in catalog["problems"]
                if item["book"] == "practice" and item["id"] in expected}
        self.assertEqual(set(rows), set(expected))
        cases = {}
        for problem_id, (title, samples) in expected.items():
            status, _, body = request(self.port, "GET", f"/practice/{problem_id}/")
            self.assertEqual(status, 200)
            text = body.decode("utf-8", errors="replace")
            self.assertIn(f"{problem_id}:{title}", text)
            # 题面压在 OJ Inject 的 gzip 节点里，解出来的 markdown-body 内还套着 <div>；
            # 非贪婪截取会停在第一个 </div>，页面上只剩一个空壳（2026-10-08 修的就是这个）。
            self.assertIn("输入格式", text)
            page = ROOT / f"data/openjudge/pages/practice__{problem_id}.html"
            self.assertEqual([(case["input"], case["output"]) for case in handler.sample_io(page)["cases"]],
                             samples)
            self.assertEqual(rows[problem_id]["test_count"], 40)
            data = ROOT / f"data/openjudge/tests/30000-/{problem_id}_made/data"
            cases[problem_id] = [((data / f"{i}.in").read_text(encoding="utf-8"),
                                  (data / f"{i}.out").read_text(encoding="utf-8").split())
                                 for i in range(40)]

        def ints(text):
            return list(map(int, text.split()))

        # 31293：凑不满一组的 n<3，以及超出 32 位的答案（题面原话「答案可能超过 32 位」）。
        self.assertTrue(any(ints(i)[0] < 3 for i, _ in cases["31293"]))
        self.assertTrue(any(int(o[0]) > 2 ** 31 - 1 for _, o in cases["31293"]))

        # 31294：收 20 元先付 5+5+5 的写法会把 5 元花光，正确答案是 YES 的组上判成 NO。
        def change_five_first(bills):
            five = ten = 0
            for bill in bills:
                if bill == 5:
                    five += 1
                elif bill == 10:
                    if not five:
                        return "NO"
                    five, ten = five - 1, ten + 1
                elif five >= 3:
                    five -= 3
                elif five and ten:
                    five, ten = five - 1, ten - 1
                else:
                    return "NO"
            return "YES"
        self.assertTrue(any(o == ["YES"] and change_five_first(ints(i)[1:]) == "NO"
                            for i, o in cases["31294"]))

        # 31295：-1 既可能是「无解」，也可能是真的最低温度 —— 两种都要有。
        def intersection(text):
            values = ints(text)[1:]
            return max(values[0::2]), min(values[1::2])
        bounds = [(intersection(i), o) for i, o in cases["31295"]]
        self.assertTrue(any(o == ["-1"] and low == -1 <= high for (low, high), o in bounds))
        self.assertTrue(any(o == ["-1"] and low > high for (low, high), o in bounds))

        # 31296：体重和恰好等于 C 的配对；把 `<= C` 写成 `< C` 会多用船。
        def boats_strict(text):
            values = ints(text)
            cap, weights = values[1], sorted(values[2:])
            i, j, boats = 0, len(weights) - 1, 0
            while i <= j:
                if i < j and weights[i] + weights[j] < cap:
                    i += 1
                j, boats = j - 1, boats + 1
            return str(boats)
        self.assertTrue(any(boats_strict(i) != o[0] for i, o in cases["31296"]))

        # 31297：N=4（答案 2 2）、N/2 本身是质数、以及贴着上界 10^6 的 N。
        queries = [n for i, _ in cases["31297"] for n in ints(i)[1:]]
        answers = [tuple(map(int, pair)) for _, o in cases["31297"] for pair in zip(o[0::2], o[1::2])]
        self.assertIn(4, queries)
        self.assertTrue(any(p == q and n >= 1000 for n, (p, q) in zip(queries, answers)))
        self.assertTrue(any(n >= 999_000 for n in queries))

        # 31298：服役区间 [t, t+k-1]；写成 [t, t+k] 的差一错要在数据里挂。
        def missed_off_by_one(text):
            values = ints(text)
            k, queue, missed = values[1], [], 0
            head = 0
            for t, a in enumerate(values[2:], 1):
                if a > 0:
                    queue.append([t, a])
                    continue
                while head < len(queue) and (queue[head][0] + k < t or queue[head][1] == 0):
                    head += 1
                if head == len(queue):
                    missed += 1
                else:
                    queue[head][1] -= 1
            return str(missed)
        self.assertTrue(any(missed_off_by_one(i) != o[0] for i, o in cases["31298"]))

    def test_practice_31180_is_mirrored_with_statistics_data(self):
        catalog = json.loads((ROOT / "data/openjudge/catalog.json").read_text(encoding="utf-8"))
        rows = [item for item in catalog["problems"] if item["book"] == "practice" and item["id"] == "31180"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["global_number"], 31180)
        self.assertEqual(rows[0]["test_count"], 40)
        page = (ROOT / "data/openjudge/pages/practice__31180.html").read_text(encoding="utf-8")
        self.assertIn("31180:学生数据统计分析", page)
        self.assertRegex(page, r"全局题号\s*</dt>\s*<dd>\s*31180")
        made = ROOT / "data/openjudge/tests/30000-/31180_made/data"
        self.assertEqual(len(list(made.glob("*.in"))), 40)
        self.assertEqual((made / "0.out").read_text(encoding="utf-8"),
                         "David 288\nQ1 2 165.5\nQ2 1 180.0\nQ3 1 165.2\nQ4 1 178.4\n1\nAlice 90 85 95 270\n")
        headers = {tuple(path.read_text(encoding="utf-8").splitlines()[1].split()) for path in made.glob("*.in")}
        self.assertGreater(len(headers), 5)
        import server
        handler = server.Handler.__new__(server.Handler)
        rendered = handler.local_page(ROOT / "data/openjudge/pages/practice__31180.html")
        self.assertNotIn("题目描述加载中", rendered)
        self.assertIn("在班级数据管理", rendered)
        self.assertEqual(rendered.count("在班级数据管理"), 1)
        samples = handler.sample_io(ROOT / "data/openjudge/pages/practice__31180.html")["cases"]
        self.assertEqual(samples[0]["input"].splitlines()[0], "5")
        self.assertEqual(samples[0]["output"].splitlines()[0], "David 288")

    def test_catalog_summary_is_small_and_contains_judgeable_titles(self):
        status, headers, body = request(self.port, "GET", "/api/catalog?summary=1")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertGreater(payload["tested_count"], 0)
        self.assertTrue(payload["problems"])
        self.assertTrue(all(item["test_count"] >= 1 for item in payload["problems"]))
        self.assertTrue(any(item["title"] for item in payload["problems"]))
        self.assertEqual(
            {(item["book"], item["id"], item["test_count"])
             for item in payload["problems"]
             if item["id"] in {"M29917", "29917"}},
            {("pctbook", "M29917", 41), ("practice", "29917", 41)},
        )
        self.assertLess(int(headers["Content-Length"]), 500_000)

    def test_playground_page_exposes_sandbox_workbench(self):
        cookie = self.register_and_login("pg_page", "Playground-password")
        status, _, body = request(self.port, "GET", "/playground/", cookie=cookie)
        self.assertEqual(status, 200)
        page = body.decode("utf-8")
        self.assertIn("CS101 Playground", page)
        self.assertIn('"/api/playground/" + kind', page)
        self.assertIn('/static/code-editor.js', page)
        # 语言选项由服务端注入，与提交页同一份清单；主题引导也要换进来
        self.assertIn('value="pypy3"', page)
        self.assertNotIn("__LANGUAGE_OPTIONS__", page)
        self.assertNotIn("__THEME_HEAD__", page)
        status, headers, _ = request(self.port, "GET", "/static/code-editor.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", headers.get("Content-Type", ""))

    def test_playground_requires_login(self):
        status, headers, _ = request(self.port, "GET", "/playground/")
        self.assertEqual(status, 302)
        self.assertIn("/auth/login/?next=/playground/", headers.get("Location", ""))
        # 分享链接本身不要求登录（要能从课程微信群直接点开）；运行 / 检查 / 分享仍要登录
        status, _, body = request(self.port, "GET", "/playground/AbCd2345/")
        self.assertEqual(status, 200)
        self.assertIn("CS101 Playground", body.decode("utf-8"))
        self.assertEqual(request(self.port, "GET", "/api/playground/share/AbCd2345/")[0], 404)
        for path in ("/api/playground/run", "/api/playground/check", "/api/playground/share"):
            self.assertEqual(request(self.port, "POST", path, {"language": "python", "source": "print(1)"})[0], 401, path)

    def test_playground_run_uses_stdin_and_skips_submissions(self):
        cookie = self.register_and_login("pg_runner", "Playground-password")

        def submission_count():
            _, _, raw = request(self.port, "GET", "/api/submissions?mine=1", cookie=cookie)
            return len(json.loads(raw)["submissions"])

        before = submission_count()
        status, _, raw = request(self.port, "POST", "/api/playground/run", {
            "language": "python", "source": "print(int(input()) * 2)", "stdin": "21\n"}, cookie=cookie)
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertEqual((payload["status"], payload["stdout"]), ("OK", "42\n"))
        self.assertEqual(payload["diagnostics"], [])
        self.assertEqual(submission_count(), before)
        # 运行期异常：诊断指向用户代码里出错的那一行，报错里不带沙箱临时目录
        _, _, raw = request(self.port, "POST", "/api/playground/run", {
            "language": "python", "source": "x = 1\nprint(x // 0)\n", "stdin": ""}, cookie=cookie)
        payload = json.loads(raw)
        self.assertEqual(payload["status"], "Runtime Error")
        self.assertEqual(payload["diagnostics"][0]["line"], 2)
        self.assertNotIn("cs101-run-", payload["stderr"])
        # 白名单外的语言不能透传给 prepare_program（它会把未知语言当 C++ 编译）
        status, _, _ = request(self.port, "POST", "/api/playground/run", {
            "language": "rust", "source": "fn main(){}"}, cookie=cookie)
        self.assertEqual(status, 400)

    def test_playground_check_reports_compiler_line_numbers(self):
        cookie = self.register_and_login("pg_checker", "Playground-password")
        _, _, raw = request(self.port, "POST", "/api/playground/check", {
            "language": "python", "source": "def f(:\n    pass\n"}, cookie=cookie)
        payload = json.loads(raw)
        self.assertEqual(payload["status"], "Compile Error")
        self.assertEqual(payload["diagnostics"][0]["line"], 1)
        _, _, raw = request(self.port, "POST", "/api/playground/check", {
            "language": "python", "source": "while True:\n    pass\n"}, cookie=cookie)
        # 只编译不执行：死循环也要秒回 OK
        self.assertEqual(json.loads(raw)["status"], "OK")
        if shutil.which("g++"):
            _, _, raw = request(self.port, "POST", "/api/playground/check", {
                "language": "cpp", "source": "#include <cstdio>\nint main() {\n  int a = 1\n  return a;\n}\n"}, cookie=cookie)
            payload = json.loads(raw)
            self.assertEqual(payload["status"], "Compile Error")
            self.assertIn(payload["diagnostics"][0]["line"], {3, 4})
            self.assertNotIn("/tmp/", payload["message"])

    def test_playground_share_is_a_stable_short_link(self):
        cookie = self.register_and_login("pg_sharer", "Playground-password")
        snippet = {"language": "cpp", "source": "int main() { return 0; }\n", "stdin": "1 2\n"}
        status, _, raw = request(self.port, "POST", "/api/playground/share", snippet, cookie=cookie)
        self.assertEqual(status, 200)
        created = json.loads(raw)
        self.assertRegex(created["id"], r"^[A-Za-z0-9]{8}$")
        self.assertEqual(created["url"], f"/playground/{created['id']}/")
        # 发到群里的完整链接用对外地址拼（套件里 CS101_PUBLIC_URL 指向这个地址），不是请求来的 Host
        self.assertEqual(created["link"], f"http://10.129.81.235:8000/playground/{created['id']}/")
        # 同一份内容再分享一次：同一条链接，不重复入库
        _, _, raw = request(self.port, "POST", "/api/playground/share", snippet, cookie=cookie)
        self.assertEqual(json.loads(raw)["id"], created["id"])
        # 别的登录用户打开：拿到完整快照，页面路由本身也能打开
        viewer = self.register_and_login("pg_viewer", "Playground-password")
        status, _, raw = request(self.port, "GET", f"/api/playground/share/{created['id']}/", cookie=viewer)
        self.assertEqual(status, 200)
        shared = json.loads(raw)
        self.assertEqual({k: shared[k] for k in snippet}, snippet)
        self.assertEqual(shared["author"], "pg_sharer")
        self.assertEqual(request(self.port, "GET", created["url"], cookie=viewer)[0], 200)
        # 没登录的人（微信群里点开）也能拿到同一份快照
        status, _, raw = request(self.port, "GET", f"/api/playground/share/{created['id']}/")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["source"], snippet["source"])
        self.assertNotIn("user", json.loads(raw))
        self.assertEqual(request(self.port, "GET", "/api/playground/share/Zzzz9999/", cookie=viewer)[0], 404)
        status, _, _ = request(self.port, "POST", "/api/playground/share",
                               {"language": "python", "source": "   "}, cookie=cookie)
        self.assertEqual(status, 400)

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能真跑编辑器代码")
    def test_playground_editor_core_runs(self):
        """在 node 里真跑 `static/code-editor.js` 的纯函数：按语言切 token、即时检查、编辑动作。"""
        harness = r"""
const E = require(process.argv[2]);
const kinds = (code, lang) => E.scan(code, lang).map(t => t[0] + ":" + code.slice(t[1], t[2]));
const has = (code, lang, ...want) => { const got = kinds(code, lang); return want.every(w => got.includes(w)) || (console.error(lang, got), false); };
const checks = {
  python: has('def f(x): # c\n  return f"a{x}" + str(1)', "python", "kw:def", "fn:f", "com:# c", 'str:f"a{x}"', "type:str", "num:1"),
  boundary: !kinds("classic = 1", "python").some(k => k.startsWith("kw:")),
  cpp: has('#include <vector>\nauto s = R"(a"b)";', "cpp", "pre:#include <vector>", "kw:auto", 'str:R"(a"b)"'),
  csharp: has('var s = @"a""b";', "csharp", 'str:@"a""b"'),
  fsharp: has('let x = (*) (* note *)', "fsharp", "com:(* note *)") && !kinds("let x = (*) 1 2", "fsharp").some(k => k.startsWith("com:")),
  vbnet: has("DIM s As String ' note", "vbnet", "kw:DIM", "com:' note"),
  swift: has('print("v \\(n)")', "swift", 'str:"v \\(n)"'),
  objc: has('NSString *s = @"hi";', "objc", 'str:@"hi"', "type:NSString"),
  escaped: !E.highlight("x = '<b>'", "python").includes("<b>"),
  lintClean: E.lint("int main() { return (1); }", "cpp").length === 0,
  lintBrackets: JSON.stringify(E.lint("print((1)\n", "python").map(d => [d.line, d.column])) === "[[1,6]]",
  // 漏写的 ")" 要报在它自己那一行，而不是报在后面的 "}" 上
  lintBlamesOpener: JSON.stringify(E.lint("int main() {\n  int a = (1\n  return 0;\n}", "cpp").map(d => [d.line, d.column])) === "[[2,11]]",
  lintExtraCloser: E.lint("f())", "python")[0].message === "多余的 ')'",
  lintString: E.lint('x = "abc\n', "python")[0].message === "字符串没有结束",
  lintSkipsStrings: E.lint('s = "(" + f()', "python").length === 0,
  pair: JSON.stringify(E.bracketMatch("a[b(c)]", 1, "python")) === "[1,6]",
  comment: E.toggleComment("a\nb", 0, 3, "cpp").insert === "// a\n// b"
        && E.toggleComment("# a\n# b", 0, 7, "python").insert === "a\nb",
  shift: E.shiftLines("a\nb", 0, 3, false).insert === "    a\n    b" && E.shiftLines("    a", 0, 0, true).insert === "a",
  indent: E.indentFor("    if x:", 9, "python") === "        " && E.indentFor("    return 1", 12, "python") === ""
       && E.indentFor("If x Then", 9, "vbnet") === "    ",
  enter: E.enterAction("f(){}", 4, 4, "cpp").insert === "\n    \n",
  quoteClosesString: E.pairAction('x = "abc', 8, 8, '"', "python") === null,
  fstringPrefix: E.pairAction("print(f", 7, 7, '"', "python").insert === '""',
  apostrophe: E.pairAction("don", 3, 3, "'", "python") === null,
};
const failed = Object.keys(checks).filter(k => !checks[k]);
if (failed.length) { console.error("failed:", failed.join(", ")); process.exit(1); }
"""
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as handle:
            handle.write(harness)
            path = handle.name
        self.addCleanup(os.unlink, path)
        result = subprocess.run(["node", path, str(ROOT / "static" / "code-editor.js")],
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, (result.stderr or result.stdout)[:800])

    def test_parse_diagnostics_understands_each_toolchain(self):
        from judge import parse_diagnostics
        gcc = "/tmp/cs101-run-ab12/main.cpp: In function 'int main()':\n/tmp/cs101-run-ab12/main.cpp:3:2: error: expected ';'\n"
        self.assertEqual(parse_diagnostics(gcc), [{"line": 3, "column": 2, "severity": "error", "message": "expected ';'"}])
        dotnet = "/tmp/cs101-run-x/Program.cs(7,13): error CS1002: ; expected [/tmp/cs101-run-x/Judge.csproj]"
        self.assertEqual(parse_diagnostics(dotnet)[0]["line"], 7)
        self.assertEqual(parse_diagnostics("invalid syntax (main.py, line 4)")[0]["line"], 4)
        traceback = ('Traceback (most recent call last):\n  File "/tmp/cs101-run-q/main.py", line 5, in <module>\n'
                     '    f()\n  File "/tmp/cs101-run-q/main.py", line 2, in f\n    1/0\nZeroDivisionError: division by zero\n')
        self.assertEqual(parse_diagnostics(traceback),
                         [{"line": 2, "column": 0, "severity": "error", "message": "ZeroDivisionError: division by zero"}])
        self.assertEqual(parse_diagnostics("/usr/include/stdio.h:10:1: error: boom"), [])

    def test_catalog_response_omits_internal_test_case_paths(self):
        """目录接口不再透出 `test_cases`。

        那是每题逐组的数据文件路径清单，占整份响应的 90%（改动前实测 4.25MB，
        其中 3.9MB 是它），而 `problems.html` 与 `admin.html` 一个字段都没读。
        判题取数据走 `catalog_raw()`，不经这个响应，所以去掉它不影响任何功能，
        顺带也不再把 `_made/` 与归档目录的内部布局透给访客。
        """
        status, headers, body = request(self.port, "GET", "/api/catalog")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertGreater(len(payload["problems"]), 1000)
        self.assertEqual([], [item["id"] for item in payload["problems"] if "test_cases" in item])
        # 页面真正要用的字段一个都不能少 —— 否则「瘦身」就成了删功能。
        sample = payload["problems"][0]
        for field in ("book", "id", "path", "title", "test_count",
                      "pass_rate", "accepted_count", "attempt_count"):
            self.assertIn(field, sample)
        # 字段本身还在盘上（判题要用），只是不发出去。
        catalog = json.loads((ROOT / "data/openjudge/catalog.json").read_text(encoding="utf-8"))
        self.assertTrue(any(item.get("test_cases") for item in catalog["problems"]))
        # 改动前这里是 4,351,449 字节。留一个数量级的余量，只钉住「不再是几 MB」。
        self.assertLess(int(headers["Content-Length"]), 1_000_000)

    def test_text_responses_are_gzipped_only_when_the_client_accepts(self):
        """大文本响应按 Accept-Encoding 压缩；小响应和图片不压。"""
        _, plain_headers, plain_body = request(self.port, "GET", "/api/catalog")
        self.assertNotIn("Content-Encoding", plain_headers)

        status, headers, body = request(self.port, "GET", "/api/catalog",
                                        extra_headers={"Accept-Encoding": "gzip"})
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Encoding"), "gzip")
        # 压过的响应必须声明 Vary，否则中间缓存会把 gzip 那份发给不支持的客户端。
        self.assertEqual(headers.get("Vary"), "Accept-Encoding")
        self.assertLess(len(body), len(plain_body) / 4)
        self.assertEqual(json.loads(gzip.decompress(body)), json.loads(plain_body))

        # 1KB 以下不压：压完常常更大，省下的字节还不够一个包。
        _, small_headers, small_body = request(self.port, "GET", "/api/me",
                                               extra_headers={"Accept-Encoding": "gzip"})
        self.assertLess(len(small_body), 1024)
        self.assertNotIn("Content-Encoding", small_headers)

        # 图片本身已是压缩格式，再压一遍是纯 CPU 浪费。
        _, image_headers, _ = request(self.port, "GET", MIRROR_IMAGE_PATH,
                                      extra_headers={"Accept-Encoding": "gzip"})
        self.assertNotIn("Content-Encoding", image_headers)

    def test_compression_skips_what_it_cannot_help(self):
        """压缩的四条规则各自可判。

        走 HTTP 那条路验不到「1KB 以下不压」：小到触发阈值的响应通常也压不动，
        两条规则效果重合 —— 把阈值删了用例照样绿（第一版就是这样）。
        所以这里直接对决策函数验，正文自己造。
        """
        import server
        big = b"print('hello world')\n" * 200          # 4200 字节，压得动
        small = b"print('hello world')\n" * 30         # 630 字节，也压得动，但没到阈值
        noisy = os.urandom(4096)                       # 够大但压不动

        packed = server.gzip_if_worthwhile(big, "application/json; charset=utf-8", True)
        self.assertIsNotNone(packed)
        self.assertLess(len(packed), len(big))
        self.assertEqual(gzip.decompress(packed), big)

        self.assertIsNone(server.gzip_if_worthwhile(big, "application/json", False),
                          "客户端没说支持 gzip 就不能压")
        self.assertLess(len(gzip.compress(small, server.GZIP_LEVEL)), len(small),
                        "这份样本本身是压得动的，下一条断言才有意义")
        self.assertIsNone(server.gzip_if_worthwhile(small, "text/html; charset=utf-8", True),
                          "1KB 以下不压")
        self.assertIsNone(server.gzip_if_worthwhile(big, "image/png", True),
                          "图片已是压缩格式")
        self.assertIsNone(server.gzip_if_worthwhile(noisy, "text/plain", True),
                          "压不动就别压")

    def test_content_negotiation_honours_quality_values(self):
        """`Accept-Encoding: gzip;q=0` 的意思是**不要** gzip。

        子串匹配读不出质量值：改动前 `"gzip" in header` 把明确禁用压缩的客户端
        也当成「要」。这里连 HTTP 那一端一起验，免得只在纯函数上成立。
        """
        import server
        cases = {
            "": False,                       # 没有这个头就不压
            "gzip": True,
            "GZIP": True,                    # token 大小写不敏感
            "x-gzip": True,                  # HTTP/1.0 的遗留别名
            "gzip;q=0": False,               # 明确拒绝
            "gzip; q=0": False,              # 分号后的空格是合法的
            "gzip;q=0.000": False,
            "gzip;q=0.5": True,
            "gzip;q=1.0": True,
            "deflate, gzip;q=0": False,      # 列了别的，唯独拒绝 gzip
            "deflate, gzip": True,
            "deflate": False,                # 没列 gzip 也没通配符
            "*": True,                       # 通配符覆盖 gzip
            "*;q=0": False,
            "br, *;q=0.1": True,
            "gzip, *;q=0": True,             # 显式条目优先于通配符
            "gzip;q=0, *": False,            # 反过来也一样
            "gzip;q=nonsense": False,        # 读不懂的 q 一律当作不接受
            # RFC 9110 §12.4.2：q 只能落在 0..1，范围外的与「读不懂」同等对待。
            # 注意 q=-1 / q=nan 会被 `q > 0` 顺带挡住 —— 那是巧合不是判据，
            # 所以这里必须有 q>1 的用例，`q=2` 正是这么漏过第一轮的。
            "gzip;q=2": False,
            "gzip;q=1.1": False,
            "gzip;q=inf": False,
            "gzip;q=infinity": False,
            "gzip;q=-1": False,
            "gzip;q=nan": False,
            "*;q=2": False,
            "gzip;q=2, deflate": False,      # 畸形条目不因为旁边有别的就复活
            "gzip;q=1.000": True,            # 合法的写法不能被误伤
            "gzip;q=1e-3": True,             # 0.001，仍在范围内
        }
        for header, expected in cases.items():
            with self.subTest(header=header or "(缺)"):
                self.assertEqual(expected, server.accepts_gzip(header))

        for header in ("gzip;q=0", "*;q=0", "deflate", "gzip;q=2", "gzip;q=inf"):
            with self.subTest(over_http=header):
                _, headers, _ = request(self.port, "GET", "/api/catalog",
                                        extra_headers={"Accept-Encoding": header})
                self.assertNotIn("Content-Encoding", headers)
        _, headers, body = request(self.port, "GET", "/api/catalog",
                                   extra_headers={"Accept-Encoding": "gzip;q=0.3"})
        self.assertEqual("gzip", headers.get("Content-Encoding"))
        self.assertTrue(json.loads(gzip.decompress(body))["problems"])

    def test_static_files_revalidate_with_an_etag(self):
        """静态文件带 ETag，命中就只回 304。

        改动前全站只有 favicon 跳转有一条缓存头，`theme.css` 每翻一页重下。
        """
        status, headers, body = request(self.port, "GET", "/static/theme.css")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Cache-Control"), "no-cache")
        etag = headers["ETag"]
        self.assertTrue(body)

        status, headers, cached = request(self.port, "GET", "/static/theme.css",
                                          extra_headers={"If-None-Match": etag})
        self.assertEqual(status, 304)
        self.assertEqual(cached, b"")
        self.assertEqual(headers.get("ETag"), etag)

        # 对不上的 ETag 必须重新发正文，否则改完 CSS 上线看不到。
        status, _, refreshed = request(self.port, "GET", "/static/theme.css",
                                       extra_headers={"If-None-Match": 'W/"0-0"'})
        self.assertEqual(status, 200)
        self.assertEqual(refreshed, body)

    def test_only_content_hashed_images_are_cached_as_immutable(self):
        """`mirror/` 下的文件名就是内容哈希，同名文件内容不会变，所以可以 immutable。

        判据落在**命名方式**上，不是「是不是图片」：`images/1003/hangover.jpg`
        保留了上游路径名，同名文件将来可能换内容，它就只能走复验。
        """
        _, headers, _ = request(self.port, "GET", MIRROR_IMAGE_PATH)
        self.assertEqual(headers.get("Cache-Control"), "public, max-age=31536000, immutable")

        _, headers, _ = request(self.port, "GET", "/static/openjudge/images/1003/hangover.jpg")
        self.assertEqual(headers.get("Cache-Control"), "no-cache")

    def test_failing_snippets_read_the_catalog_through_the_cache(self):
        """出错片段走 `catalog_raw()` 的缓存，不再自己解析 5.6MB 的 catalog。

        改动前一次 WA 反馈要把整份目录解析两遍（输入一遍、期望输出一遍），
        实测每遍 40ms。这里用替身计数 —— 谁要是改回直接读盘，替身就不会被调到。
        """
        import server
        calls = []
        original = server.catalog_raw

        def counted():
            calls.append(1)
            return original()

        server.catalog_raw = counted
        try:
            snippet = server.failing_input_snippet(SUBMIT_BOOK, SUBMIT_PROBLEM, 1)
            expected = server.failing_output_snippet(SUBMIT_BOOK, SUBMIT_PROBLEM, 1)
        finally:
            server.catalog_raw = original
        self.assertIsNotNone(snippet)
        self.assertIsNotNone(expected)
        self.assertEqual(len(calls), 2)
        self.assertIsNone(server.failing_input_snippet(SUBMIT_BOOK, SUBMIT_PROBLEM, 9999))

    def test_submissions_table_is_indexed_and_runs_in_wal(self):
        """索引要真的被查询计划用上，不是建着好看。

        每行提交都带整份源码（`source` 列），全表扫描扫的是代码正文。
        这里对四个索引各挑一条**站上真在跑的**查询形状，断言计划里出现它的名字；
        把哪条 `create index` 删掉，对应断言就会变成 SCAN。
        """
        import server
        with tempfile.TemporaryDirectory() as workdir:
            path = Path(workdir) / "course.db"
            saved = server.DB
            server.DB = path
            try:
                server.init_db()
            finally:
                server.DB = saved
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute("pragma journal_mode").fetchone()[0], "wal")
                plans = {
                    "submissions_book_problem_id":
                        "select book, problem, count(*) from submissions group by book, problem",
                    "submissions_book_user":
                        "select min(user) from submissions where book = 'x' group by lower(user)",
                    "submissions_user_id":
                        "select id from submissions where lower(user) = lower('y')"
                        " order by id desc limit 100",
                    "submissions_result_problem":
                        "select count(distinct problem) from submissions where result = 'Accepted'",
                }
                for index, query in plans.items():
                    plan = " ".join(str(row) for row in db.execute("explain query plan " + query))
                    self.assertIn(index, plan, query)

    def test_pages_declare_the_local_favicon(self):
        """标签页图标必须是本站的。

        这条以前是坏的，而且坏得不显眼：页面不声明图标，浏览器就隐式请求
        `/favicon.ico`；那条路径没人接，于是落到上游代理，**真的从 openjudge
        取回了 POJ 的图标**。所以两头都要钉：页面声明了图标，`/favicon.ico`
        也不再转发给上游。
        """
        for path in ("/", "/problems/", "/history/", "/book/pctbook/",
                     "/pctbook/E03406/", "/help/", "/auth/login/", "/register/"):
            _, _, body = request(self.port, "GET", path)
            self.assertIn('href="/static/favicon.svg"',
                          body.decode("utf-8", errors="replace"), path)

        status, headers, _ = request(self.port, "GET", "/favicon.ico")
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], "/static/favicon.svg")

        status, headers, body = request(self.port, "GET", "/static/favicon.svg")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "image/svg+xml")
        self.assertIn(b"<svg", body)
        # 图标本身得是合法 XML —— 注释里一个 `--` 就能让整份 SVG 静默不显示。
        import xml.dom.minidom
        xml.dom.minidom.parseString(body)

    def test_every_page_gets_the_theme_boot_injected(self):
        """占位符必须在发出去之前被换掉。

        主题引导集中到 `THEME_HEAD` 之后，模板里留的是 `__THEME_HEAD__`。
        哪个页面绕开了 `send_html()`，占位符就会**原样出现在页面上** ——
        那不只是少了深色，是把一行内部标记印给用户看。
        """
        import server
        for path in ("/", "/problems/", "/history/", "/admin/", "/book/pctbook/",
                     "/pctbook/E03406/", "/pctbook/E03406/submit/", "/help/",
                     "/auth/login/", "/register/", "/auth/forgot/", "/auth/reset/?token=x",
                     "/auth/activate/?token=x"):
            with self.subTest(page=path):
                status, _, body = request(self.port, "GET", path)
                self.assertEqual(status, 200)
                text = body.decode("utf-8", errors="replace")
                self.assertNotIn(server.THEME_HEAD_SLOT, text, "占位符没被替换")
                self.assertIn("localStorage.getItem('cs101-theme')", text, "缺主题引导")
                self.assertIn('href="/static/theme.css"', text)

    def test_mirror_pages_do_not_link_the_upstream_favicon(self):
        _, _, body = request(self.port, "GET", "/pctbook/")
        text = body.decode("utf-8", errors="replace")
        self.assertNotIn("static.openjudge.cn/styles/favicon.ico", text)

    def test_hangover_statement_uses_the_local_image(self):
        status, _, body = request(self.port, "GET", "/pctbook/E01003/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8", errors="replace")
        local_path = "/static/openjudge/images/1003/hangover.jpg"
        self.assertIn(f'src="{local_path}"', text)
        self.assertNotIn("media.openjudge.cn/images/1003/hangover.jpg", text)

        status, headers, image = request(self.port, "GET", local_path)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "image/jpeg")
        self.assertEqual(len(image), 8682)
        self.assertTrue(image.startswith(b"\xff\xd8\xff"))

    def test_m01328_statement_uses_its_local_gif(self):
        source = "http://media.openjudge.cn/images/g330/1328_1.jpg"
        manifest = json.loads((STATIC_DIR / "openjudge/images/manifest.json").read_text())
        local_path = manifest["assets"][source]["path"]

        status, _, body = request(self.port, "GET", "/pctbook/M01328/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8", errors="replace")
        self.assertIn(f"src={local_path}", text)
        self.assertNotIn(source, text)

        status, headers, image = request(self.port, "GET", local_path)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "image/gif")
        self.assertTrue(image.startswith(b"GIF89a"))

    def test_book_page_serves_the_three_tabs(self):
        for view, path in (("problems", "/book/pctbook/"),
                           ("ranking", "/book/pctbook/ranking/"),
                           ("status", "/book/pctbook/status/")):
            status, _, body = request(self.port, "GET", path)
            self.assertEqual(status, 200, path)
            text = body.decode("utf-8", errors="replace")
            self.assertNotIn("__BOOK", text)                  # 占位符全部替换掉了
            self.assertNotIn("__VIEW_JSON__", text)
            self.assertIn("计算思维算法实践", text)
            self.assertIn('href="/book/pctbook/ranking/"', text)
            self.assertIn('href="/book/pctbook/status/"', text)
            self.assertIn(f'VIEW = "{view}"', text)

    def test_unknown_book_does_not_render_the_book_page(self):
        # 断言内容而不是状态码：不认识的路径会落到上游代理，
        # 而上游 cs101.openjudge.cn 对不存在的路径自己就返回 200（软 404）。
        _, _, body = request(self.port, "GET", "/book/not-a-book/")
        self.assertNotIn(b"tab-ranking", body)

    def test_home_links_book_titles_to_the_book_page(self):
        status, _, body = request(self.port, "GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("/book/${encodeURIComponent(book)}/", body.decode("utf-8", errors="replace"))

    def test_book_api_keeps_ranking_and_status_behind_login(self):
        """题目表公开，排名和状态要登录 —— 站点现在对公网开着。"""
        status, _, body = request(self.port, "GET", "/api/books/pctbook/")
        self.assertEqual(status, 200)
        anonymous = json.loads(body)
        self.assertFalse(anonymous["authenticated"])
        self.assertEqual(anonymous["ranking"], [])
        self.assertEqual(anonymous["status"], [])
        self.assertTrue(anonymous["problems"])
        self.assertEqual(anonymous["name"], "计算思维算法实践")
        self.assertGreater(anonymous["tested_count"], 0)
        self.assertTrue(any(item["id"] == SUBMIT_PROBLEM for item in anonymous["problems"]))

        username = "t026_book"
        cookie = self.register_and_login(username, "T026-password")
        status, _, _ = request(self.port, "POST", "/api/submit", {
            "book": SUBMIT_BOOK, "problem": SUBMIT_PROBLEM, "language": "python",
            "source": "print('wrong')",
        }, cookie=cookie)
        self.assertEqual(status, 200)

        status, _, body = request(self.port, "GET", "/api/books/pctbook/", cookie=cookie)
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertTrue(payload["authenticated"])
        self.assertIn(username, [row["user"] for row in payload["ranking"]])
        latest = payload["status"][0]
        self.assertEqual(latest["user"], username)
        self.assertEqual(latest["problem"], SUBMIT_PROBLEM)
        self.assertEqual(latest["result"], "Wrong Answer")
        self.assertEqual(latest["language"], "python")
        self.assertGreaterEqual(latest["time_ms"], 0)
        # 出错那组的输入/期望输出是测试数据，公开就是泄题。整个响应里都不能有。
        self.assertNotIn(b"failing_input", body)
        self.assertNotIn(b"expected_output", body)
        self.assertNotIn(b"print('wrong')", body)
        # 题目表里这道题的通过/尝试人数跟着这次提交动了。
        row = next(item for item in payload["problems"] if item["id"] == SUBMIT_PROBLEM)
        self.assertGreaterEqual(row["attempt_count"], 1)

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能真跑页面里的排序代码")
    def test_problem_table_sorts_by_accepted_count_by_default(self):
        """在 node 里真跑一遍页面里的排序函数。

        这段逻辑全在浏览器里跑，HTTP 断言只能看到「字符串在不在」。
        而这里有两个只有真跑才看得出来的点：通过率是 `"80%"` 这种**字符串**
        （直接比会把 `"9%"` 排在 `"80%"` 后面），以及大量并列 0 的行必须**保持题号序**
        （否则看起来像每次刷新都在乱跳）。照 `test_submit_page_highlighter_runs` 的做法。
        """
        page = (ROOT / "book.html").read_text(encoding="utf-8")
        script = page[page.index("<script>") + 8: page.rindex("</script>")]
        core = script[script.index("function sortValue"): script.index("function badge")]
        harness = core + """
// A0 是「很多人交过、没人过」，A1/A3 是「根本没人交过」。这两件事不一样，
// 排序必须分得开 —— 所以 A0 故意排在 A1/A3 前面，把两种取值区分出来。
const items = [
  {id: "A0", accepted_count: 0,  attempt_count: 7,   pass_rate: "0%"},
  {id: "A1", accepted_count: 0,  attempt_count: 0,   pass_rate: ""},
  {id: "A2", accepted_count: 9,  attempt_count: 100, pass_rate: "9%"},
  {id: "A3", accepted_count: 0,  attempt_count: 0,   pass_rate: ""},
  {id: "A4", accepted_count: 40, attempt_count: 50,  pass_rate: "80%"},
];
const ids = (sort) => sortProblems(items, sort).map(p => p.id).join(",");
// 默认：通过人数从多到少；并列的 0 保持传入顺序（稳定排序）
const byAccepted = ids({key: "accepted_count", dir: -1}) === "A4,A2,A0,A1,A3";
// 通过率按数值比，不是按字符串 —— 字符串比会得出 "9%" > "80%"
const byRate = ids({key: "pass_rate", dir: -1}) === "A4,A2,A0,A1,A3";
// 没人交过的题压在 0% 之后，而不是跟「7 个人交了没一个过」混成一档
const rateAsc = ids({key: "pass_rate", dir: 1}) === "A1,A3,A0,A2,A4";
// 题号列仍然能排回去
const byId = ids({key: "id", dir: 1}) === "A0,A1,A2,A3,A4";
// 原数组不被就地改动
const untouched = items.map(p => p.id).join(",") === "A0,A1,A2,A3,A4";
process.exit(byAccepted && byRate && rateAsc && byId && untouched ? 0 : 1);
"""
        with tempfile.NamedTemporaryFile("w", suffix=".mjs", encoding="utf-8", delete=False) as handle:
            handle.write(harness)
            path = handle.name
        self.addCleanup(os.unlink, path)
        result = subprocess.run(["node", path], capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0,
                         "题目表排序不对（通过人数默认降序 / 通过率按数值 / 稳定）："
                         + (result.stderr or result.stdout)[:400])
        # 默认排序键得真的是通过人数 —— 上面那段只证明函数对，不证明页面用了它
        self.assertIn("let sort = { key: 'accepted_count', dir: -1 };", script)
        self.assertIn('data-key="${h.key}"', script)

    def test_book_user_and_solution_pages_render(self):
        for view, path in (("user", "/book/pctbook/user/ZHANGSan/"),
                           ("solution", "/book/pctbook/solution/12/")):
            status, _, body = request(self.port, "GET", path)
            self.assertEqual(status, 200, path)
            text = body.decode("utf-8", errors="replace")
            self.assertNotIn("__SUBJECT_JSON__", text)
            self.assertIn(f'VIEW = "{view}"', text)
        # 用户名原样带进页面，而不是靠前端从 URL 里再解一次
        _, _, body = request(self.port, "GET", "/book/pctbook/user/ZHANGSan/")
        self.assertIn('SUBJECT = "ZHANGSan"', body.decode("utf-8", errors="replace"))

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能真跑提交详情页的高亮代码")
    def test_solution_page_highlights_submitted_source_and_offers_copy(self):
        page = (ROOT / "book.html").read_text(encoding="utf-8")
        script = page[page.index("<script>") + 8: page.rindex("</script>")]
        core = script[script.index("const PY_KW"): script.index("const statusQuery")]
        harness = (
            'const esc = s => String(s ?? "").replace(/[&<>"\\\']/g, '
            'c => ({"&":"&amp;","<":"&lt;",">":"&gt;","\\\"":"&quot;","\\\'":"&#39;"}[c]));\n'
            + core + "\n"
            + 'const python = highlightSource("def f(): # note\\n  return \'<b>\' + 1", "python");\n'
            + 'const cpp = highlightSource("#include <x>\\nint main() { return 0; }", "cpp");\n'
            + 'const vb = highlightSource("Dim answer As Integer\\n\' note", "vbnet");\n'
            + 'const good = ["t-kw", "t-com", "t-str", "t-num"].every(c => python.includes(\'class="\' + c + \'"\'))'
            + ' && cpp.includes(\'class="t-pre"\') && vb.includes(\'class="t-kw"\')'
            + ' && !python.includes("<b>");\n'
            + 'process.exit(good ? 0 : 1);\n'
        )
        with tempfile.NamedTemporaryFile("w", suffix=".mjs", encoding="utf-8", delete=False) as handle:
            handle.write(harness)
            path = handle.name
        self.addCleanup(os.unlink, path)
        result = subprocess.run(["node", path], capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn('onclick="copySource(this)"', script)
        self.assertIn('navigator.clipboard', script)

    def test_ranking_and_status_link_to_the_new_pages(self):
        _, _, body = request(self.port, "GET", "/book/pctbook/ranking/")
        text = body.decode("utf-8", errors="replace")
        self.assertIn("/history/?user=${encodeURIComponent(name)}", text)
        self.assertIn("/book/${encodeURIComponent(BOOK)}/solution/${encodeURIComponent(s.id)}/", text)

    def test_user_page_lists_problems_without_leaking_code(self):
        query = "/api/books/pctbook/user/t026_userpage/"
        status, _, _ = request(self.port, "GET", query)
        self.assertEqual(status, 401)

        cookie = self.register_and_login("t026_userpage", "T026-password")
        status, _, body = request(self.port, "GET", "/api/books/pctbook/user/nobody_at_all/",
                                  cookie=cookie)
        self.assertEqual(status, 404)

        for source in ("print('wrong')", "print('still wrong')"):
            status, _, _ = request(self.port, "POST", "/api/submit", {
                "book": SUBMIT_BOOK, "problem": SUBMIT_PROBLEM, "language": "python",
                "source": source,
            }, cookie=cookie)
            self.assertEqual(status, 200)

        # 大小写不同也要认出是同一个人（排名就是按 lower(user) 归并的）
        status, _, body = request(self.port, "GET", "/api/books/pctbook/user/T026_USERPAGE/",
                                  cookie=cookie)
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["user"], "t026_userpage")
        self.assertEqual(payload["solved"], 0)
        self.assertEqual(payload["attempted"], 1)
        self.assertEqual(payload["submissions"], 2)
        row = payload["problems"][0]
        self.assertEqual(row["id"], SUBMIT_PROBLEM)
        self.assertEqual(row["result"], "Wrong Answer")
        self.assertEqual(row["attempts"], 2)
        self.assertIsNone(row["accepted_at"])
        # 这一页是给别人看的：不出代码，也不出判题详情。
        self.assertNotIn(b"print('wrong')", body)
        self.assertNotIn(b"failing_input", body)
        self.assertNotIn(b"source", body)

    def test_solution_page_keeps_code_to_the_owner_and_admin(self):
        owner = self.register_and_login("t026_sol_owner", "T026-password")
        other = self.register_and_login("t026_sol_other", "T026-password")
        status, _, _ = request(self.port, "POST", "/api/submit", {
            "book": SUBMIT_BOOK, "problem": SUBMIT_PROBLEM, "language": "python",
            "source": "print('owner code')",
        }, cookie=owner)
        self.assertEqual(status, 200)
        submission_id = None
        _, _, body = request(self.port, "GET", "/api/books/pctbook/", cookie=owner)
        for row in json.loads(body)["status"]:
            if row["user"] == "t026_sol_owner":
                submission_id = row["id"]; break
        self.assertIsNotNone(submission_id, "状态行必须带 id，否则前端拼不出详情页链接")
        query = f"/api/books/pctbook/solution/{submission_id}/"

        status, _, _ = request(self.port, "GET", query)
        self.assertEqual(status, 401)
        status, _, _ = request(self.port, "GET", "/api/books/pctbook/solution/99999999/", cookie=owner)
        self.assertEqual(status, 404)
        # 换个题库取同一个 id：这条提交不属于那个题库，不能被取出来
        status, _, _ = request(self.port, "GET",
                               f"/api/books/dsapre/solution/{submission_id}/", cookie=owner)
        self.assertEqual(status, 404)

        status, _, body = request(self.port, "GET", query, cookie=owner)
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertTrue(payload["mine"])
        self.assertEqual(payload["user"], "t026_sol_owner")
        self.assertEqual(payload["source"], "print('owner code')")
        self.assertTrue(payload["detail"])
        self.assertGreaterEqual(payload["time_ms"], 0)

        status, _, body = request(self.port, "GET", query, cookie=other)
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertFalse(payload["mine"])
        self.assertEqual(payload["source"], "")
        self.assertEqual(payload["detail"], {})
        # 记分板那半仍然看得见 —— 上游的状态页也是这样。
        self.assertEqual(payload["result"], "Wrong Answer")
        self.assertEqual(payload["user"], "t026_sol_owner")
        self.assertNotIn(b"print('owner code')", body)
        self.assertNotIn(b"failing_input", body)

        status, _, body = request(self.port, "GET", query, cookie=self._admin_cookie())
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["source"], "print('owner code')")

    def test_book_page_links_the_counts_to_the_statistics_page(self):
        status, _, body = request(self.port, "GET", "/book/pctbook/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8", errors="replace")
        self.assertIn("/history/?book=${encodeURIComponent(BOOK)}"
                      "&problem=${encodeURIComponent(p.id)}", text)

    def test_problem_statistics_keeps_code_and_detail_to_the_owner(self):
        """题库页的人数点进去就是这个查询。老规则在这条 URL 上也得成立。"""
        query = f"/api/submissions?book={SUBMIT_BOOK}&problem={SUBMIT_PROBLEM}&limit=500"
        status, _, _ = request(self.port, "GET", query)
        self.assertEqual(status, 401)

        first = self.register_and_login("t026_stat_a", "T026-password")
        second = self.register_and_login("t026_stat_b", "T026-password")
        for cookie, source in ((first, "print('aaa')"), (second, "print('bbb')")):
            status, _, _ = request(self.port, "POST", "/api/submit", {
                "book": SUBMIT_BOOK, "problem": SUBMIT_PROBLEM, "language": "python",
                "source": source,
            }, cookie=cookie)
            self.assertEqual(status, 200)

        status, _, body = request(self.port, "GET", query, cookie=second)
        self.assertEqual(status, 200)
        rows = json.loads(body)["submissions"]
        self.assertTrue(all(row["problem"] == SUBMIT_PROBLEM for row in rows))
        mine = [row for row in rows if row["user"] == "t026_stat_b"]
        others = [row for row in rows if row["user"] == "t026_stat_a"]
        self.assertTrue(mine and others)
        # 自己的：代码和判题详情都在。别人的：结果看得见，代码和详情看不见。
        self.assertEqual(mine[0]["source"], "print('bbb')")
        self.assertTrue(mine[0]["detail"])
        self.assertTrue(all(row["result"] for row in others))
        self.assertTrue(all(row["source"] == "" and row["detail"] == {} for row in others))
        self.assertTrue(all(row["id"] and row["book_name"] and row["title"] for row in others))
        self.assertTrue(all(row["memory_kb"] is not None and row["time_ms"] is not None
                            and row["source_bytes"] > 0 for row in others))
        self.assertNotIn(b"print('aaa')", body)

        status, _, body = request(
            self.port, "GET", "/api/submissions?user=t026_stat_a&limit=500", cookie=second)
        self.assertEqual(status, 200)
        filtered = json.loads(body)
        self.assertEqual(filtered["scope_user"], "t026_stat_a")
        self.assertTrue(filtered["submissions"])
        self.assertTrue(all(row["user"] == "t026_stat_a" for row in filtered["submissions"]))
        self.assertTrue(all(row["source"] == "" and row["detail"] == {}
                            for row in filtered["submissions"]))

        status, _, body = request(self.port, "GET", query, cookie=self._admin_cookie())
        self.assertEqual(status, 200)
        by_user = {row["user"]: row for row in json.loads(body)["submissions"]}
        self.assertEqual(by_user["t026_stat_a"]["source"], "print('aaa')")
        self.assertEqual(by_user["t026_stat_b"]["source"], "print('bbb')")

    def test_submit_page_renders_without_placeholders(self):
        status, _, body = request(self.port, "GET", f"/{SUBMIT_BOOK}/{SUBMIT_PROBLEM}/submit/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8", errors="replace")
        self.assertIn(SUBMIT_PROBLEM, text)
        self.assertIn("我的提交记录", text)
        # T-010 起编辑器不再定高：整页 100dvh 不滚动，编辑器随视口伸缩，
        # 滚动只发生在 .pane-body 内。原来这里断言的是 `height:520px`——
        # 那正是本次要去掉的东西，所以断言跟着设计意图一起改。
        self.assertIn("100dvh", text)
        self.assertIn("pane-editor", text)
        self.assertNotIn("height:520px", text)
        self.assertIn("提交详情", text)
        self.assertIn('aria-label="复制代码"', text)
        self.assertIn("G++(", text)
        self.assertIn("Python3(", text)
        self.assertIn("PyPy3(", text)
        self.assertIn("submissionDetail", text)
        self.assertIn("if (r.ok) clearDraft()", text)

        self.assertIn('value="csharp">C# (.NET SDK 10)', text)
        self.assertIn('value="fsharp">F# (.NET SDK 10)', text)
        self.assertIn('value="vbnet">VB.NET (.NET SDK 10)', text)
        self.assertIn('value="swift">Swift(', text)
        self.assertIn('value="objc">Objective-C(', text)
        self.assertIn("workspace-layout", text)
        self.assertNotIn("Python ×10", text)
        for placeholder in ("__BOOK__", "__PROBLEM__"):
            self.assertNotIn(placeholder, text)      # 模板占位符必须已被替换

    def test_login_returns_to_submit_page_without_allowing_external_redirects(self):
        target = f"/{SUBMIT_BOOK}/{SUBMIT_PROBLEM}/"
        status, _, body = request(self.port, "GET", "/auth/login/?next=" + target)
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        self.assertIn(f'AFTER_LOGIN="{target}"', text)
        self.assertIn("location.href=AFTER_LOGIN", text)

        for unsafe in ("https%3A%2F%2Fevil.example%2F", "%2F%2Fevil.example%2F",
                       "%2F%5Cevil.example%2F"):
            status, _, body = request(self.port, "GET", "/auth/login/?next=" + unsafe)
            self.assertEqual(status, 200)
            text = body.decode("utf-8")
            self.assertIn('AFTER_LOGIN="/"', text)
            self.assertNotIn("evil.example", text)

    def test_login_next_cannot_close_the_inline_script(self):
        """`next` 落在登录页的内联 `<script>` 里，而 `json.dumps` 不转义 `<` 和 `/`。

        没有这道防线时，`?next=/x</script><script>…</script>` 会提前关掉脚本块，
        把攻击者的标签注入到**用户输入口令的那一页**上（站点经 Tailscale Funnel 公网可达）。
        两层各测一次：`safe_return_path` 先把带尖括号的值打回 `/`；即便有人绕过它
        直接把原值传给 `account_page`，`</` 转义也必须仍然拦住脚本块提前闭合。
        """
        payload = "/x</script><script>window.__pwned=1</script>"
        status, _, body = request(self.port, "GET", "/auth/login/?next=" + quote(payload, safe=""))
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        self.assertIn('AFTER_LOGIN="/"', text)
        self.assertNotIn("__pwned", text)

        sys.path.insert(0, str(ROOT))
        try:
            import server
        finally:
            sys.path.pop(0)
        self.assertEqual(server.safe_return_path(payload), "/")
        rendered = server.Handler.account_page(
            server.Handler.__new__(server.Handler), next_path=payload)
        self.assertIn("__pwned", rendered)  # 值仍在，只是不能再闭合脚本块
        opener = rendered.index("<script>const form=")
        self.assertNotIn("</script>", rendered[opener:rendered.index("AFTER_LOGIN=")])
        after = rendered[rendered.index("AFTER_LOGIN="):]
        self.assertLess(after.index("location.href=AFTER_LOGIN"), after.index("</script>"))

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能验证提交页草稿恢复")
    def test_unauthenticated_submit_draft_survives_login_navigation(self):
        status, _, body = request(self.port, "GET", f"/{SUBMIT_BOOK}/{SUBMIT_PROBLEM}/")
        self.assertEqual(status, 200)
        page = body.decode("utf-8")
        script = page[page.index("<script>") + 8: page.rindex("</script>")]
        core = script[script.index("const BOOK"):script.index("// ---- 面板拖拽")]
        harness = """
const values = new Map();
const sessionStorage = {
  setItem: (key, value) => values.set(key, value),
  getItem: key => values.has(key) ? values.get(key) : null,
  removeItem: key => values.delete(key),
};
const location = { pathname: '/pctbook/M01328/', search: '', hash: '' };
const src = { value: '' };
const form = { language: { value: 'python', options: [
  { value: 'python' }, { value: 'cpp' }
] } };
""" + core + """
src.value = 'print(\"draft survives\")';
form.language.value = 'cpp';
saveDraft();
src.value = '';
form.language.value = 'python';
const restored = restoreDraft();
const loginOk = LOGIN_URL === '/auth/login/?next=%2Fpctbook%2FM01328%2F';
const draftOk = src.value === 'print(\"draft survives\")' && form.language.value === 'cpp';
clearDraft();
process.exit(restored && loginOk && draftOk && values.size === 0 ? 0 : 1);
"""
        with tempfile.NamedTemporaryFile("w", suffix=".mjs", encoding="utf-8", delete=False) as handle:
            handle.write(harness)
            path = handle.name
        self.addCleanup(os.unlink, path)
        result = subprocess.run(["node", path], capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)

    def test_help_page_exposes_runtime_rules(self):
        status, _, body = request(self.port, "GET", "/help/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8", errors="replace")
        self.assertIn("Python ×10", text)
        self.assertIn("本站地址空间：768 MiB；C#/F#/VB.NET：1536 MiB", text)
        self.assertIn("文件数 × 4 秒", text)
        self.assertNotIn("内存限制仅对", text)
        self.assertIn("CS101 判题系统开发教学手册", text)
        self.assertIn("https://gmyhf.github.io/cs101.openjudge.cn/dev-handbook.html", text)
        self.assertIn("docs/%E7%94%A8%E6%88%B7%E6%89%8B%E5%86%8C.md", text)
        self.assertIn("docs/%E7%AE%A1%E7%90%86%E5%91%98%E6%89%8B%E5%86%8C.md", text)

    def test_history_page_links_results_to_error_details(self):
        status, _, body = request(self.port, "GET", "/history/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8", errors="replace")
        self.assertIn("const solutionPath = s.book && s.id", text)
        self.assertIn('<a class="verdict-link" href="${solutionPath}">', text)
        self.assertNotIn("result-message", text)

    def test_submissions_require_authentication(self):
        status, _, body = request(self.port, "GET", "/api/submissions")
        self.assertEqual(status, 401)
        self.assertIn(b"Unauthorized", body)

    def test_submission_history_records_book_language_and_detail(self):
        """历史记录要能回答「错在哪组数据」——只存 status 是答不了的。"""
        username = "t006_history"
        cookie = self.register_and_login(username, "T006-password")
        status, _, body = request(self.port, "POST", "/api/submit", {
            "book": SUBMIT_BOOK, "problem": SUBMIT_PROBLEM, "language": "python",
            "source": "print('wrong')",
        }, cookie=cookie)
        self.assertEqual(status, 200)
        verdict = json.loads(body)

        status, _, body = request(self.port, "GET", "/api/submissions", cookie=cookie)
        self.assertEqual(status, 200)
        entries = json.loads(body)["submissions"]
        self.assertTrue(entries)
        latest = entries[0]
        self.assertEqual(latest["user"], username)
        self.assertEqual(latest["problem"], SUBMIT_PROBLEM)
        self.assertEqual(latest["result"], "Wrong Answer")
        self.assertEqual(latest["book"], SUBMIT_BOOK)
        self.assertEqual(latest["language"], "python")
        self.assertEqual(latest["detail"]["case"], verdict["case"])
        self.assertEqual(latest["source"], "print('wrong')")
        self.assertTrue(latest["detail"]["expected_output"]["text"])
        self.assertGreaterEqual(latest["detail"]["time_ms"], 0)
        self.assertGreater(latest["detail"]["memory_kb"], 0)
        self.assertEqual(latest["detail"]["source_bytes"], len("print('wrong')".encode()))
        # 不能把版本号写死：这台机器是 3.12、别的机器可能是 3.9，
        # 写死就等于让闸门依赖运行环境（T-001 立的「闸门必须在全新克隆上成立」）。
        # 断言改成「形状对且与运行时一致」。
        from judge import language_version
        self.assertEqual(latest["detail"]["language_version"], language_version("python"))
        self.assertRegex(latest["detail"]["language_version"], r"^Python3\(\d+\.\d+\)$")
        other_entries = [entry for entry in entries if entry["user"] != username]
        if other_entries:
            self.assertTrue(all(entry["source"] == "" and entry["detail"] == {} for entry in other_entries))
        admin = self._admin_cookie()
        status, _, body = request(self.port, "GET", "/api/submissions", cookie=admin)
        self.assertEqual(status, 200)
        admin_latest = json.loads(body)["submissions"][0]
        self.assertEqual(admin_latest["user"], username)
        self.assertEqual(admin_latest["source"], "print('wrong')")

    def test_stats_are_all_computed_from_data(self):
        """站点统计里不能有写死的数。

        `/api/stats` 原来返回 `"accepted": 1284, "streak": 12` —— 两个凭空编的数字。
        当时没有页面调用它，所以没人看见；但假数字不会因为暂时没人看就变得无害，
        接上去的那天它就在对学生撒谎。`streak` 已删（没有任何数据能算出它）。
        """
        _, _, body = request(self.port, "GET", "/api/stats")
        stats = json.loads(body)
        self.assertNotIn("streak", stats)
        for key in ("submissions", "accepted", "solved_problems", "users", "online"):
            self.assertIn(key, stats)
            self.assertIsInstance(stats[key], int)

        # 提交一发错的，通过数不该动、提交数该 +1 —— 这两个数必须真的跟着数据走。
        cookie = self.register_and_login("t010_stats_user", "T010-password")
        before = json.loads(request(self.port, "GET", "/api/stats")[2])
        request(self.port, "POST", "/api/submit",
                {"book": SUBMIT_BOOK, "problem": SUBMIT_PROBLEM,
                 "language": "python", "source": "print('wrong')"}, cookie=cookie)
        after = json.loads(request(self.port, "GET", "/api/stats")[2])
        self.assertEqual(after["submissions"], before["submissions"] + 1)

        # 和库里的真实计数交叉核对。只断言「提交错解后通过数不变」是不够的 ——
        # 写死成 1284 时它也不变（我第一版就漏在这儿，变异自检才发现）。
        with sqlite3.connect(self.db_file.name) as db:
            real_submissions = db.execute("select count(*) from submissions").fetchone()[0]
            real_accepted = db.execute(
                "select count(*) from submissions where result = 'Accepted'").fetchone()[0]
            real_users = db.execute("select count(*) from users").fetchone()[0]
        self.assertEqual(after["submissions"], real_submissions)
        self.assertEqual(after["accepted"], real_accepted)
        self.assertEqual(after["users"], real_users)

    def test_online_count_follows_activity_not_login_history(self):
        """在线人数要有时效，且按人去重。

        会话表只在登出时才缩小，拿它的大小当在线数，会把「三天前登录过、浏览器一直
        没关」也算进去 —— 那不是在线，是从没登出。
        """
        import server
        cookie = self.register_and_login("t010_online_a", "T010-password")
        request(self.port, "GET", "/api/me", cookie=cookie)
        self.assertGreaterEqual(json.loads(request(self.port, "GET", "/api/stats")[2])["online"], 1)

        # 同一个人再开一个会话，人数不该翻倍
        first = json.loads(request(self.port, "GET", "/api/stats")[2])["online"]
        again = self.register_and_login("t010_online_a2", "T010-password")
        request(self.port, "GET", "/api/me", cookie=again)
        self.assertEqual(json.loads(request(self.port, "GET", "/api/stats")[2])["online"], first + 1)

    def test_online_count_expires_and_dedupes(self):
        """时间窗与去重逻辑直接对函数验。

        **不能借 HTTP 那条路验这个**：服务端跑在子进程里，测试进程里的
        `server.SESSION_SEEN` 始终是空的，`online_users()` 不管怎样都返回 0 ——
        那是个恒真断言。（我第一版就是这么写的。）
        """
        import server
        saved = (dict(server.SESSION_SEEN), set(server.TOKENS), dict(server.SESSION_USERS))
        try:
            server.SESSION_SEEN.clear(); server.TOKENS.clear(); server.SESSION_USERS.clear()
            now = 1_000_000.0
            for token, user in (("t1", "amy"), ("t2", "amy"), ("t3", "bob")):
                server.TOKENS.add(token); server.SESSION_USERS[token] = user
                server.SESSION_SEEN[token] = now
            # 三个会话、两个人 -> 2
            self.assertEqual(server.online_users(now), 2)
            # bob 的打点拨到窗外 -> 只剩 amy
            server.SESSION_SEEN["t3"] = now - server.ONLINE_WINDOW_SECONDS - 1
            self.assertEqual(server.online_users(now), 1)
            # 已登出的会话（不在 TOKENS 里）即使打点很新也不算
            server.SESSION_SEEN["t1"] = now; server.SESSION_SEEN["t2"] = now
            server.TOKENS.discard("t1"); server.TOKENS.discard("t2")
            self.assertEqual(server.online_users(now), 0)
            # 过期的打点要被清掉，字典不能无限长
            self.assertEqual(server.SESSION_SEEN, {})
        finally:
            server.SESSION_SEEN.clear(); server.SESSION_SEEN.update(saved[0])
            server.TOKENS.clear(); server.TOKENS.update(saved[1])
            server.SESSION_USERS.clear(); server.SESSION_USERS.update(saved[2])

    def _admin_cookie(self):
        status, headers, _ = request(self.port, "POST", "/api/login", {
            "username": "GMyhf", "password": "T001-admin-only",
        })
        self.assertEqual(status, 200)
        return headers["Set-Cookie"].split(";", 1)[0]

    def _set_reveal(self, cookie, enabled):
        status, _, body = request(self.port, "POST", "/api/settings",
                                  {"reveal_failing_input": enabled}, cookie=cookie)
        self.assertEqual(status, 200)
        return json.loads(body)["reveal_failing_input"]

    def test_reveal_switch_defaults_to_on(self):
        """全局默认是**开**（人拍板 2026-07-27）——但考试时段必须仍然一票否决。

        必须在**没有任何设置记录**的全新库上验，否则测的是上一个用例写进去的值：
        本类的用例按字母序执行，`test_failing_input_...` 排在前面并会把开关显式写成 off；
        若在共享库上读 `/api/settings`，读到的是那行记录，默认值这条分支根本走不到。

        两条一起断言才有意义：只钉「默认开」，等于把「考试时段一票否决」这条防线让出去；
        只钉「考试时段关」，又管不住默认值被人悄悄改回 off。
        """
        import server
        from datetime import datetime, timedelta
        with tempfile.TemporaryDirectory() as folder:
            fresh = Path(folder) / "fresh.db"
            saved = server.DB
            server.DB = fresh
            try:
                server.init_db()
                with sqlite3.connect(fresh) as db:
                    self.assertEqual(db.execute("select count(*) from settings").fetchone()[0], 0)
                self.assertIs(server.reveal_enabled(), True)
                self.assertIs(server.reveal_effective(SUBMIT_BOOK), True)

                # 考试时段内：无论全局默认是什么，都必须关。
                now = datetime.now()
                window = {"start": (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"),
                          "end": (now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"),
                          "note": "单元测试用"}
                server.set_setting(server.WINDOWS_KEY, json.dumps([window]))
                self.assertIsNotNone(server.active_window())
                self.assertIs(server.reveal_effective(SUBMIT_BOOK), False)
            finally:
                server.DB = saved

    def test_reveal_switch_rejects_non_admin(self):
        username = "t006_switch_student"
        cookie = self.register_and_login(username, "T006-password")
        _, _, before = request(self.port, "GET", "/api/settings")
        was = json.loads(before)["reveal_failing_input"]
        status, _, _ = request(self.port, "POST", "/api/settings",
                               {"reveal_failing_input": not was}, cookie=cookie)
        self.assertEqual(status, 403)
        _, _, after = request(self.port, "GET", "/api/settings")
        # 断言的是「非管理员改不动」，不是某个具体值 —— 默认值一改，写死的值就成了假断言。
        self.assertIs(json.loads(after)["reveal_failing_input"], was)

    def test_failing_input_snippet_follows_the_switch(self):
        """开关关着时片段不能出现在接口返回里——是服务端不下发，不是前端隐藏。"""
        admin = self._admin_cookie()
        self.addCleanup(self._set_reveal, admin, False)
        username = "t006_switch_user"
        cookie = self.register_and_login(username, "T006-password")
        payload = {"book": SUBMIT_BOOK, "problem": SUBMIT_PROBLEM,
                   "language": "python", "source": "print('wrong')"}

        self._set_reveal(admin, False)
        _, _, body = request(self.port, "POST", "/api/submit", payload, cookie=cookie)
        verdict = json.loads(body)
        self.assertNotIn("failing_input", verdict)
        self.assertTrue(verdict["expected_output"]["text"])

        self.assertIs(self._set_reveal(admin, True), True)
        _, _, body = request(self.port, "POST", "/api/submit", payload, cookie=cookie)
        verdict = json.loads(body)
        snippet = verdict.get("failing_input")
        self.assertIsNotNone(snippet)
        self.assertTrue(snippet["text"])
        # 输入仍受泄题开关控制，期望 .out 用于解释错误结果。
        self.assertEqual(set(snippet), {"text", "truncated", "total_lines", "total_chars"})

        self._set_reveal(admin, False)
        _, _, body = request(self.port, "POST", "/api/submit", payload, cookie=cookie)
        self.assertNotIn("failing_input", json.loads(body))

    def test_book_override_accepts_on_off_strings(self):
        """管理页下拉框发的是 "on"/"off" 字符串。

        `"off"` 是非空字符串，按真值判会被存成 `"on"`——即「选关变成开」，
        而且这条路径只有走 HTTP 才会经过（直接 `set_setting` 写的是已归一化的值）。
        """
        admin = self._admin_cookie()
        self.addCleanup(request, self.port, "POST", "/api/settings", {"books": {}}, admin)
        status, _, body = request(self.port, "POST", "/api/settings",
                                  {"books": {SUBMIT_BOOK: "off"}}, cookie=admin)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["books"].get(SUBMIT_BOOK), "off")

        status, _, body = request(self.port, "POST", "/api/settings",
                                  {"books": {SUBMIT_BOOK: "on"}}, cookie=admin)
        self.assertEqual(json.loads(body)["books"].get(SUBMIT_BOOK), "on")

        # 空值表示「跟随全局」，不该留在覆盖表里
        status, _, body = request(self.port, "POST", "/api/settings",
                                  {"books": {SUBMIT_BOOK: ""}}, cookie=admin)
        self.assertNotIn(SUBMIT_BOOK, json.loads(body)["books"])

    def test_reveal_policy_layers(self):
        """考试时段一票否决 → 题库覆盖 → 全局默认；坏时段必须 fail closed。"""
        import server
        from datetime import datetime
        with tempfile.TemporaryDirectory() as folder:
            saved, server.DB = server.DB, Path(folder) / "policy.db"
            try:
                server.init_db()
                now = datetime(2026, 7, 26, 10, 0)
                # 这条验的是**层次**，所以两个方向的全局默认都要走一遍；
                # 只验一个方向的话，默认值一改这条就会跟着倒（2026-07-27 改成 on 时就是这样）。
                server.set_setting(server.REVEAL_KEY, "off")
                self.assertFalse(server.reveal_effective("practice", now))

                server.set_setting(server.REVEAL_KEY, "on")
                self.assertTrue(server.reveal_effective("practice", now))

                server.set_setting(server.BOOKS_KEY, json.dumps({"practice": "off"}))
                self.assertFalse(server.reveal_effective("practice", now))     # 题库覆盖全局
                self.assertTrue(server.reveal_effective("dsapre", now))        # 未覆盖的跟随全局

                server.set_setting(server.WINDOWS_KEY, json.dumps(
                    [{"start": "2026-07-26T09:00", "end": "2026-07-26T11:00", "note": "期末考"}]))
                self.assertFalse(server.reveal_effective("dsapre", now))       # 时段内一票否决
                self.assertTrue(server.reveal_effective("dsapre", datetime(2026, 7, 26, 12, 0)))

                # 坏配置宁可误关：若按「不命中」处理，一条手改坏的时段会静默失去考试保护
                server.set_setting(server.WINDOWS_KEY, json.dumps([{"start": "x", "end": "y"}]))
                self.assertFalse(server.reveal_effective("dsapre", now))
                self.assertTrue(server.active_window(now)["malformed"])
            finally:
                server.DB = saved

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能真跑页面里的高亮代码")
    def test_submit_page_highlighter_runs(self):
        """在 node 里真跑一遍页面发出的高亮函数。

        光看 `--check` 语法是不够的：高亮器的关键字正则里有 `\\b`，
        这个页面还是 `server.py` 里的字符串常量时，少一个 `r` 前缀就会被 Python
        吃成退格符、正则**静默失效**——页面照样能加载、语法照样合法，只是高亮不对。
        搬进 `submit.html` 之后没有 Python 转义这一层了，但「只有真跑才看得出来」
        对正则本身依然成立。
        """
        import server
        page = server.submit_page_template()
        script = page[page.index("<script>") + 8: page.rindex("</script>")]
        core = script[script.index("const PY_KW"): script.index("function paintEditor")]
        harness = (
            'const esc = s => String(s).replace(/[&<>"]/g,'
            ' c => ({"&":"&amp;","<":"&lt;",">":"&gt;",\'"\':"&quot;"}[c]));\n'
            + core + "\n"
            'const out = highlight("def f(): # c\\n  return \'a\' + 1", "python");\n'
            'const checks = ["t-kw", "t-com", "t-str", "t-num"].every(c => out.includes(\'class="\' + c + \'"\'));\n'
            'const boundary = !highlight("classic = 1", "python").includes(\'class="t-kw"\');\n'
            'const escaped = !highlight("x = \'<b>\'", "python").includes("<b>");\n'
            # 括号匹配必须跳过字符串/注释里的括号；自动缩进要沿用本行缩进并在 : / { 后加一级
            'const pair = JSON.stringify(bracketMatch("a[b(c)]", 1, "python")) === "[1,6]";\n'
            # 这个用例必须能区分守卫的有无：串里的 "(" 若不跳过，会跟后面真实的 ")" 错配成 [5,12]
            'const skip = bracketMatch(\'x = "(" + f()\', 5, "python") === null;\n'
            'const marks = (highlight("f(x)", "python", [1, 3]).match(/t-match/g) || []).length === 2;\n'
            'const ind = indentFor("    if x:", 9, "python") === "        "\n'
            '         && indentFor("  if (x) {", 10, "cpp") === "      ";\n'
            # 括号补全：行尾补全、右括号跳过、退格删空对、右侧是字母则不插手
            'const p1 = JSON.stringify(pairAction("f", 1, 1, "(")) === \'{"from":1,"to":1,"insert":"()","caret":2}\';\n'
            'const p2 = pairAction("f()", 2, 2, ")").caret === 3;\n'
            'const p3 = pairAction("f()", 2, 2, "Backspace").insert === "";\n'
            'const p4 = pairAction("foo", 1, 1, "(") === null;\n'
            'process.exit(checks && boundary && escaped && pair && skip && marks && ind'
            ' && p1 && p2 && p3 && p4 ? 0 : 1);\n')
        with tempfile.NamedTemporaryFile("w", suffix=".mjs", encoding="utf-8", delete=False) as handle:
            handle.write(harness)
            path = handle.name
        self.addCleanup(os.unlink, path)
        result = subprocess.run(["node", path], capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0,
                         "高亮未按预期工作（关键字/注释/字符串/数字、词边界、HTML 转义）："
                         + (result.stderr or result.stdout)[:400])

    def test_submit_page_offers_pypy3(self):
        """判题器 2026-07-26 起支持 PyPy3（人拍板），提交页要给得出这个选项。

        2026-07-26 修：语言选项后来改成渲染时注入（模板里只剩 `__LANGUAGE_OPTIONS__`），
        原来断言模板字面量含 `value="pypy3"` 就永远失败了 —— 而功能其实一直好好的。
        断言改成**请求真实页面**，这样以后无论模板怎么改都盯得住同一件事。
        """
        status, _, body = request(self.port, "GET", "/practice/04103/submit/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8", errors="replace")
        self.assertIn('value="pypy3"', text)
        self.assertIn('value="python"', text)
        self.assertNotIn("__LANGUAGE_OPTIONS__", text)      # 占位符必须被替换掉

    def test_submit_history_opens_selected_submission_in_the_right_panel(self):
        import server
        page = server.submit_page_template()
        self.assertIn('id="historyDetail"', page)
        self.assertIn("pane-col.history-view", page)
        self.assertIn("function submissionDetail(row)", page)
        self.assertIn("highlight(row.source, row.language)", page)
        self.assertIn("copySelectedSubmission", page)
        self.assertIn("source-copy-tip", page)
        self.assertIn("show-tip", page)
        self.assertIn("data-submission-id", page)
        # 他人的 submission 仍由 API 抹去 source/detail；前端只说明权限边界，不能绕过。
        self.assertIn("仅对提交者和管理员可见", page)

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能真跑页面里的编辑器代码")
    def test_editor_treats_pypy3_as_python(self):
        """PyPy3 是 Python 语法：高亮表和自动缩进都必须走 python 那套。

        这条防的是「加了下拉选项但编辑器不认」——`SPECS[lang]` 取不到就回退到 python，
        看着像是对的；真正会露馅的是 `indentFor`，它写的是 `lang === "python"`，
        漏掉 pypy3 就会按 C 系规则去看行尾的 `{`，冒号后不再缩进。
        """
        import server
        page = server.submit_page_template()
        script = page[page.index("<script>") + 8: page.rindex("</script>")]
        core = script[script.index("const PY_KW"): script.index("function paintEditor")]
        harness = (
            'const esc = s => String(s).replace(/[&<>"]/g,'
            ' c => ({"&":"&amp;","<":"&lt;",">":"&gt;",\'"\':"&quot;"}[c]));\n'
            + core + "\n"
            # 高亮：pypy3 必须拿到 python 的规则表，而不是靠回退撞对
            'const specOK = SPECS.pypy3 === SPECS.python;\n'
            'const kw = highlight("def f(): pass", "pypy3").includes(\'class="t-kw"\');\n'
            # 缩进：冒号后要多缩一级；漏掉 pypy3 的话这里只会返回原缩进
            'const ind = indentFor("    if x:", 9, "pypy3") === "        ";\n'
            # 反面：C 系的花括号规则不该套到 pypy3 上
            'const notC = indentFor("  if (x) {", 10, "pypy3") === "  ";\n'
            'process.exit(specOK && kw && ind && notC ? 0 : 1);\n')
        with tempfile.NamedTemporaryFile("w", suffix=".mjs", encoding="utf-8", delete=False) as handle:
            handle.write(harness)
            path = handle.name
        self.addCleanup(os.unlink, path)
        result = subprocess.run(["node", path], capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0,
                         "编辑器没把 pypy3 当成 Python 处理："
                         + (result.stderr or result.stdout)[:400])

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能真跑题面 Markdown 转换")
    def test_statement_markdown_copies_rich_and_traditional_content(self):
        """31183 富文本和 05443 传统 dt/dd 都必须能复制，且标题取真实的 h1。"""
        import server
        page = server.submit_page_template()
        script = page[page.index("<script>") + 8: page.rindex("</script>")]
        core = script[script.index("function markdownInline"):script.index("copyStatement.addEventListener")]
        harness = r'''
const Node = {TEXT_NODE: 3, ELEMENT_NODE: 1};
const text = value => ({nodeType: Node.TEXT_NODE, nodeValue: value});
function element(tag, children = [], ownText = null) {
  const node = {
    nodeType: Node.ELEMENT_NODE,
    tagName: tag.toUpperCase(),
    childNodes: children,
    children: children.filter(child => child.nodeType === Node.ELEMENT_NODE),
    getAttribute: () => null
  };
  Object.defineProperty(node, 'innerText', {get: () => ownText === null
    ? children.map(child => child.nodeValue || child.innerText || '').join('') : ownText});
  return node;
}
const rich = element('div', [
  element('style', [text('body { display:none }')]),
  element('h2', [text('描述')]),
  element('p', [text('正确读取'), element('strong', [text('标准输入')])]),
  element('ul', [element('li', [text('模式一')]), element('li', [text('模式二')])]),
  element('pre', [], 'print(input())')
]);
const content = element('dl', [rich]);
content.querySelector = selector => selector === '.markdown-body' ? rich : null;
const title = element('h1', [], '31183:一道题搞懂输入');
const params = element('dl');
const root = {querySelector: selector => ({
  'h1': title, '.problem-params': params, '.problem-content': content
})[selector] || null};
let currentRoot = root;
const document = {querySelector: selector => selector === '.statement-panel' ? currentRoot : null};
const richOut = statementMarkdown();
const richExpected = ['# 31183:一道题搞懂输入', '## 描述', '正确读取**标准输入**',
                      '- 模式一', '- 模式二', '```', 'print(input())'];

const traditionalTitle = element('h1', [], '05443:兔子与樱花');
const traditionalParams = element('dl', [
  element('dt', [], '总时间限制:'), element('dd', [], '1000ms')
]);
const traditionalContent = element('dl', [
  element('dt', [], '输入'), element('dd', [text('第一部分有P+1行（P<30）')]),
  element('dt', [], '样例输入'), element('dd', [element('pre', [], '6\nGinza')])
]);
traditionalContent.querySelector = () => null;
currentRoot = {querySelector: selector => ({
  'h1': traditionalTitle, '.problem-params': traditionalParams,
  '.problem-content': traditionalContent
})[selector] || null};
const traditionalOut = statementMarkdown();
const traditionalExpected = ['# 05443:兔子与樱花', '**总时间限制:** 1000ms',
  '## 输入', '第一部分有P+1行（P<30）', '## 样例输入', '```', '6\nGinza'];
process.exit(richExpected.every(value => richOut.includes(value))
  && !richOut.includes('display:none')
  && traditionalExpected.every(value => traditionalOut.includes(value)) ? 0 : 1);
'''
        with tempfile.NamedTemporaryFile("w", suffix=".mjs", encoding="utf-8", delete=False) as handle:
            handle.write(core + "\n" + harness)
            path = handle.name
        self.addCleanup(os.unlink, path)
        result = subprocess.run(["node", path], capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, (result.stderr or result.stdout)[:400])

        status, _, body = request(self.port, "GET", "/practice/31183/")
        self.assertEqual(status, 200)
        served = body.decode("utf-8", errors="replace")
        self.assertIn("root.querySelector('h1')", served)
        self.assertIn("content.querySelector('.markdown-body')", served)
        self.assertIn("sections.push(markdownBlock(rich))", served)

    def test_history_page_and_limit(self):
        status, _, body = request(self.port, "GET", "/history/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8", errors="replace")
        self.assertIn("提交记录", text)
        self.assertIn("/api/submissions", text)
        self.assertIn("['题库名', '题目', '结果', '内存', '时间', '代码长度', '语言', '提交时间']", text)
        self.assertIn('params.set("user", queryUser)', text)
        self.assertIn('/solution/${encodeURIComponent(s.id)}/', text)
        self.assertIn("${esc(s.problem)}:${esc(titleOf(s))}", text)

        username = "t006_hist_page"
        cookie = self.register_and_login(username, "T006-password")
        for source in ("print(1)", "print(2)", "print(3)"):
            request(self.port, "POST", "/api/submit", {
                "book": SUBMIT_BOOK, "problem": SUBMIT_PROBLEM,
                "language": "python", "source": source,
            }, cookie=cookie)

        def count(query):
            _, _, raw = request(self.port, "GET", "/api/submissions" + query, cookie=cookie)
            return len(json.loads(raw)["submissions"])

        total = count("")
        self.assertGreaterEqual(total, 3)
        mine_status, _, mine_raw = request(self.port, "GET", "/api/submissions?mine=1", cookie=cookie)
        self.assertEqual(mine_status, 200)
        mine_entries = json.loads(mine_raw)["submissions"]
        self.assertGreaterEqual(len(mine_entries), 3)
        self.assertTrue(all(entry["user"] == username for entry in mine_entries))
        self.assertEqual(count("?limit=2"), 2)
        self.assertEqual(count("?limit=abc"), total)      # 非法值回落默认，不是 500
        self.assertEqual(count("?limit=99999"), total)    # 夹到上界，不是拒绝

    def test_submit_page_embeds_sample_io(self):
        """样例由服务端解析后注入，前端不刮 DOM。"""
        status, _, body = request(self.port, "GET", f"/{SUBMIT_BOOK}/{SUBMIT_PROBLEM}/submit/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8", errors="replace")
        self.assertNotIn("__SAMPLE_JSON__", text)
        self.assertIn('<p class="function-hint" hidden>', text)
        payload = json.loads(re.search(r"const SAMPLES = (\{.*?\});", text).group(1))
        self.assertIn("input", payload)
        self.assertIn("output", payload)
        self.assertTrue(payload["output"].strip(), "样例输出不该是空的")
        self.assertNotIn("<pre>", payload["input"])     # 标签要剥干净

    def test_renumbered_dormitory_links_redirect_to_31270(self):
        for suffix in ("", "submit/"):
            with self.subTest(suffix=suffix):
                status, headers, _ = request(self.port, "GET", "/practice/31419/" + suffix + "?from=old")
                self.assertEqual(status, 301)
                self.assertEqual(headers["Location"], "/practice/31270/" + suffix + "?from=old")
                status, _, body = request(self.port, "GET", headers["Location"])
                self.assertEqual(status, 200)
                self.assertIn("31270:宿舍熄灯", body.decode())

    def test_two_sum_31428_exposes_only_public_samples(self):
        status, _, body = request(self.port, "GET", "/practice/31428/submit/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        payload = json.loads(re.search(r"const SAMPLES = (\{.*?\});", text).group(1))
        expected = json.loads((ROOT / "data/openjudge/tests/30000-/31428_GMyhf/samples.json").read_text())
        self.assertEqual(payload["cases"], expected)
        self.assertEqual(payload["judge_mode"], "preset_code")
        self.assertIn("本题只需提交题面约定的函数实现", text)
        self.assertNotIn('<p class="function-hint" hidden>', text)
        self.assertNotIn("__FUNCTION_HINT_HIDDEN__", text)
        language_select = re.search(r'<select name="language"[^>]*>(.*?)</select>', text, re.S).group(1)
        self.assertEqual(re.findall(r'<option value="([^"]+)"', language_select), ["python", "pypy3", "cpp"])
        self.assertLess(len(json.dumps(payload)), 1024)
        status, _, body = request(self.port, "GET", "/api/catalog")
        self.assertEqual(status, 200)
        item = next(row for row in json.loads(body)["problems"]
                    if row["book"] == "practice" and row["id"] == "31428")
        self.assertTrue({"code_prefix", "code_suffix", "test_cases"}.isdisjoint(item))
        self.assertEqual(item["test_count"], 1)

    def test_special_judge_and_interactive_problems_are_judged_on_the_real_catalog(self):
        """2026-09-17：答案不唯一的题走 checker、交互题走 interactor、29986 走预设代码。"""
        def samples(path):
            status, _, body = request(self.port, "GET", path)
            self.assertEqual(status, 200)
            return json.loads(re.search(r"const SAMPLES = (\{.*?\});", body.decode("utf-8")).group(1))

        # 交互题：输入框里是交互器读的隐藏数据（第 0 组），不是题面上评测方的回应
        interactive = samples("/codeforces/2209C/submit/")
        self.assertEqual(interactive["judge_mode"], "interactive")
        hidden = (ROOT / "data/openjudge/tests/codeforces/2209C_made/data/0.in").read_text(encoding="utf-8")
        self.assertEqual(interactive["input"], hidden)
        self.assertEqual(samples("/practice/03151/submit/")["judge_mode"], "checker")
        self.assertEqual(samples("/codeforces/1868A/submit/")["judge_mode"], "checker")

        # 判题器内部路径不下发
        status, _, body = request(self.port, "GET", "/api/catalog")
        rows = {(row["book"], row["id"]): row for row in json.loads(body)["problems"]}
        for key in (("practice", "03151"), ("codeforces", "2209C"), ("practice", "29986")):
            self.assertTrue({"checker", "interactor", "code_prefix", "test_cases"}.isdisjoint(rows[key]), key)

        # 另一条同样最短、但与参考答案不同的倒水序列必须 Accepted —— 精确比对做不到这一点
        pots = """from collections import deque
A, B, C = map(int, input().split())
prev = {(0, 0): None}; queue = deque([(0, 0)]); goal = None
while queue:
    a, b = queue.popleft()
    if C in (a, b):
        goal = (a, b); break
    for name, state in (("POUR(2,1)", (min(A, a + b), b - (min(A, a + b) - a))),
                        ("POUR(1,2)", (a - (min(B, a + b) - b), min(B, a + b))),
                        ("DROP(2)", (a, 0)), ("DROP(1)", (0, b)), ("FILL(2)", (a, B)), ("FILL(1)", (A, b))):
        if state not in prev:
            prev[state] = ((a, b), name); queue.append(state)
if goal is None:
    print("impossible")
else:
    ops = []
    while prev[goal]:
        goal, name = prev[goal]; ops.append(name)
    print(len(ops)); print("\\n".join(reversed(ops)))
"""
        self.assertEqual(judge("practice", "03151", "python", pots)["status"], "Accepted")
        wrong = judge("practice", "03151", "python", "print('impossible')\n")
        self.assertEqual(wrong["status"], "Wrong Answer")
        self.assertTrue(wrong["message"])                         # checker 的一句话随 WA 下发

        reference = (ROOT / "data/openjudge/tests/codeforces/2209C_made/samplecode.py").read_text(encoding="utf-8")
        self.assertEqual(judge("codeforces", "2209C", "python", reference)["status"], "Accepted")
        guess = "t = int(input())\nfor _ in range(t):\n    n = int(input())\n    print('!', 2 * n, flush=True)\n"
        self.assertEqual(judge("codeforces", "2209C", "python", guess)["status"], "Wrong Answer")

        preset = (ROOT / "data/openjudge/tests/20000-29982/29986_made/samplecode.py").read_text(encoding="utf-8")
        self.assertEqual(judge("practice", "29986", "python", preset)["status"], "Accepted")
        self.assertEqual(judge("practice", "29986", "cpp", "int main(){}")["status"], "Language Unavailable")

    def test_submit_page_splits_annotated_multi_samples(self):
        """T27237 这类题面：样例 1 的输入和输出一起塞在「样例输入」里，样例 2 整组在「样例输出」里。"""
        status, _, body = request(self.port, "GET", "/pctbook/T27237/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8", errors="replace")
        payload = json.loads(re.search(r"const SAMPLES = (\{.*?\});", text).group(1))
        self.assertEqual(len(payload["cases"]), 2, payload)
        self.assertEqual(payload["cases"][0], {"input": "1 6\n0 0", "output": "5\nHHHOO"})
        self.assertEqual(payload["cases"][1], {"input": "2 4\n0 0", "output": "4\nHHOO"})
        self.assertEqual(payload["input"], "1 6\n0 0")      # 默认给第一组
        # 分隔行和 # 讲解都不该留在样例里
        self.assertNotIn("sample", payload["input"].lower())
        self.assertNotIn("#", payload["cases"][0]["output"])

    def test_submit_page_splits_chinese_multi_samples(self):
        """28127 的 `样例输入1`/`样例输出1` 标题不能作为 stdin 传给程序。"""
        status, _, body = request(self.port, "GET", "/practice/28127/submit/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8", errors="replace")
        payload = json.loads(re.search(r"const SAMPLES = (\{.*?\});", text).group(1))
        self.assertEqual(len(payload["cases"]), 3, payload)
        self.assertEqual(payload["cases"][0]["input"].splitlines()[0], "9")
        self.assertEqual(payload["cases"][1]["input"].splitlines()[0], "31")
        self.assertEqual(payload["cases"][2]["input"].splitlines()[0], "14")
        self.assertTrue(payload["cases"][0]["output"].startswith("1 Peking University 2 3"))
        self.assertNotIn("样例输入", payload["input"])
        self.assertNotIn("样例输出", payload["cases"][0]["output"])

    def test_submit_page_extracts_samples_embedded_in_description(self):
        """外层写“见描述”时，运行样例必须提取描述区里的真实代码块。"""
        status, _, body = request(self.port, "GET", "/practice/31184/submit/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8", errors="replace")
        payload = json.loads(re.search(r"const SAMPLES = (\{.*?\});", text).group(1))
        self.assertEqual(len(payload["cases"]), 9, payload)
        self.assertEqual(payload["input"], "1\n-123")
        self.assertEqual(payload["cases"][4], {
            "input": "5\n4\n10 20 30 40",
            "output": "10#20#30#40#",
        })
        self.assertNotEqual(payload["input"], "见描述")

        status, _, body = request(self.port, "GET", "/practice/31185/submit/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8", errors="replace")
        payload = json.loads(re.search(r"const SAMPLES = (\{.*?\});", text).group(1))
        self.assertEqual(len(payload["cases"]), 12, payload)
        self.assertEqual(payload["cases"][0]["input"], "1 1\n6\n4 1 7 -2 4 10")
        self.assertEqual(payload["cases"][0]["output"], "-2 1 4 4 7 10\n10 -2")

    def test_static_sample_parser_handles_the_variants_found_in_the_library(self):
        """分隔行的写法在题库里散得很开，这些都是从 1849 个页面里实际扫出来的形状。"""
        import server

        def one(text):
            return server.parse_sample_sections(text)

        # 编号在关键词后 + 全角冒号
        self.assertEqual(one("Sample Input1：\n1\nSample Output1：\n2"),
                         [{"input": "1", "output": "2"}])
        # 编号在关键词前 + 无冒号
        self.assertEqual(one("Sample1 Input\n1\nSample1 Output\n2"),
                         [{"input": "1", "output": "2"}])
        # 上游把 Input 打成了 Iutput（routine__16530）
        self.assertEqual(one("Sample Iutput2:\n7\nSample Output2:\n8"),
                         [{"input": "7", "output": "8"}])
        # 罗马数字编号（practice__20163）
        self.assertEqual(one("Sample Input II:\na\nSample Output II:\nb"),
                         [{"input": "a", "output": "b"}])
        # 编号与关键词拆成两行（practice__20125）
        self.assertEqual(one("Sample1\ninput：\n2\noutput:\n101"),
                         [{"input": "2", "output": "101"}])
        # 输出段的 # 讲解要截断，且讲解常常续到不带 # 的下一行（pctbook__M16531）
        self.assertEqual(one("sample1 in:\n1\nsample1 out:\n6 0\n#讲解\n续行也是讲解"),
                         [{"input": "1", "output": "6 0"}])
        # 但输入段的 # 是真数据，不能动（practice__19949 的 ###John###）
        self.assertEqual(one("Sample1 Input:\n###John### .\nSample1 Output:\n2"),
                         [{"input": "###John### .", "output": "2"}])
        # 中文标记是 28127 等题的实际写法
        self.assertEqual(one("样例输入1\n1\n样例输出1\n2\n样例输入2：\n3\n样例输出2：\n4"),
                         [{"input": "1", "output": "2"}, {"input": "3", "output": "4"}])
        # 没有标记就交回空列表，由调用方回落到「输入 dd / 输出 dd」的老行为
        self.assertEqual(one("1 6\n0 0"), [])

    def test_sample_parser_can_be_asked_not_to_truncate(self):
        """守门检查要验的是「输出段首行会不会是 #」，必须看得到截断前的样子。

        截断会把这种输出削成空串。`tools/full_sweep.py` 的检查一旦拿截断后的结果去验，
        就永远看不见自己要防的那件事 —— 一个永远不会红的检查，等于没有检查。
        """
        import server
        grid = "sample1 in:\n3\nsample1 out:\n#####\n#...#"
        # 默认截断：输出被削空，首行是空的，守门检查看不到任何异常
        self.assertEqual(server.parse_sample_sections(grid)[0]["output"], "")
        # 关掉截断：原样保留，守门检查才能发现首行是 #
        raw = server.parse_sample_sections(grid, truncate_explanations=False)
        self.assertEqual(raw[0]["output"], "#####\n#...#")

    def test_run_endpoint_requires_authentication(self):
        status, _, _ = request(self.port, "POST", "/api/run", {
            "book": SUBMIT_BOOK, "problem": SUBMIT_PROBLEM,
            "language": "python", "source": "print(1)", "stdin": "",
        })
        self.assertEqual(status, 401)

    def test_run_endpoint_executes_without_recording_a_submission(self):
        """「运行样例」不该进 submissions 表，否则会污染判题记录与统计。"""
        cookie = self.register_and_login("t010_runner", "T010-password")

        def submission_count():
            _, _, raw = request(self.port, "GET", "/api/submissions?mine=1", cookie=cookie)
            return len(json.loads(raw)["submissions"])

        before = submission_count()
        status, _, raw = request(self.port, "POST", "/api/run", {
            "book": SUBMIT_BOOK, "problem": SUBMIT_PROBLEM, "language": "python",
            "source": "print(int(input()) * 2)", "stdin": "21\n",
        }, cookie=cookie)
        self.assertEqual(status, 200)
        result = json.loads(raw)
        self.assertEqual(result["status"], "OK", result)
        self.assertEqual(result["stdout"].strip(), "42")
        self.assertEqual(submission_count(), before, "运行样例不该产生提交记录")

    def test_run_endpoint_reports_runtime_error_without_crashing(self):
        cookie = self.register_and_login("t010_runner_err", "T010-password")
        status, _, raw = request(self.port, "POST", "/api/run", {
            "book": SUBMIT_BOOK, "problem": SUBMIT_PROBLEM, "language": "python",
            "source": "raise SystemExit(3)", "stdin": "",
        }, cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["status"], "Runtime Error")

    def test_run_endpoint_rejects_unknown_problem(self):
        cookie = self.register_and_login("t010_unknown_run", "T010-password")
        status, _, raw = request(self.port, "POST", "/api/run", {
            "book": SUBMIT_BOOK, "problem": "NOT-IN-CATALOG", "language": "python",
            "source": "print('should not execute')", "stdin": "",
        }, cookie=cookie)
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(raw)["status"], "Problem Not Found")

    def test_run_endpoint_enforces_a_per_user_quota(self):
        """互斥只挡「同时」，挡不住「一直」：一个登录用户可以串行地无限次跑任意代码。

        用不存在的题号把额度耗完 —— 配额在题号校验之前记账，所以这 30 次不会真的
        执行代码，测试跑得快；随后对**合法**题号也必须被挡下，才说明限的是运行本身。
        """
        import server
        cookie = self.register_and_login("t013_quota", "T013-password")
        bogus = {"book": SUBMIT_BOOK, "problem": "NOT-IN-CATALOG", "language": "python",
                 "source": "print(1)", "stdin": ""}
        codes = [request(self.port, "POST", "/api/run", bogus, cookie=cookie)[0]
                 for _ in range(server.RUN_QUOTA_MAX)]
        self.assertEqual(set(codes), {404}, "额度用完之前应当只是题号不存在")

        status, _, raw = request(self.port, "POST", "/api/run", {
            "book": SUBMIT_BOOK, "problem": SUBMIT_PROBLEM, "language": "python",
            "source": "print(1)", "stdin": "",
        }, cookie=cookie)
        self.assertEqual(status, 429)
        payload = json.loads(raw)
        self.assertEqual(payload["status"], "Rate Limited")
        self.assertGreater(payload["retry_after"], 0)

        # 配额是按用户算的：另一个人不受影响
        other = self.register_and_login("t013_quota_other", "T013-password")
        status, _, _ = request(self.port, "POST", "/api/run", {
            "book": SUBMIT_BOOK, "problem": SUBMIT_PROBLEM, "language": "python",
            "source": "print(1)", "stdin": "",
        }, cookie=other)
        self.assertEqual(status, 200)

    def test_run_quota_window_actually_expires(self):
        """滑动窗口必须真的滑动 —— 不清旧记录的话，用满一次就被永久挡住。

        上一条测不到这件事（它跑不了 5 分钟），所以直接对纯函数验，
        临时把窗口缩到 1 秒。变异自检里「窗口永不过期」正是靠这条才会红。
        """
        import server
        original = server.RUN_QUOTA_WINDOW_SECONDS
        server.QUOTA_HISTORY.clear()
        server.RUN_QUOTA_WINDOW_SECONDS = 1
        try:
            for _ in range(server.RUN_QUOTA_MAX):
                self.assertEqual(server.quota_retry_after("run", "window_user", 1, server.RUN_QUOTA_MAX), 0)
            self.assertGreater(server.quota_retry_after("run", "window_user", 1, server.RUN_QUOTA_MAX), 0, "额度应已用尽")
            time.sleep(1.2)
            self.assertEqual(server.quota_retry_after("run", "window_user", 1, server.RUN_QUOTA_MAX), 0,
                             "窗口过去之后额度必须恢复")
        finally:
            server.RUN_QUOTA_WINDOW_SECONDS = original
            server.QUOTA_HISTORY.clear()

    def test_submit_endpoint_enforces_a_per_user_quota(self):
        """提交也要有配额：互斥只挡「同时」，一个人串行刷提交照样能把判题机占满。

        额度比运行样例更紧（提交要跑完全部测试点、最长 300 秒，还会入库）。
        为了不真的判 20 次，先把窗口和额度临时调小 —— 改的是服务端进程里的模块常量，
        所以这里直接对纯函数验额度语义，再用一次真实请求确认端点确实接了这个闸。
        """
        import server
        server.QUOTA_HISTORY.clear()
        try:
            for _ in range(server.SUBMIT_QUOTA_MAX):
                self.assertEqual(server.quota_retry_after(
                    "submit", "quota_user", server.SUBMIT_QUOTA_WINDOW_SECONDS,
                    server.SUBMIT_QUOTA_MAX), 0)
            self.assertGreater(server.quota_retry_after(
                "submit", "quota_user", server.SUBMIT_QUOTA_WINDOW_SECONDS,
                server.SUBMIT_QUOTA_MAX), 0, "提交额度用尽后必须开始拒绝")
            # run 与 submit 是两个独立的桶，不该互相消耗。
            # 要把整整一份 run 额度用满才验得出来：只试一次的话，共用一个桶时
            # 剩余空间仍然够那一次，测试照样绿 —— 变异自检就是这么发现这条太松的。
            for attempt in range(server.RUN_QUOTA_MAX):
                self.assertEqual(server.quota_retry_after(
                    "run", "quota_user", server.RUN_QUOTA_WINDOW_SECONDS,
                    server.RUN_QUOTA_MAX), 0,
                    f"运行样例的额度不该被提交吃掉（第 {attempt + 1} 次就被挡了）")
        finally:
            server.QUOTA_HISTORY.clear()

        # 端点真的接上了这个闸：额度耗尽后连合法提交也被挡下
        cookie = self.register_and_login("t014_submit_quota", "T014-password")
        codes = []
        for _ in range(server.SUBMIT_QUOTA_MAX + 1):
            status, _, raw = request(self.port, "POST", "/api/submit", {
                "book": SUBMIT_BOOK, "problem": "NOT-IN-CATALOG",
                "language": "python", "source": "print(1)",
            }, cookie=cookie)
            codes.append(status)
            if status == 429:
                self.assertEqual(json.loads(raw)["status"], "Rate Limited")
                break
        self.assertIn(429, codes, f"提交应在第 {server.SUBMIT_QUOTA_MAX + 1} 次被挡下，实际 {codes}")

    def test_admin_can_change_quotas_without_a_restart(self):
        """额度是拍的，撞上它的时刻（考试当天）恰恰最不能重启 —— 所以必须能在线改。"""
        admin = self._admin_cookie()
        status, _, raw = request(self.port, "GET", "/api/settings")
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertIn("quotas", payload)
        self.assertIn("quota_defaults", payload)
        original = payload["quotas"]

        try:
            status, _, raw = request(self.port, "POST", "/api/settings", {
                "quotas": {"submit": {"limit": 3, "window": 600}},
            }, cookie=admin)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(raw)["quotas"]["submit"], {"limit": 3, "window": 600})

            cookie = self.register_and_login("t015_conf_quota", "T015-password")
            codes = [request(self.port, "POST", "/api/submit", {
                "book": SUBMIT_BOOK, "problem": "NOT-IN-CATALOG",
                "language": "python", "source": "print(1)",
            }, cookie=cookie)[0] for _ in range(4)]
            self.assertEqual(codes[-1], 429, f"改小额度后第 4 次应被挡下，实际 {codes}")

            # 0 表示不限：考试当天要能一键放开
            status, _, _ = request(self.port, "POST", "/api/settings", {
                "quotas": {"submit": {"limit": 0, "window": 600}},
            }, cookie=admin)
            self.assertEqual(status, 200)
            status, _, raw = request(self.port, "POST", "/api/submit", {
                "book": SUBMIT_BOOK, "problem": "NOT-IN-CATALOG",
                "language": "python", "source": "print(1)",
            }, cookie=cookie)
            # /api/submit 对未知题号是 200 + status="Problem Not Found"（只有 /api/run 才是 404）
            self.assertEqual(status, 200, "额度填 0 之后不该再被限频")
            self.assertEqual(json.loads(raw)["status"], "Problem Not Found")

            # 坏值要被拒绝，而不是悄悄存进去
            for bad in ({"limit": -1, "window": 600}, {"limit": 5, "window": 1},
                        {"limit": "abc", "window": 600}):
                status, _, _ = request(self.port, "POST", "/api/settings",
                                       {"quotas": {"submit": bad}}, cookie=admin)
                self.assertEqual(status, 400, bad)
        finally:
            request(self.port, "POST", "/api/settings", {"quotas": original}, cookie=admin)

    def test_quota_changes_require_admin(self):
        cookie = self.register_and_login("t015_not_admin", "T015-password")
        status, _, _ = request(self.port, "POST", "/api/settings",
                               {"quotas": {"submit": {"limit": 9999, "window": 600}}}, cookie=cookie)
        self.assertEqual(status, 403)

    def test_registration_is_rate_limited(self):
        """未登录端点，验证码挡得住脚本、挡不住慢速刷号。"""
        admin = self._admin_cookie()
        original = json.loads(request(self.port, "GET", "/api/settings")[2])["quotas"]
        try:
            request(self.port, "POST", "/api/settings",
                    {"quotas": {"register": {"limit": 2, "window": 600}}}, cookie=admin)
            codes = []
            for i in range(4):
                status, _, _ = request(self.port, "POST", "/api/user/register",
                                       self.registration_payload(f"t015_reg_{i}", "T015-password"))
                codes.append(status)
            self.assertIn(429, codes, f"注册应被限频，实际 {codes}")
        finally:
            request(self.port, "POST", "/api/settings", {"quotas": original}, cookie=admin)

    def test_password_reset_requests_are_rate_limited(self):
        """发信端点：可被用来对着某人的信箱反复刷重置邮件。"""
        admin = self._admin_cookie()
        original = json.loads(request(self.port, "GET", "/api/settings")[2])["quotas"]
        try:
            request(self.port, "POST", "/api/settings",
                    {"quotas": {"forgot": {"limit": 3, "window": 600}}}, cookie=admin)
            codes = [request(self.port, "POST", "/api/user/forgot",
                             {"email": "someone@example.com"})[0] for _ in range(5)]
            self.assertIn(429, codes, f"找回密码应被限频，实际 {codes}")
        finally:
            request(self.port, "POST", "/api/settings", {"quotas": original}, cookie=admin)

    @staticmethod
    def _spawn_server(extra_env):
        """临时起一个自定义环境的服务端，用来验「生产配置下」才成立的性质。

        套件本身跑在开发配置里（`CS101_SHOW_ACCOUNT_LINKS=1`，否则拿不到激活链接），
        但有些性质恰恰只在开关关着时成立 —— 那就另起一个进程验，
        而不是把断言放松成在两种配置下都成立的弱形式。
        """
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        database = tempfile.NamedTemporaryFile(prefix="cs101-alt-", suffix=".db", delete=False)
        database.close()
        environment = os.environ.copy()
        environment.update({"CS101_HOST": "127.0.0.1", "CS101_PORT": str(port),
                            "CS101_DB": database.name, "CS101_ADMIN_PASSWORD": "alt-admin",
                            "CS101_LOAD_DOTENV": "0"})
        for key in ("CS101_SMTP_HOST", "CS101_SHOW_ACCOUNT_LINKS"):
            environment.pop(key, None)
        environment.update(extra_env)
        process = subprocess.Popen([sys.executable, "server.py"], cwd=ROOT, env=environment,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                if request(port, "GET", "/api/me")[0] == 200:
                    return port, process, database.name
            except (ConnectionRefusedError, OSError):
                time.sleep(0.05)
        process.kill()
        raise RuntimeError("备用服务端没起来")

    def test_password_reset_limit_does_not_leak_which_emails_exist(self):
        """限频不能变成「这个邮箱注册过」的信号。

        这个端点无论邮箱存不存在都回同一个 {"ok": true}，就是为了不泄露注册情况。
        如果限频写在查库之后、只对真实邮箱生效，那 429 本身就把这层保护拆穿了。
        """
        admin = self._admin_cookie()
        original = json.loads(request(self.port, "GET", "/api/settings")[2])["quotas"]
        username = "t016_reset_probe"
        self.register_and_login(username, "T016-password")
        real, fake = username + "@example.com", "definitely-not-registered@example.com"
        try:
            # 先确认两者的正常响应本来就一模一样（这是端点原有的防泄露设计）
            request(self.port, "POST", "/api/settings",
                    {"quotas": {"forgot": {"limit": 0, "window": 600}}}, cookie=admin)
            # 「两种邮箱响应完全一致」只在**生产配置**（开关关着）下成立，
            # 而本套件跑在开发配置里，所以另起一个关掉开关的服务端来验这条。
            port, process, db_path = self._spawn_server({})
            try:
                reg = self.registration_payload_for(port, "t016_alt", "T016-password")
                request(port, "POST", "/api/user/register", reg)
                real_status, _, real_body = request(port, "POST", "/api/user/forgot",
                                                    {"email": "t016_alt@example.com"})
                fake_status, _, fake_body = request(port, "POST", "/api/user/forgot",
                                                    {"email": fake})
            finally:
                process.kill(); process.wait(); os.unlink(db_path)
            self.assertEqual(real_status, fake_status)
            # 改动前这里是不相等的：没配邮件服务时真实邮箱会**把重置链接直接回给调用者**，
            # 既泄露了「该邮箱已注册」，更等于任意账号接管。现在要显式开
            # CS101_SHOW_RESET_LINK=1 才给，默认两者完全一致。
            self.assertEqual(json.loads(real_body), json.loads(fake_body))
            self.assertNotIn("reset_link", json.loads(real_body))

            # 关键判据：**不存在的邮箱同样消耗额度**。
            # 如果限频写在查库之后、只对真实邮箱生效，这里永远不会出现 429，
            # 而 429 与否也就成了「这个邮箱注册过」的旁路信号。
            request(self.port, "POST", "/api/settings",
                    {"quotas": {"forgot": {"limit": 2, "window": 600}}}, cookie=admin)
            codes = [request(self.port, "POST", "/api/user/forgot", {"email": fake})[0]
                     for _ in range(4)]
            self.assertIn(429, codes, f"不存在的邮箱也必须计入额度，实际 {codes}")
        finally:
            request(self.port, "POST", "/api/settings", {"quotas": original}, cookie=admin)

    def test_run_endpoint_rejects_oversized_stdin(self):
        cookie = self.register_and_login("t010_runner_big", "T010-password")
        status, _, raw = request(self.port, "POST", "/api/run", {
            "book": SUBMIT_BOOK, "problem": SUBMIT_PROBLEM, "language": "python",
            "source": "print(1)", "stdin": "x" * (64 * 1024 + 1),
        }, cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["status"], "Input Too Large")

    def test_password_hashes_use_a_per_user_salt(self):
        """改动前全库共用源码里的常量盐，同口令 → 同哈希，一张彩虹表通吃。"""
        import server
        first, second = server.password_hash("CorrectHorse1"), server.password_hash("CorrectHorse1")
        self.assertNotEqual(first, second, "同一口令两次应得到不同哈希（盐不同）")
        self.assertTrue(first.startswith("pbkdf2$"))
        self.assertTrue(server.valid_password(first, "CorrectHorse1"))
        self.assertFalse(server.valid_password(first, "CorrectHorse2"))
        # 老格式必须继续认，否则升级会把现有学生账号全锁在门外
        legacy = server.legacy_password_hash("CorrectHorse1")
        self.assertTrue(server.valid_password(legacy, "CorrectHorse1"))
        self.assertFalse(server.valid_password(legacy, "CorrectHorse2"))
        self.assertTrue(server.needs_rehash(legacy))
        self.assertFalse(server.needs_rehash(first))

    def test_existing_legacy_hash_still_logs_in_and_is_upgraded(self):
        """线上已有学生账号存的是老格式哈希。升级不能把他们锁在门外。

        直接往库里塞一条老格式记录（就是改动前 `password_hash` 的产物），
        然后走真实登录链路，并确认这次登录顺手把它换成了带随机盐的新格式。
        """
        import server
        username = "t012_legacy"
        with sqlite3.connect(self.db_file.name) as db:
            db.execute("insert into users(username, password_hash, email, active) values (?, ?, ?, 1)",
                       (username, server.legacy_password_hash("LegacyPass-1"),
                        "legacy@example.com"))

        status, headers, _ = request(self.port, "POST", "/api/user/login",
                                     {"username": username, "password": "LegacyPass-1"})
        self.assertEqual(status, 200, "老格式账号必须还能登录")
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        self.assertTrue(json.loads(request(self.port, "GET", "/api/me", cookie=cookie)[2])["authenticated"])

        with sqlite3.connect(self.db_file.name) as db:
            stored = db.execute("select password_hash from users where username = ?",
                                (username,)).fetchone()[0]
        self.assertTrue(stored.startswith("pbkdf2$"), "登录后应已升级成每用户随机盐")
        self.assertTrue(server.valid_password(stored, "LegacyPass-1"))

    def test_changing_password_revokes_other_sessions(self):
        """改密是「号被盗了」的标准补救；补救必须真的把别人踢下线。"""
        username = "t012_revoke"
        stolen = self.register_and_login(username, "OldPass-123")   # 模拟盗号者手上的 cookie
        _, headers, _ = request(self.port, "POST", "/api/user/login",
                                {"username": username, "password": "OldPass-123"})
        keeper = headers["Set-Cookie"].split(";", 1)[0]             # 本人当前这条会话
        self.assertTrue(json.loads(request(self.port, "GET", "/api/me", cookie=stolen)[2])["authenticated"])

        status, _, _ = request(self.port, "POST", "/api/user/change-password", {
            "current_password": "OldPass-123", "new_password": "BrandNew-456",
            "confirm_password": "BrandNew-456",
        }, cookie=keeper)
        self.assertEqual(status, 200)

        after = json.loads(request(self.port, "GET", "/api/me", cookie=stolen)[2])
        self.assertFalse(after["authenticated"], "改密后旧会话必须失效")
        # 发起改密的那条会话应当保留，否则用户会被自己踢出去
        self.assertTrue(json.loads(request(self.port, "GET", "/api/me", cookie=keeper)[2])["authenticated"])

    def test_login_throttles_repeated_failures(self):
        username = "t012_throttle"
        self.register_and_login(username, "GoodPass-123")
        codes = [request(self.port, "POST", "/api/user/login",
                         {"username": username, "password": f"wrong-{i}"})[0] for i in range(14)]
        self.assertIn(429, codes, f"连续错误口令应触发冷却，实际全是 {sorted(set(codes))}")
        # 冷却期间即使给对口令也不放行
        status, _, _ = request(self.port, "POST", "/api/user/login",
                               {"username": username, "password": "GoodPass-123"})
        self.assertEqual(status, 429)

    def test_forwarded_client_ip_is_only_trusted_from_a_local_proxy(self):
        """反代下限频要按真实客户端算，但 X-Forwarded-For 不能无条件采信。

        实测：开 Tailscale Funnel 后，公网来的请求 `client_address` 是 127.0.0.1 ——
        照此限频会把整个互联网算成一个客户端，一个脚本就能耗尽全局额度。
        所以要采信 XFF；但只在连接来自本机代理时采信，否则直连的人加个头就能伪造 IP。

        测试连的是 127.0.0.1，本身就落在受信名单里，所以这里能验「采信」那一半；
        「不采信」那一半直接对函数验，避免为它去搭一套非本地网络环境。
        """
        import server

        class FakeHandler:
            client_ip = server.Handler.client_ip
            def __init__(self, peer, headers):
                self.client_address = (peer, 12345)
                self.headers = headers

        # 来自本机代理 → 采信 XFF 的第一跳
        self.assertEqual(FakeHandler("127.0.0.1", {"X-Forwarded-For": "203.0.113.9, 10.0.0.1"}).client_ip(),
                         "203.0.113.9")
        # 直连（非受信）→ 忽略 XFF，用真实对端，防伪造
        self.assertEqual(FakeHandler("198.51.100.7", {"X-Forwarded-For": "1.2.3.4"}).client_ip(),
                         "198.51.100.7")
        # 代理但没带 XFF → 退回对端
        self.assertEqual(FakeHandler("127.0.0.1", {}).client_ip(), "127.0.0.1")
        # XFF 是空串 → 退回对端，不要返回空字符串当 key
        self.assertEqual(FakeHandler("127.0.0.1", {"X-Forwarded-For": "  "}).client_ip(), "127.0.0.1")

    def test_extra_trusted_proxies_come_from_env(self):
        """异机反代（成都中转经 tailnet 连进来）要能用 CS101_TRUSTED_PROXIES 加进受信名单。"""
        import server
        self.assertEqual(server.parse_trusted_proxies(""), {"127.0.0.1", "::1"})
        self.assertEqual(server.parse_trusted_proxies(" 100.123.133.112 , ,"),
                         {"127.0.0.1", "::1", "100.123.133.112"})

    def test_session_cookie_is_secure_only_over_https(self):
        """公网走 HTTPS 时 cookie 要带 Secure；tailnet 内的 HTTP 访问不能因此登不上。"""
        import server

        class FakeHandler:
            session_cookie = server.Handler.session_cookie
            def __init__(self, headers): self.headers = headers

        https = FakeHandler({"X-Forwarded-Proto": "https"}).session_cookie("abc")
        plain = FakeHandler({}).session_cookie("abc")
        for cookie in (https, plain):
            self.assertIn("HttpOnly", cookie)
            self.assertIn("SameSite=Lax", cookie)
        self.assertIn("; Secure", https)
        self.assertNotIn("Secure", plain)

    def test_static_path_cannot_traverse(self):
        for path in ("/../server.py", "/%2e%2e/server.py", "/data/../server.py"):
            status, _, body = request(self.port, "GET", path)
            self.assertEqual(status, 404, path)
            self.assertNotIn(b"ThreadingHTTPServer", body, path)

    def test_static_serves_only_whitelisted_assets(self):
        # 上一条防的是「逃出 ROOT」；这条防的是「ROOT 里的东西不该全公开」。
        # 改动前 GET /data/course.db 能下到整个 SQLite 库（口令哈希 + 全部提交），
        # data/.admin_password 走的是同一条代码路径。断言查内容而不是状态码，
        # 因为未命中会落到上游代理，代理通不通网决定了状态码、决定不了内容。
        leaks = {
            "/server.py": b"ThreadingHTTPServer",
            "/judge.py": b"TOTAL_HARD_CAP_S",
            "/data/course.db": b"SQLite format 3",
            "/collab/PLAN.md": b"Decision Log",
            "/data/openjudge/catalog.json": b"test_cases",
        }
        for path, fingerprint in leaks.items():
            _, _, body = request(self.port, "GET", path)
            self.assertNotIn(fingerprint, body, path)

        canary = ROOT / "data" / ".probe-canary"
        canary.write_text("CANARY-NOT-A-REAL-SECRET\n", encoding="utf-8")
        try:
            # 与 data/.admin_password 同目录同形态，但不动真的口令文件
            _, _, body = request(self.port, "GET", "/data/.probe-canary")
            self.assertNotIn(b"CANARY-NOT-A-REAL-SECRET", body)
        finally:
            canary.unlink()

        status, headers, body = request(self.port, "GET", "/static/theme.css")
        self.assertEqual(status, 200)
        self.assertIn("text/css", headers.get("Content-Type", ""))
        self.assertIn(b"--accent", body)

        # 白名单是按后缀发的：static/ 下放一个非白名单后缀也不该发出去
        blocked = STATIC_DIR / "probe-canary.md"
        blocked.write_text("CANARY-NOT-A-REAL-SECRET\n", encoding="utf-8")
        try:
            _, _, body = request(self.port, "GET", "/static/probe-canary.md")
            self.assertNotIn(b"CANARY-NOT-A-REAL-SECRET", body)
        finally:
            blocked.unlink()


if __name__ == "__main__":
    unittest.main()
