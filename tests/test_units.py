"""systemd 单元文件的结构检查。

起因：给 `cs101.service` 加 `LimitNOFILE` 时用了一次朴素的字符串替换，
而 `Restart=on-failure` 这段文字**同时出现在一条注释里**，替换命中了注释那一处。
结果 `LimitNOFILE` 落进了 `[Unit]`（systemd 直接忽略），一条注释被截成了非注释行。

systemd 其实说得很清楚：

    cs101.service:10: Unknown key name 'LimitNOFILE' in section 'Unit', ignoring.

但它只写在 journal 里 —— 服务照常起来了，`systemctl is-active` 是 active，
冒烟也全过，唯独那条限制**根本没生效**。不专门去看 journal 就发现不了。
所以把它变成一条会红的检查。
"""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
DEPLOY = ROOT / "deploy"

# 只列我们实际用到的键，避免把这份清单变成 systemd 文档的副本。
UNIT_ONLY = {"Description", "Documentation", "After", "Before", "Wants", "Requires", "OnFailure"}
SERVICE_ONLY = {"Type", "User", "Group", "WorkingDirectory", "Environment", "EnvironmentFile",
                "ExecStart", "ExecStop", "Restart", "RestartSec", "KillMode", "TimeoutStopSec",
                "LimitNOFILE", "PrivateTmp", "NoNewPrivileges", "ProtectSystem", "StandardOutput",
                "StandardError"}
TIMER_ONLY = {"OnCalendar", "Persistent", "RandomizedDelaySec", "OnBootSec", "OnUnitActiveSec"}
INSTALL_ONLY = {"WantedBy", "RequiredBy"}
EXPECTED_SECTION = {}
for key in UNIT_ONLY:
    EXPECTED_SECTION[key] = "[Unit]"
for key in SERVICE_ONLY:
    EXPECTED_SECTION[key] = "[Service]"
for key in TIMER_ONLY:
    EXPECTED_SECTION[key] = "[Timer]"
for key in INSTALL_ONLY:
    EXPECTED_SECTION[key] = "[Install]"


def parse(path):
    """返回 [(section, key, lineno)]，并对结构不合法的行抛错。"""
    entries, section = [], None
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line
            continue
        if "=" not in line:
            raise AssertionError(f"{path.name}:{number} 既不是注释也不是 Key=Value：{raw!r}")
        key, _, value = line.partition("=")
        entries.append((section, key.strip(), number, value.strip()))
    return entries


class UnitFileTests(unittest.TestCase):
    def unit_files(self):
        files = sorted(DEPLOY.glob("*.service")) + sorted(DEPLOY.glob("*.timer"))
        self.assertTrue(files, "deploy/ 下应当有单元文件")
        return files

    def test_every_directive_sits_in_the_right_section(self):
        for path in self.unit_files():
            for section, key, number, _ in parse(path):
                expected = EXPECTED_SECTION.get(key)
                if expected is None:
                    continue                       # 不认识的键交给 systemd 自己判断
                self.assertEqual(section, expected,
                                 f"{path.name}:{number} `{key}` 出现在 {section}，"
                                 f"应当在 {expected} —— systemd 会静默忽略它")

    def test_no_stray_lines(self):
        """被截断的注释会变成解析不了的行，而服务照样能起来。"""
        for path in self.unit_files():
            parse(path)                            # 结构不对就抛错

    def test_service_units_declare_what_this_deployment_needs(self):
        """这几条都是踩过坑才加上的，缺一条就是一次线上退化。

        只看**解析出来的指令**，不对原文做字符串匹配 —— 这个文件里到处都是
        「不要写 X」的注释，拿原文匹配会把注释当成指令。
        本测试第一版就栽在这里：断言「不含 StandardOutput=append:」，
        结果命中的正是那句叮嘱不要用它的注释。
        """
        directives = {}
        for _, key, _, value in parse(DEPLOY / "cs101.service"):
            directives.setdefault(key, []).append(value)

        paths = [v for v in directives.get("Environment", []) if v.startswith("PATH=")]
        self.assertTrue(paths, "缺 Environment=PATH=：systemd 不继承登录 shell 的 PATH")
        self.assertIn("/.local/bin", paths[0], "PATH 里要含 ~/.local/bin，否则找不到 pypy3")

        self.assertIn("LimitNOFILE", directives, "并发判题吃描述符，默认 1024 不够")
        self.assertEqual(directives.get("KillMode"), ["control-group"],
                         "判题子进程要随服务一起收掉，不能留孤儿")
        self.assertIn("OnFailure", directives, "崩溃循环不该静默")

        for value in directives.get("StandardOutput", []) + directives.get("StandardError", []):
            self.assertFalse(value.startswith("append:"),
                             "SELinux 下 systemd 打不开 home 里的文件，服务会 209/STDOUT 起不来")
        self.assertNotIn("ProtectHome", directives,
                         "工作目录就在 /home 下，加了它服务直接起不来")


class HandbookBuildTests(unittest.TestCase):
    """网页版手册必须与 Markdown 同步。

    `docs/dev-handbook.html` 是产物，`docs/DEV_HANDBOOK.md` 是事实源。
    改了 Markdown 忘了重新构建，公开页就会停在旧版本 —— 而且没有任何征兆，
    页面照样打得开。所以这里重新构建一遍，和已提交的产物逐字节比。
    """

    def test_generated_page_is_up_to_date(self):
        import subprocess, sys
        built = ROOT / "docs" / "dev-handbook.html"
        self.assertTrue(built.is_file(), "缺 docs/dev-handbook.html，跑 tools/build_handbook.py")
        before = built.read_bytes()
        result = subprocess.run([sys.executable, "tools/build_handbook.py"],
                                cwd=ROOT, capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        after = built.read_bytes()
        if before != after:
            built.write_bytes(before)          # 测试不该改动工作区
            self.fail("dev-handbook.html 与 DEV_HANDBOOK.md 不同步："
                      "请跑 `python3 tools/build_handbook.py` 并提交产物")


PAGES = ("index.html", "recent.html", "problems.html", "book.html", "history.html", "admin.html",
         "submit.html")
THEME_CSS = ROOT / "static" / "theme.css"

# 颜色字面量。`#f4f7f4` 这类必须落进 theme.css，页面里出现就是一次深色漏色。
HEX_COLOR = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})\b")
CSS_VAR_USE = re.compile(r"var\(\s*(--[a-z0-9-]+)")
CSS_VAR_DEF = re.compile(r"(--[a-z0-9-]+)\s*:")
STYLE_BLOCK = re.compile(r"<style[^>]*>(.*?)</style>", re.S)
CSS_COMMENT = re.compile(r"/\*.*?\*/", re.S)
CLASS_SELECTOR = re.compile(r"\.([a-zA-Z][\w-]*)")


def page_sources():
    """所有会被送给浏览器的页面文本：5 个 `.html` + `server.py` 里的模板。"""
    for name in PAGES:
        yield name, (ROOT / name).read_text(encoding="utf-8")
    yield "server.py", (ROOT / "server.py").read_text(encoding="utf-8")


class ThemeConsistencyTests(unittest.TestCase):
    """页面配色必须全部走 theme.css 的变量。

    这两条判据各自对应一次真实的漏网：
    ①激活页与重置密码页 link 了 theme.css、也写了 `data-theme`，却又把
      `#f4f7f4`/`#16231d`/`#fff` 硬编码在自己的 `<style>` 里 —— **深色模式下是白底**。
    ②`server.py` 里 4 处 `var(--red)`、`history.html` 里 1 处 `var(--bad)` 指向
      **theme.css 从未定义过的变量**，写了等于没写：错误提示不是红的，
      WA 徽章的字和正文同色。悬空变量不会报错，只会安静地什么都不做。
    """

    def test_pages_hold_no_hardcoded_colors(self):
        for name, text in page_sources():
            with self.subTest(page=name):
                found = sorted(set(HEX_COLOR.findall(text)))
                self.assertEqual([], found, f"{name} 里有硬编码色，应改用 theme.css 的变量")

    def test_pages_only_use_variables_theme_css_defines(self):
        theme = THEME_CSS.read_text(encoding="utf-8")
        defined = set(CSS_VAR_DEF.findall(theme))
        self.assertIn("--danger", defined)          # 判据自身的自检：名单读出来了
        for name, text in page_sources():
            with self.subTest(page=name):
                local = set(CSS_VAR_DEF.findall(text))
                dangling = sorted(set(CSS_VAR_USE.findall(text)) - defined - local)
                self.assertEqual([], dangling, f"{name} 用了 theme.css 没定义的变量")

    def test_theme_boot_lives_in_exactly_one_place(self):
        """主题引导脚本只有 `THEME_HEAD` 一份，页面里只留占位符。

        改动前它在 `server.py` 里逐字复制了 9 份、5 个页面各一份。十几份里挑错
        的那一份只能靠肉眼 —— 而写错的代价是那个页面在深色下闪一帧白。
        """
        import server
        for name, text in page_sources():
            with self.subTest(page=name):
                copies = text.count("localStorage.getItem('cs101-theme')")
                if name == "server.py":
                    self.assertEqual(1, copies, "server.py 里应只剩 THEME_HEAD 那一份")
                else:
                    self.assertEqual(0, copies, f"{name} 应改用 __THEME_HEAD__ 占位符")
                self.assertIn(server.THEME_HEAD_SLOT, text, f"{name} 缺主题引导占位符")
        self.assertIn("data-theme", server.THEME_HEAD.replace("dataset.theme", "data-theme"))
        self.assertIn('href="/static/theme.css"', server.THEME_HEAD)


    def test_topbar_behaviour_lives_in_shell_js(self):
        """顶栏的主题切换与账号菜单只有 `static/shell.js` + `ACCOUNT_MENU` 一份。

        改动前这段脚本在 7 个页面里各复制一份，而且只有首页那份带账号菜单 ——
        其余页面登录后只剩一个用户名链接，**退不了登录、也找不到 Playground**。
        """
        import server
        shell = (ROOT / "static" / "shell.js").read_text(encoding="utf-8")
        self.assertIn("/static/shell.js", server.THEME_HEAD)
        self.assertIn("/api/logout", shell)
        for marker in ('id="account"', 'id="account-control"', 'id="logout"', 'href="/playground/"'):
            self.assertIn(marker, server.ACCOUNT_MENU)
        for name in PAGES + ("playground.html",):
            text = (ROOT / name).read_text(encoding="utf-8")
            with self.subTest(page=name):
                self.assertNotIn("function applyTheme", text, f"{name} 又长回了一份主题切换脚本")
                self.assertEqual(1, text.count(server.ACCOUNT_MENU_SLOT), f"{name} 顶栏应只放一个账号菜单占位符")
                self.assertNotIn('id="logout"', text, f"{name} 应改用 __ACCOUNT_MENU__ 占位符")

    def test_narrow_screens_fold_topbar_links_into_menu(self):
        """窄屏上顶栏文字导航要收进菜单，否则 390px 宽的手机上整页被撑出横向滚动。"""
        theme = THEME_CSS.read_text(encoding="utf-8")
        narrow = theme[theme.index("@media (max-width: 640px)"):]
        self.assertIn(".topnav > a:not(.account-login)", narrow)
        self.assertIn(".account-menu-inner .menu-nav { display: block }", narrow)

    def test_submit_page_collapses_to_one_column_on_phones(self):
        """手机上提交页必须是单栏，且题面在最前。

        分隔条脚本会把保存的分栏比例写成**内联** grid 样式，内联样式压过媒体查询 ——
        窄屏规则不带 !important 就等于没写：手机上题面被挤成右侧一条细缝，学生看不到题目。
        """
        text = (ROOT / "submit.html").read_text(encoding="utf-8")
        self.assertIn("workspace.style.gridTemplateColumns", text)  # 前提还在，这条约束才有意义
        narrow = text[text.index("@media(max-width:900px)"):]
        narrow = narrow[:narrow.index("</style>")]
        self.assertIn("grid-template-columns:1fr!important", narrow)
        self.assertIn("grid-template-rows:none!important", narrow)
        self.assertIn(".pane-left{order:1}", narrow)

class SubmitTemplateTests(unittest.TestCase):
    """提交页是独立文件，不是 `server.py` 里的字符串。

    它曾是一段 800 行的常量，占了 `server.py` 的三分之一。搬出来之后要保证
    两件事：`server.py` 里不再长回一份，以及模板里的占位符和渲染处一一对应 ——
    少替换一个，用户看到的就是 `__PROBLEM__` 这种内部标记。
    """

    PLACEHOLDERS = ("__BOOK__", "__BOOK_NAME__", "__PROBLEM__", "__LANGUAGE_OPTIONS__",
                    "__STATEMENT_TITLE__", "__STATEMENT_PARAMS__", "__SAMPLE_JSON__",
                    "__STATEMENT_CONTENT__", "__THEME_HEAD__")

    def test_submission_displays_effective_limits_and_language_changes(self):
        """渲染真实页面，再运行语言切换和草稿恢复，防止界面仍停留在旧语言。"""
        import json
        import shutil
        import subprocess
        from unittest import mock
        import judge
        import server
        handler = object.__new__(server.Handler)
        item = {"book": "practice", "id": "01384", "test_cases": [{}] * 40}
        parts = ("Piggy-Bank", "<dt>总时间限制:</dt><dd>1000ms</dd>"
                 "<dt>内存限制:</dt><dd>65536kB</dd>", "题面", "")
        with mock.patch.object(server, "catalog_raw", return_value={"problems": [item]}), \
             mock.patch.object(server.Handler, "problem_parts", return_value=parts), \
             mock.patch.object(server.Handler, "sample_payload", return_value={}), \
             mock.patch.object(server, "editor_language_options", return_value=""), \
             mock.patch.object(judge, "LIMITS_CACHE", {"1384": {"total_ms": 1000}}):
            page = handler.submission_page(None, "practice", "01384")
        limits = json.loads(re.search(r"const JUDGE_LIMITS = (.*);", page)[1])
        self.assertEqual(limits["python"]["total_s"], 160)
        self.assertEqual(limits["pypy3"]["total_s"], 160)
        self.assertEqual(limits["cpp"]["total_s"], 160)
        self.assertEqual(limits["python"]["memory_mib"], 768)
        self.assertEqual(limits["csharp"]["memory_mib"], 1536)
        for node, expected in (("Total", 160), ("Cpu", 10), ("Wall", 11), ("Memory", 768)):
            self.assertIn(f'id="limit{node}">{expected}</span>', page)
        self.assertIn("上游总时间限制:", page)
        self.assertIn("上游内存限制:", page)
        self.assertNotIn("__JUDGE_LIMITS_JSON__", page)
        if not shutil.which("node"):
            return   # 仅有 Python 时仍验证服务端渲染
        function = page[page.index("function updateLimits() {"):page.index("const CLS =")]
        listener = re.search(r'form.language.addEventListener\("change", .*', page)[0]
        startup = page[page.index("restoreDraft();\npaintEditor();"):page.index("updateLimits();", page.index("restoreDraft();\npaintEditor();")) + len("updateLimits();")]
        harness = ('const JUDGE_LIMITS = ' + json.dumps(limits) + ';\n'
                   'let onChange; const nodes = {};\n'
                   'const document = {getElementById: id => nodes[id] ||= {}};\n'
                   'const form = {language: {value: "python", addEventListener: (_, fn) => onChange = fn}};\n'
                   'const saveDraft = () => {}, paintEditor = () => {};\n'
                   'const restoreDraft = () => form.language.value = "pypy3";\n'
                   + function + listener + '\n' + startup + '\n'
                   'if (nodes.limitTotal.textContent !== 160 || nodes.limitCpu.textContent !== 4) process.exit(1);\n'
                   'form.language.value = "csharp"; onChange();\n'
                   'if (nodes.limitMemory.textContent !== 1536) process.exit(2);\n'
                   'form.language.value = "python"; onChange();\n'
                   'if (nodes.limitTotal.textContent !== 160 || nodes.limitCpu.textContent !== 10 || nodes.limitMemory.textContent !== 768) process.exit(3);\n')
        result = subprocess.run(["node", "--input-type=module", "-e", harness], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        # 线上旧进程会热加载模板：未替换的新占位符也必须是合法 JS，且不操作不存在的节点。
        template = server.submit_page_template()
        declaration = re.search(r"const JUDGE_LIMITS = .*;", template)[0]
        legacy = (declaration + '\nconst form = {language: {value: "python"}};\n'
                  'const document = {getElementById: () => {throw Error("旧页面没有限制节点");}};\n'
                  + function + '\nupdateLimits();\n')
        result = subprocess.run(["node", "--input-type=module", "-e", legacy], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_template_lives_on_disk(self):
        """整页工作台不得再回到 `server.py` 里。

        判据是「最长的字符串字面量有多少行」，不是「有没有 `<!doctype`」——
        登录、找回密码这类小页面仍然内联（各一行），把它们一并禁掉是过度约束。
        真正要防的是又长出一段几百行的页面常量：当前最长 16 行，留到 100。
        """
        import ast
        import server
        self.assertTrue(server.SUBMIT_TEMPLATE.is_file())
        self.assertNotIn("workspace-layout", (ROOT / "server.py").read_text(encoding="utf-8"),
                         "提交页的 markup 应该只在 submit.html 里")
        tree = ast.parse((ROOT / "server.py").read_text(encoding="utf-8"))
        longest = 0
        for node in ast.walk(tree):
            if isinstance(node, ast.JoinedStr) or (
                    isinstance(node, ast.Constant) and isinstance(node.value, str)):
                longest = max(longest, node.end_lineno - node.lineno + 1)
        self.assertLess(longest, 100, f"server.py 里有 {longest} 行的字符串字面量")

    def test_every_placeholder_is_filled_in(self):
        """模板里出现的占位符，渲染代码里必须都有对应的 replace。"""
        import re as _re
        import server
        template = server.submit_page_template()
        source = (ROOT / "server.py").read_text(encoding="utf-8")
        rendered = source[source.index("def submission_page"):]
        rendered = rendered[:rendered.index("\n    def ", 1)]
        for slot in _re.findall(r"__[A-Z_]+__", template):
            with self.subTest(slot=slot):
                filled = slot in rendered or slot in (server.THEME_HEAD_SLOT, server.ACCOUNT_MENU_SLOT)
                self.assertTrue(filled, f"{slot} 在模板里出现，却没人替换它")
        for slot in self.PLACEHOLDERS:
            self.assertIn(slot, template, f"{slot} 的占位符从模板里消失了")

    def test_template_is_reread_when_it_changes(self):
        """按 mtime 失效：改完页面不用重启服务。"""
        import server
        first = server.submit_page_template()
        self.assertIs(first, server.submit_page_template())      # 没变就不重读
        original = server.SUBMIT_TEMPLATE.read_bytes()
        try:
            server.SUBMIT_TEMPLATE.write_bytes(original + b"\n<!-- probe -->")
            self.assertIn("<!-- probe -->", server.submit_page_template())
        finally:
            server.SUBMIT_TEMPLATE.write_bytes(original)
        self.assertNotIn("<!-- probe -->", server.submit_page_template())


class PageStructureTests(unittest.TestCase):
    """页面结构上的几条硬约束。"""

    def test_style_blocks_define_no_dead_classes(self):
        """CSS 里定义的类，markup 或 JS 里必须真的用得上。

        起因：`index.html` 留着约 1.6KB 的 `.hero`/`.stats` 规则，而对应的
        markup 早就删了 —— 谁来改这页都得先分辨哪些规则还活着。
        动态拼出来的类名（``t-${kind}``）按前缀算用过，否则这条判据会误伤高亮器。
        """
        for name in PAGES:
            text = (ROOT / name).read_text(encoding="utf-8")
            styles = "\n".join(STYLE_BLOCK.findall(text))
            markup = text.replace(styles, "")
            # 外部脚本也会生成页面元素（例如最近新增列表）。
            for asset in re.findall(r'<script\b[^>]*\bsrc="(/static/[^"?]+\.js)"', text):
                markup += (ROOT / asset.lstrip("/")).read_text(encoding="utf-8")
            dead = []
            for cls in sorted(set(CLASS_SELECTOR.findall(CSS_COMMENT.sub("", styles)))):
                if cls in markup:
                    continue
                if any(cls[:i] in markup for i in range(2, len(cls)) if cls[i - 1] == "-"):
                    continue
                dead.append(cls)
            with self.subTest(page=name):
                self.assertEqual([], dead, f"{name} 里这些类没人用了")

    def test_tables_can_scroll_on_narrow_screens(self):
        """表格要能自己横向滚，否则窄屏上会把整个页面撑宽、顶栏一起跑出视口。"""
        self.assertIn(".table-wrap", THEME_CSS.read_text(encoding="utf-8"))
        for name in PAGES:
            text = (ROOT / name).read_text(encoding="utf-8")
            segments = text.split("<table")
            for index, before in enumerate(segments[:-1], start=1):
                with self.subTest(page=name, table=index):
                    self.assertIn("table-wrap", before[-200:],
                                  f"{name} 第 {index} 个表格没放进 .table-wrap")

    def test_theme_css_covers_keyboard_focus_and_reduced_motion(self):
        """焦点环要覆盖真正能聚焦的那几类控件，而不只是某一个组件。"""
        theme = THEME_CSS.read_text(encoding="utf-8")
        self.assertIn("prefers-reduced-motion", theme)
        for selector in ("a:focus-visible", "button:focus-visible",
                         "input:focus-visible", "select:focus-visible"):
            self.assertIn(selector, theme)

    def test_each_page_has_exactly_one_top_level_heading(self):
        """首页原先只有 h2/h3，没有 h1 —— 读屏和搜索引擎都拿不到页面主标题。"""
        for name in PAGES:
            text = (ROOT / name).read_text(encoding="utf-8")
            with self.subTest(page=name):
                self.assertEqual(1, len(re.findall(r"<h1[\s>]", text)), f"{name} 的 h1 数量不对")


if __name__ == "__main__":
    unittest.main()
