"""判题核心回归测试。

夹具自带在 `tests/fixtures/mirror/` 下并已入库，不依赖 `data/openjudge/tests/**`
（那批抓取数据按人拍板决策不入库），因此新克隆的仓库也能跑通交接闸门。
"""
import json
import os
import re
import resource
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import judge as judge_module
from judge import judge


def dotnet_file_based_app_available():
    """判题器跑 C# 用的是 `dotnet run --file`，**那是 .NET 10 才有的 file-based app**。

    改动前这两条用例的判据只是 `shutil.which("dotnet")`。装了 SDK 8/9 的机器上
    判据成立、用例照跑，然后因为「这个 SDK 根本没有这个功能」而失败 ——
    报出来的样子却像是判题器坏了。
    **判据要判的是「这台机器能不能做这件事」，不是「有没有这个可执行文件」。**
    """
    if shutil.which("dotnet") is None:
        return False
    try:
        result = subprocess.run(["dotnet", "--list-sdks"],
                                capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return any(int(match.group(1)) >= 10
               for match in re.finditer(r"^(\d+)\.", result.stdout, re.M))


HAS_FILE_BASED_DOTNET = dotnet_file_based_app_available()

# 「SDK 版本对」仍然不等于「这台机器跑得动」。GitHub Actions 的 runner 上实测：
# SDK 是 10.0.x，但程序一起来就是 `Fatal error. Failed to load JIT compiler` ——
# .NET 运行时在本判题沙箱的地址空间限额里加载不了 JIT。
# 这是「这台机器能不能做这件事」的问题，不是判题逻辑的问题，
# **而为了让 CI 变绿去放宽沙箱限额，是红线 1 明确禁止的**（CI 不该反过来定义安全边界）。
#
# 只认已确认的运行环境签名：判题器自己的普通错误不能因此被跳过。
# 一条「永远不会红的检查」比没有检查更糟，所以宁可窄。
DOTNET_JIT_UNAVAILABLE = "Failed to load JIT compiler"
DOTNET_ICU_UNAVAILABLE = "Couldn't find a valid ICU package installed on the system."


def skip_if_dotnet_cannot_run(case, result):
    """这台机器的 .NET 在沙箱里根本起不来时跳过，而不是红。

    两条 C# 用例都要先过这一关。**尤其是那条期望 Runtime Error 的** ——
    JIT 加载失败本身就是 Runtime Error，不先看一眼消息，它会「因为全坏了而通过」。
    """
    message = str(result.get("message", ""))
    if DOTNET_JIT_UNAVAILABLE in message:
        case.skipTest("这台机器的 .NET 在判题沙箱里加载不了 JIT：" + message.strip())
    if (result.get("status") == "Runtime Error" and DOTNET_ICU_UNAVAILABLE in message
            and "System.Globalization" in message):
        # 2026-11-29 GitHub runner 的 SDK 能编译，受限运行时却在 ICU 初始化时崩溃。
        # 这是另一种可选工具链运行环境不可用，不为 CI 放宽地址空间或子进程环境。
        case.skipTest("这台机器的 .NET 在判题沙箱里无法初始化 ICU：" + message.strip())


class DotnetRuntimeCapabilityTests(unittest.TestCase):
    def test_confirmed_runtime_initialization_failures_are_skipped(self):
        for message in (DOTNET_JIT_UNAVAILABLE,
                        DOTNET_ICU_UNAVAILABLE + "\n at System.Globalization.GlobalizationMode"):
            with self.subTest(message=message), self.assertRaises(unittest.SkipTest):
                skip_if_dotnet_cannot_run(unittest.TestCase(), {"status": "Runtime Error", "message": message})

    def test_program_and_compilation_errors_are_not_skipped_as_icu_failures(self):
        for result in ({"status": "Runtime Error", "message": "System.Exception: T001"},
                       {"status": "Runtime Error", "message": DOTNET_ICU_UNAVAILABLE},
                       {"status": "Compile Error", "message": DOTNET_ICU_UNAVAILABLE + " System.Globalization"}):
            with self.subTest(result=result):
                probe = mock.Mock()
                skip_if_dotnet_cannot_run(probe, result)
                probe.skipTest.assert_not_called()


FIXTURE_MIRROR = Path(__file__).resolve().parent / "fixtures" / "mirror"
BOOK = "t001"
PROBLEM = "SUM2"          # 两组数据：1 2 -> 3、10 20 -> 30
SUM_SOURCE = "a, b = map(int, input().split())\nprint(a + b)\n"


class JudgeCoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        patcher = mock.patch.object(judge_module, "MIRROR", FIXTURE_MIRROR)
        patcher.start()
        cls.addClassCleanup(patcher.stop)

    def test_accepts_token_equivalent_output(self):
        # 正确解法，但输出裹上多余空白：token 比对语义应判 AC，且两组数据都要跑到。
        source = "a, b = map(int, input().split())\nprint('  ', a + b, '  ')\n"
        result = judge(BOOK, PROBLEM, "python", source)
        self.assertEqual(result["status"], "Accepted")
        self.assertEqual(result["cases"], 2)

    def test_timing_audit_is_opt_in_and_reports_every_case(self):
        ordinary = judge(BOOK, PROBLEM, "python", SUM_SOURCE)
        self.assertNotIn("timing_audit", ordinary)

        audited = judge(BOOK, PROBLEM, "python", SUM_SOURCE, collect_case_times=True)
        self.assertEqual("Accepted", audited["status"])
        timing = audited["timing_audit"]
        self.assertEqual("passed", timing["status"])
        self.assertEqual(2, len(timing["cases"]))
        self.assertEqual({1, 2}, {row["case"] for row in timing["cases"]})
        self.assertLessEqual(timing["max_case"]["ratio"],
                             timing["required_max_ratio"])

    def test_wrong_answer_reports_the_failing_case(self):
        # 第 1 组正确、第 2 组错误：必须报出错在第 2 组，而不是笼统的 WA。
        source = "a, b = map(int, input().split())\nprint(3 if a == 1 else 0)\n"
        result = judge(BOOK, PROBLEM, "python", source)
        self.assertEqual(result["status"], "Wrong Answer")
        self.assertEqual(result["case"], 2)
        # 只给 token 数学生看不出错在哪；WA 必须带回出错那组的实际输出。
        self.assertEqual(result["actual_output"],
                         {"text": "0\n", "truncated": False, "total_lines": 1, "total_chars": 2})

    def test_compile_error_is_distinct_from_runtime_error(self):
        result = judge(BOOK, PROBLEM, "python", "def broken(:\n    pass\n")
        self.assertEqual(result["status"], "Compile Error")

    def test_compile_error_reaches_every_language_family(self):
        """编译期失败必须在**每一类语言**上都产出裁定，而不是把服务端打成 500。

        原来只测了 python / pypy3，两者走的都是「解释器」那条分支。编译型语言那条
        分支没有任何编译错误用例 —— 于是 T-010 把 `prepare_program` 抽出去时，
        gcc/g++ 分支里那句写成一行的 `if rc: return {...}` 漏改成二元组，
        返回的是裸 dict；调用方 `command, failure = prepare_program(...)` 把它按
        **键**解包成 ("status", "message")，judge() 最终返回字符串 "message"，
        服务端再取 result["status"] 就 TypeError→500。闸门全绿了整整一轮。
        """
        broken = {
            "python": "def broken(:\n    pass\n",
            "cpp": "int main(){ this is not valid c++ }\n",
            "c": "int main(){ this is not valid c }\n",
        }
        if shutil.which("pypy3"):
            broken["pypy3"] = "def broken(:\n    pass\n"
        for language, source in broken.items():
            result = judge(BOOK, PROBLEM, language, source)
            self.assertIsInstance(result, dict, f"{language}: judge() 必须返回裁定字典")
            self.assertEqual(result["status"], "Compile Error", language)
            self.assertIn("message", result, language)

    def test_prepare_program_always_returns_a_pair(self):
        """`prepare_program` 的契约是 (command, failure)；任何一条分支返回裸 dict 都会静默出错。

        直接对契约本身设检查，不依赖某条分支恰好被测到。

        走 AST 而不是逐行比字符串：原来的 bug 正是写成 `if rc: return {...}` 一行，
        任何「行首是不是 return」的检查都看不见它 —— 用文本匹配来防文本形状的坑，
        会连同一个盲点一起继承。
        """
        import ast, inspect, textwrap
        tree = ast.parse(textwrap.dedent(inspect.getsource(judge_module.prepare_program)))
        returns = [n for n in ast.walk(tree.body[0]) if isinstance(n, ast.Return)]
        self.assertGreater(len(returns), 5, "没找到几条 return，解析大概出错了")
        for node in returns:
            value = node.value
            self.assertIsInstance(
                value, ast.Tuple,
                f"prepare_program 第 {node.lineno} 行的 return 不是二元组："
                f"{ast.dump(value)[:80] if value else 'None'}")
            self.assertEqual(len(value.elts), 2, f"第 {node.lineno} 行返回的元组长度不是 2")

    def test_runtime_error(self):
        result = judge(BOOK, PROBLEM, "python", "raise RuntimeError('T001')\n")
        self.assertEqual(result["status"], "Runtime Error")
        self.assertEqual(result["case"], 1)

    def test_wall_clock_timeout_is_reported_as_tle(self):
        # 只睡不烧 CPU，RLIMIT_CPU 不会触发，确定性地走墙钟超时分支。
        result = judge(BOOK, PROBLEM, "python", "import time\ntime.sleep(30)\n")
        self.assertEqual(result["status"], "Time Limit Exceeded")
        self.assertIn("5 秒", result["message"])

    def test_cpu_limit_kill_is_reported_as_tle(self):
        # RLIMIT_CPU 与 5 秒墙钟是竞争关系，忙等无法稳定命中 CPU 分支；
        # 直接自发 SIGXCPU 才能确定性地钉住信号分类那一行。
        source = "import os, signal\nos.kill(os.getpid(), signal.SIGXCPU)\n"
        result = judge(BOOK, PROBLEM, "python", source)
        self.assertEqual(result["status"], "Time Limit Exceeded")
        self.assertIn("CPU", result["message"])

    def test_output_limit_is_enforced(self):
        source = f"print('x' * ({judge_module.OUTPUT_LIMIT_BYTES} + 1))\n"
        result = judge(BOOK, PROBLEM, "python", source)
        self.assertEqual(result["status"], "Output Limit Exceeded")

    def test_output_over_the_old_2mb_limit_is_judged_normally(self):
        """2026-12-07 前写死 2MB：标准输出 6.9MB 的私有题 1000021 任何正确程序都判输出超限。"""
        result = judge(BOOK, PROBLEM, "python", "print('x' * (3 * 1024 * 1024))\n")
        self.assertNotEqual(result["status"], "Output Limit Exceeded", result)

    def test_problem_without_test_data_is_reported(self):
        result = judge(BOOK, "NODATA", "python", SUM_SOURCE)
        self.assertEqual(result["status"], "No Test Data")

    @unittest.skipUnless(HAS_FILE_BASED_DOTNET, "本机没有支持 file-based app 的 .NET SDK（需要 10+）")
    def test_csharp_uses_dotnet_file_based_app(self):
        source = "using System; class Program { static void Main() { var p = Console.ReadLine().Split(); Console.WriteLine(int.Parse(p[0]) + int.Parse(p[1])); } }"
        result = judge(BOOK, PROBLEM, "csharp", source)
        skip_if_dotnet_cannot_run(self, result)
        self.assertEqual(result["status"], "Accepted", result)
        self.assertEqual(result["cases"], 2)

    @unittest.skipUnless(HAS_FILE_BASED_DOTNET, "本机没有支持 file-based app 的 .NET SDK（需要 10+）")
    def test_csharp_runtime_error_is_not_hidden_by_file_build(self):
        source = "using System; class Program { static void Main() { throw new Exception(\"T001\"); } }"
        result = judge(BOOK, PROBLEM, "csharp", source)
        # 先看消息再断言：JIT 加载失败也是 Runtime Error，
        # 不看一眼这条用例会在「.NET 完全跑不动」的机器上假通过。
        skip_if_dotnet_cannot_run(self, result)
        self.assertEqual(result["status"], "Runtime Error", result)
        self.assertEqual(result["case"], 1)
        self.assertIn("T001", str(result.get("message", "")), result)


    @unittest.skipUnless(shutil.which("swiftc"), "本机没有 Swift")
    def test_swift_foundation_filehandle_is_available(self):
        source = '''import Foundation
let data = FileHandle.standardInput.readDataToEndOfFile()
let values = String(data: data, encoding: .utf8)!.split { $0 == " " || $0 == "\\n" }.map { Int($0)! }
print(values[0] + values[1])
'''
        result = judge(BOOK, PROBLEM, "swift", source)
        self.assertEqual(result["status"], "Accepted", result)
        self.assertEqual(result["cases"], 2)


class ProblemLookupCacheTests(unittest.TestCase):
    def test_float_token_comparison_is_catalog_opt_in(self):
        self.assertTrue(judge_module.outputs_match("1.0000001\n", "1.0\n", "float_tokens"))
        self.assertFalse(judge_module.outputs_match("1.0000001\n", "1.0\n"))
        self.assertFalse(judge_module.outputs_match("one\n", "1.0\n", "float_tokens"))

    def test_concat_divisible_special_checker(self):
        self.assertTrue(judge_module.special_output_matches("concat_divisible", b"1\n1\n", "8\n"))
        self.assertFalse(judge_module.special_output_matches("concat_divisible", b"1\n1\n", "1\n"))
        self.assertTrue(judge_module.special_output_matches("concat_divisible", b"3\n1\n2\n3\n", "8\n7\n6\n"))
        self.assertFalse(judge_module.special_output_matches("concat_divisible", b"3\n1\n2\n3\n", "8\n7\n"))

    def test_special_checker_has_a_wall_clock_budget(self):
        def never_returns(*_args):
            time.sleep(judge_module.SPECIAL_CHECKER_TIMEOUT_S * 4)
            return True

        started = time.perf_counter()
        with mock.patch.object(judge_module, "_special_output_matches_core", never_returns):
            self.assertFalse(judge_module.special_output_matches("concat_divisible", b"1\n1\n", "8\n"))
        self.assertLess(time.perf_counter() - started,
                        judge_module.SPECIAL_CHECKER_TIMEOUT_S * 2)

    def test_divisible_by_eight_subsequence_checker(self):
        self.assertTrue(judge_module.special_output_matches("divisible_by_8_subsequence", b"1232\n", "YES\n32\n"))
        self.assertFalse(judge_module.special_output_matches("divisible_by_8_subsequence", b"1232\n", "YES\n16\n"))

    def test_n_digit_divisible_special_checker(self):
        self.assertTrue(judge_module.special_output_matches("n_digit_divisible", b"3 7\n", "105\n"))
        self.assertFalse(judge_module.special_output_matches("n_digit_divisible", b"3 7\n", "98\n"))
        self.assertFalse(judge_module.special_output_matches("n_digit_divisible", b"4 6\n", "0006\n"))
        self.assertTrue(judge_module.special_output_matches("n_digit_divisible", b"1 10\n", "-1\n"))

    def test_round_number_decomposition_checker(self):
        self.assertTrue(judge_module.special_output_matches("round_number_decomposition", b"1\n5009\n", "2\n9 5000\n"))
        self.assertFalse(judge_module.special_output_matches("round_number_decomposition", b"1\n5009\n", "2\n9 500\n"))

    def test_coprime_divisor_pair_checker(self):
        self.assertTrue(judge_module.special_output_matches("coprime_divisor_pairs", b"2\n12 8\n", "2 -1\n3 -1\n"))
        self.assertFalse(judge_module.special_output_matches("coprime_divisor_pairs", b"1\n12\n", "2\n6\n"))
        self.assertFalse(judge_module.special_output_matches("coprime_divisor_pairs", b"1\n30\n", "2\n3\n"))

    def test_shortest_path_checker(self):
        data = b"3 3\n1 2 1\n2 3 1\n1 3 5\n"
        self.assertTrue(judge_module.special_output_matches("shortest_path", data, "1 2 3\n"))
        self.assertFalse(judge_module.special_output_matches("shortest_path", data, "1 3\n"))

    def test_tile_jump_path_checker(self):
        self.assertTrue(judge_module.special_output_matches("tile_jump_path", b"1\nabc\n", "2 3\n1 2 3\n"))
        self.assertFalse(judge_module.special_output_matches("tile_jump_path", b"1\nabc\n", "2 2\n1 2\n"))
        self.assertFalse(judge_module.special_output_matches("tile_jump_path", b"1\nabcc\n", "2 2\n1 4\n"))

    def test_weather_permutation_checker(self):
        data = b"1\n3 2\n1 3 5\n2 5 4\n"
        self.assertTrue(judge_module.special_output_matches("weather_permutation", data, "2 4 5\n"))
        self.assertFalse(judge_module.special_output_matches("weather_permutation", data, "5 4 2\n"))

    def test_good_permutation_checker(self):
        self.assertTrue(judge_module.special_output_matches("good_permutation", b"1\n3\n", "1 2 3\n"))
        self.assertFalse(judge_module.special_output_matches("good_permutation", b"1\n3\n", "1 1 2\n"))

    def test_min_divisible_by_six_subarray_checker(self):
        self.assertTrue(judge_module.special_output_matches("min_divisible_by_six_subarrays", b"1\n3\n1 2 3\n", "2 1 3\n"))
        self.assertFalse(judge_module.special_output_matches("min_divisible_by_six_subarrays", b"1\n3\n1 2 3\n", "1 2 2\n"))

    def test_matrix_beauty_checker(self):
        self.assertTrue(judge_module.special_output_matches("matrix_beauty", b"1\n1 2\n", "2\n0 1\n"))
        self.assertFalse(judge_module.special_output_matches("matrix_beauty", b"1\n1 2\n", "2\n0 0\n"))

    def test_matrix_beauty_sample_accepts_a_different_optimal_matrix(self):
        source = """from collections import deque
t = int(input())
for _ in range(t):
    n, m = map(int, input().split())
    q = deque(range(m))
    if m == 1:
        for _ in range(n + 1):
            print(0)
    elif n >= m:
        print(m)
        for _ in range(n - m + 2):
            print(*q)
        for _ in range(m - 2):
            q.append(q.popleft())
            print(*q)
    else:
        print(n + 1)
        for _ in range(n):
            q.append(q.popleft())
            print(*q)
"""
        item = {"special_checker": "matrix_beauty"}
        with mock.patch.object(judge_module, "catalog_item", return_value=item):
            for stdin in ("4\n4 3\n1 16\n6 6\n2 1\n", "3\n1 1\n1 200000\n5 7\n"):
                result = judge_module.run_sample("codeforces", "1868A", "python", source, stdin)
                self.assertEqual(result["status"], "OK", result)
                self.assertTrue(result["checker"]["ok"], result)
            for output in ("2\n0 0", "1\n0 1", "3\n0 1 2\n0 1 2", "2\n-1 1", "2\n0 1\n99"):
                stdin = "1\n2 3\n" if output.startswith("3") else "1\n1 2\n"
                result = judge_module.run_sample("codeforces", "1868A", "python",
                                                 f"print({output!r})", stdin)
                self.assertFalse(result["checker"]["ok"], result)

    def test_maximize_min_checker(self):
        self.assertTrue(judge_module.special_output_matches("maximize_min", b"2\n-2\n3\n", "0\n3\n"))
        self.assertFalse(judge_module.special_output_matches("maximize_min", b"1\n3\n", "2\n"))

    def test_max_median_block_checker(self):
        self.assertTrue(judge_module.special_output_matches("max_median_blocks", b"1\n1\n", "1 2 3\n"))
        self.assertFalse(judge_module.special_output_matches("max_median_blocks", b"1\n2\n", "1 2 3 4 5 6\n"))

    def test_distinct_adjacent_gcd_checker(self):
        self.assertTrue(judge_module.special_output_matches("distinct_adjacent_gcd", b"1\n3\n", "3 15 35\n"))
        self.assertFalse(judge_module.special_output_matches("distinct_adjacent_gcd", b"1\n3\n", "2 4 6\n"))

    def test_subtree_parity_tree_checker(self):
        self.assertTrue(judge_module.special_output_matches("subtree_parity_tree", b"1\n1 1\n", "YES\n1 2\n"))
        self.assertFalse(judge_module.special_output_matches("subtree_parity_tree", b"1\n1 1\n", "NO\n"))

    def test_file_version_distinguishes_two_writes_in_one_timestamp_tick(self):
        """缓存键的两半各自都要顶用：「刚改过」的窗口，和键里的大小。

        文件时间戳来自内核的粗粒度时钟 —— 实测开发机 zfs 与线上 xfs 都是 **1ms 一跳**，
        连续两次写有 65%~94% 拿到同一个 `st_mtime_ns`。只比 mtime 的缓存因此分不出
        「同一 tick 内改了两次」，`submit.html` 模板与 `catalog.json` 键集两条失效用例
        就是这么间歇性变红的（干净树上连跑 5 次红 4 次）。
        """
        with tempfile.TemporaryDirectory(prefix="cs101-version-") as temp:
            path = Path(temp) / "f.json"
            path.write_text("aaaa", encoding="utf-8")

            # ① 刚改过：窗口内一律不信缓存。
            self.assertIsNone(judge_module.file_version(path))

            # ② 稳定下来之后才缓存，而且同一份文件的键必须稳定 —— 否则缓存等于没有。
            time.sleep(judge_module.STAT_FRESH_WINDOW_NS / 1e9)
            settled = judge_module.file_version(path)
            self.assertIsNotNone(settled)
            self.assertEqual(settled, judge_module.file_version(path))

            # ③ 时间戳被工具原样保留（tar/rsync -t 拷回来的文件就是这样），只有内容变了：
            #    窗口已经过去，这时候只剩「大小」这一道。
            stat = path.stat()
            path.write_text("aaaaaa", encoding="utf-8")
            os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            self.assertEqual(path.stat().st_mtime_ns, stat.st_mtime_ns)
            self.assertNotEqual(judge_module.file_version(path), settled)

    def test_problem_exists_caches_until_catalog_changes(self):
        with tempfile.TemporaryDirectory(prefix="cs101-catalog-") as temp:
            mirror = Path(temp)
            catalog = mirror / "catalog.json"
            catalog.write_text(json.dumps({"problems": [{"book": "b", "id": "1"}]}), encoding="utf-8")
            # 等过「刚改过」的窗口再断言缓存：文件时间戳每 1ms 才跳一次，`file_version`
            # 在窗口内一律不信缓存（否则同一 tick 内的第二次修改根本看不出来）。
            # 「稳定下来的文件只读一次」与「刚改过的文件每次重读」是同一份契约的两半，
            # 这里两半都要测到，所以先让第一份 catalog 稳定下来。
            time.sleep(judge_module.STAT_FRESH_WINDOW_NS / 1e9)
            old_cache = judge_module.PROBLEM_KEYS_CACHE
            old_version = judge_module.PROBLEM_KEYS_VERSION
            try:
                judge_module.PROBLEM_KEYS_CACHE = None
                judge_module.PROBLEM_KEYS_VERSION = None
                with mock.patch.object(judge_module, "MIRROR", mirror), \
                     mock.patch.object(judge_module.json, "loads", wraps=json.loads) as loads:
                    self.assertTrue(judge_module.problem_exists("b", "1"))
                    self.assertFalse(judge_module.problem_exists("b", "2"))
                    self.assertEqual(loads.call_count, 1)
                    # 改完立刻问：两份 catalog **字节数一样**，而两次写极可能落在同一个
                    # 时间戳 tick 里 —— 只比 `st_mtime_ns`（甚至 mtime+大小）的缓存在这里
                    # 分不出新旧，会继续吐旧键集。这正是这条用例此前间歇性变红的原因。
                    catalog.write_text(json.dumps({"problems": [{"book": "b", "id": "2"}]}), encoding="utf-8")
                    self.assertTrue(judge_module.problem_exists("b", "2"))
                    self.assertFalse(judge_module.problem_exists("b", "1"))
                    self.assertGreaterEqual(loads.call_count, 2)
            finally:
                judge_module.PROBLEM_KEYS_CACHE = old_cache
                judge_module.PROBLEM_KEYS_VERSION = old_version


if __name__ == "__main__":
    unittest.main()


class SandboxContractTests(unittest.TestCase):
    """红线 1 的机械判据：判题沙箱的限制值必须钉死，不能被后续改动悄悄放宽。

    这个项目一路的教训是「立了标准而没有机械判据等于没立」——
    「判题沙箱未放宽」此前只是每轮交接里手写的一句话，没人能验。这里把它变成用例：
    改动任何一项限制都会红。2026-07-26 加 PyPy3 时，靠它确认了新解释器走的是同一套限制。
    """

    @classmethod
    def setUpClass(cls):
        patcher = mock.patch.object(judge_module, "MIRROR", FIXTURE_MIRROR)
        patcher.start()
        cls.addClassCleanup(patcher.stop)

    def test_resource_limits_are_pinned(self):
        seen = {}
        real = resource.setrlimit
        with mock.patch.object(resource, "setrlimit", lambda k, v: seen.__setitem__(k, v)):
            judge_module._limits()
        self.assertEqual(seen[resource.RLIMIT_CPU], (4, 4))
        self.assertEqual(seen[resource.RLIMIT_FSIZE], (2 * 1024 * 1024, 2 * 1024 * 1024))
        self.assertEqual(seen[resource.RLIMIT_AS], (768 * 1024 * 1024, 768 * 1024 * 1024))
        self.assertIs(resource.setrlimit, real)

    def test_per_problem_time_limit_moves_only_the_cpu_dial(self):
        """按题限时（2026-07-27 人已拍板）只准动 CPU 那一项。

        文件大小和地址空间是另外两条防线，跟「这道题该给多少时间」无关；
        把它们一起放宽就是借着一次授权改动扩大了三倍的面。
        """
        seen = {}
        with mock.patch.object(resource, "setrlimit", lambda k, v: seen.__setitem__(k, v)):
            judge_module._limits(12)
        self.assertEqual(seen[resource.RLIMIT_CPU], (12, 12))
        self.assertEqual(seen[resource.RLIMIT_FSIZE], (2 * 1024 * 1024, 2 * 1024 * 1024))
        self.assertEqual(seen[resource.RLIMIT_AS], (768 * 1024 * 1024, 768 * 1024 * 1024))

    def test_per_problem_limit_is_never_stricter_than_the_old_flat_four_seconds(self):
        """本站数据比上游多，单文件 CPU 和整次预算都保留原有保底。

        改动前一律 4s。若照搬题面（很多题只给 1000ms），今天能过的提交明天会突然挂 ——
        我们的机器和语言组合本来就比平台慢，题面那个数字不是给我们这套环境定的。
        """
        for stated_ms in (60, 500, 1000, 2000, 3000, 4000):
            with mock.patch.object(judge_module, "LIMITS_CACHE",
                                   {"1": {"total_ms": stated_ms, "case_ms": None}}):
                self.assertGreaterEqual(judge_module.case_seconds(1, "cpp", 1), 4,
                                        f"{stated_ms}ms 被判严了")
                self.assertEqual(judge_module.total_budget_seconds(1, "cpp", 21), 84)

    def test_total_budget_preserves_file_floor_and_language_multipliers(self):
        with mock.patch.object(judge_module, "LIMITS_CACHE",
                               {"1384": {"total_ms": 1000, "case_ms": None}}):
            for count in (1, 40, 150):
                floor = min(300, count * 4)
                self.assertEqual(judge_module.total_budget_seconds(1384, "python", count), max(10, floor))
                self.assertEqual(judge_module.total_budget_seconds(1384, "cpp", count), floor)
                self.assertEqual(judge_module.case_seconds(1384, "python", count), 10)
                self.assertEqual(judge_module.case_seconds(1384, "pypy3", count), 4)
                self.assertEqual(judge_module.case_seconds(1384, "cpp", count), 4)
        with mock.patch.object(judge_module, "LIMITS_CACHE",
                               {"1": {"total_ms": None, "case_ms": 2000}}):
            self.assertEqual(judge_module.total_budget_seconds(1, "cpp", 5), 20)
        with mock.patch.object(judge_module, "LIMITS_CACHE", {"__missing__": True}):
            self.assertEqual(judge_module.total_budget_seconds(1, "python", 5), 20)

    def test_last_file_and_checker_cannot_exceed_total_budget(self):
        """用可控时钟复现最后一组超额；普通题、交互题和特判都不能漏检。"""
        original = judge_module.catalog_item(BOOK, PROBLEM)
        for mode in ("ordinary", "interactive", "checker"):
            with self.subTest(mode=mode):
                clock = [0.0]
                timeouts = []
                item = dict(original)
                if mode == "interactive":
                    item["interactor"] = "unused.py"
                if mode == "checker":
                    item["special_checker"] = "unused"

                def run(command, **kwargs):
                    timeouts.append(kwargs["timeout"])
                    clock[0] += 0.3 if mode == "checker" else 0.6
                    answer = str(sum(map(int, kwargs["stdin"].split()))) + "\n"
                    return subprocess.CompletedProcess(command, 0, answer.encode(), b"")

                def interact(*args, **kwargs):
                    timeouts.append(kwargs["wall_timeout"])
                    clock[0] += 0.6
                    return {"outcome": "accepted", "memory_kb": 1, "time_ms": 600}

                def check(*args):
                    clock[0] += 0.3
                    return True

                with mock.patch.object(judge_module, "catalog_item", return_value=item), \
                     mock.patch.object(judge_module, "prepare_program", return_value=(["unused"], None)), \
                     mock.patch.object(judge_module, "total_budget_seconds", return_value=1), \
                     mock.patch.object(judge_module.time, "perf_counter", side_effect=lambda: clock[0]), \
                     mock.patch.object(judge_module, "_run", side_effect=run), \
                     mock.patch.object(judge_module, "run_interactive", side_effect=interact), \
                     mock.patch.object(judge_module, "special_output_matches", side_effect=check):
                    result = judge(BOOK, PROBLEM, "python", SUM_SOURCE)
                self.assertEqual(result["status"], "Time Limit Exceeded")
                self.assertEqual(result["case"], 2)
                self.assertIn("总预算", result["message"])
                self.assertAlmostEqual(timeouts[0], 1)
                self.assertAlmostEqual(timeouts[1], 0.4)

    def test_remaining_budget_interrupts_a_running_file(self):
        slow = "import time\ntime.sleep(2)\nprint(3)\n"
        with mock.patch.object(judge_module, "total_budget_seconds", return_value=0.15):
            started = time.perf_counter()
            result = judge(BOOK, PROBLEM, "python", slow)
            elapsed = time.perf_counter() - started
        self.assertEqual(result["status"], "Time Limit Exceeded")
        self.assertIn("总预算", result["message"])
        self.assertLess(elapsed, 1.5, "不能等到单文件的 5 秒护栏才停止")

    def test_per_problem_limit_is_capped(self):
        """上限：65536ms 那种题不能真给 65 秒，否则一次提交就能占住服务器。"""
        with mock.patch.object(judge_module, "LIMITS_CACHE",
                               {"1": {"total_ms": 65536, "case_ms": None}}):
            self.assertEqual(judge_module.case_seconds(1, "python", 21), judge_module.CASE_CAP_S)
            self.assertLessEqual(judge_module.total_budget_seconds(1, "python", 21),
                                 judge_module.TOTAL_HARD_CAP_S)

    def test_unknown_problem_falls_back_to_the_floor_not_to_zero(self):
        """查不到限时必须退回 4s，不能因为查不到就变严 —— 缺数据不该罚提交者。"""
        with mock.patch.object(judge_module, "LIMITS_CACHE", {"__missing__": True}):
            self.assertEqual(judge_module.case_seconds(99999, "python", 1), 4)
        with mock.patch.object(judge_module, "LIMITS_CACHE", {"1": {"total_ms": None, "case_ms": None}}):
            self.assertEqual(judge_module.case_seconds(1, "python", 1), 4)

    def test_per_case_limit_wins_over_the_total(self):
        """页面上「总时间限制」是整次的量，「单个测试点时间限制」才是每组的。

        判题器逐组跑，两者都给时必须用单点值（203 道题两者都给，如 30313 是 10000/1000）。
        用错会把每组放宽到整次的额度。
        """
        with mock.patch.object(judge_module, "LIMITS_CACHE",
                               {"1": {"total_ms": 10000, "case_ms": 6000}}):
            # 单点 6000ms × C++ 倍率 1 = 6 秒；若误用总限时会变成 10 秒
            self.assertEqual(judge_module.case_seconds(1, "cpp", 1), 6)

    def test_interpreted_languages_get_their_multiplier(self):
        """题面那个数字是给 C/C++ 的：Python ×10、PyPy3 ×3（人 2026-07-27 给出）。

        漏掉倍率就是拿 C++ 的尺子量 Python —— 我第一版漏了，于是把 18250「实现慢」
        误判成了「数据太重」，还据此写了一份打回。
        """
        with mock.patch.object(judge_module, "LIMITS_CACHE",
                               {"1": {"total_ms": 10000, "case_ms": None}}):
            cpp = judge_module.total_budget_seconds(1, "cpp", 1)
            pypy = judge_module.total_budget_seconds(1, "pypy3", 1)
            python = judge_module.total_budget_seconds(1, "python", 1)
        self.assertEqual(cpp, 10)
        self.assertEqual(pypy, 30)
        self.assertEqual(python, 100)
        # 未知语言不得凭空获得倍率
        with mock.patch.object(judge_module, "LIMITS_CACHE",
                               {"1": {"total_ms": 10000, "case_ms": None}}):
            self.assertEqual(judge_module.total_budget_seconds(1, "rust", 1), 10)

    def test_whole_submission_has_a_wall_clock_budget(self):
        """新加的总预算：放宽单组的同时，整次提交必须收住。

        改动前这一项实际上是无界的 —— 组数最多的一题有 150 组，150 × 5s = 750 秒。
        """
        self.assertLessEqual(judge_module.TOTAL_HARD_CAP_S, 600)
        slow = "import time\na, b = map(int, input().split())\ntime.sleep(0.2)\nprint(a + b)\n"
        with mock.patch.object(judge_module, "TOTAL_HARD_CAP_S", 0):
            result = judge(BOOK, PROBLEM, "python", slow)
        self.assertEqual(result["status"], "Time Limit Exceeded")
        self.assertIn("总预算", result["message"])
        # 预算够用时，同一份代码必须能过 —— 否则这条断言证明不了是预算起的作用
        self.assertEqual(judge(BOOK, PROBLEM, "python", slow)["status"], "Accepted")

    def test_child_environment_is_the_fixed_minimal_set(self):
        """子进程环境必须恰好是 {PATH, HOME}，且 PATH 是那份固定的最小集。

        用户代码就跑在这个子进程里，PATH 上多一个目录就是多一片可执行面。
        2026-07-26 修 pypy3 查找问题时曾有过「把解释器目录塞进子进程 PATH」的写法，
        改成解析绝对路径后就不必动 PATH 了 —— 这条把结果钉住。
        """
        seen = []
        real_run = judge_module.subprocess.run

        def spy(command, **kwargs):
            seen.append(kwargs.get("env"))
            return real_run(command, **kwargs)

        for language in ("python", "pypy3"):
            if language == "pypy3" and not shutil.which("pypy3"):
                continue
            with mock.patch.object(judge_module.subprocess, "run", spy):
                judge(BOOK, PROBLEM, language, SUM_SOURCE)
        self.assertTrue(seen)
        for env in seen:
            self.assertEqual(sorted(env), ["HOME", "PATH"])
            self.assertEqual(env["PATH"], "/usr/local/bin:/usr/bin:/bin")

    def test_interpreter_outside_the_child_path_still_runs(self):
        """解释器装在子进程 PATH 之外（比如 ~/.local/bin/pypy3）时也必须能判题。

        这条钉的是 Codex 在 `1bd4603` 抓到的真 bug：`shutil.which()` 查的是**本进程**的
        PATH，子进程拿的却是受限 PATH，两者不一致时裸名字会 FileNotFoundError；
        `judge()` 不接这个异常，服务端就变成 500 而不是给出判定。
        """
        real = shutil.which("pypy3") or shutil.which("python3")
        with tempfile.TemporaryDirectory() as folder:
            elsewhere = Path(folder) / "opt"
            elsewhere.mkdir()
            shim = elsewhere / "pypy3"         # 装在子进程 PATH 之外
            shim.symlink_to(real)
            empty = Path(folder) / "empty"
            empty.mkdir()
            # 子进程 PATH 里一个解释器都没有：只有把命令解析成绝对路径才跑得起来。
            # 少了这一层，本机 /usr/bin/pypy3 恰好在标准 PATH 上，裸名字照样能跑，
            # 这条用例就变成了测不出差别的假覆盖（2026-07-26 变异自检抓到过一次）。
            with mock.patch.object(judge_module, "CHILD_PATH", str(empty)), \
                 mock.patch.object(judge_module.shutil, "which", return_value=str(shim)):
                result = judge(BOOK, PROBLEM, "pypy3", SUM_SOURCE)
        self.assertEqual(result["status"], "Accepted", result)

    def test_run_defaults_to_five_second_wall_clock(self):
        import inspect
        self.assertEqual(inspect.signature(judge_module._run).parameters["timeout"].default, 5)

    def test_every_interpreter_goes_through_the_same_limits(self):
        """新增语言不能绕开 _limits：判题跑的每个子进程都必须带上它。"""
        calls = []
        real_run = judge_module.subprocess.run

        def spy(command, **kwargs):
            calls.append(kwargs.get("preexec_fn"))
            return real_run(command, **kwargs)

        for language in ("python", "pypy3", "cpp"):
            if language == "pypy3" and not shutil.which("pypy3"):
                continue
            calls.clear()
            with mock.patch.object(judge_module.subprocess, "run", spy):
                judge(BOOK, PROBLEM, language,
                      SUM_SOURCE if language != "cpp" else CPP_SOURCE)
            self.assertTrue(calls, language)
            for fn in calls:
                self.assertIsNotNone(fn, language)
                # 按题限时之后 preexec_fn 是个闭包，不再是 _limits 本身，所以不能比身份。
                # 改成**验行为**：把它调起来，三条限制必须一条不少地设上 —— 这比原来的
                # 身份断言更强，因为「叫 _limits」不等于「真的设了限制」。
                seen = {}
                with mock.patch.object(resource, "setrlimit", lambda k, v: seen.__setitem__(k, v)):
                    fn()
                self.assertEqual(sorted(seen), sorted([resource.RLIMIT_CPU, resource.RLIMIT_FSIZE,
                                                       resource.RLIMIT_AS]), language)
                self.assertEqual(seen[resource.RLIMIT_FSIZE], (2 * 1024 * 1024, 2 * 1024 * 1024))
                self.assertEqual(seen[resource.RLIMIT_AS], (768 * 1024 * 1024, 768 * 1024 * 1024))
                self.assertGreaterEqual(seen[resource.RLIMIT_CPU][0], judge_module.CASE_FLOOR_S)
                self.assertLessEqual(seen[resource.RLIMIT_CPU][0], judge_module.CASE_CAP_S)

    def test_run_sample_goes_through_the_same_limits(self):
        """「运行样例」也在跑不可信代码，沙箱一条都不能少。

        上一条测的是 judge()。T-010 加了第二条执行路径（/api/run → run_sample），
        它必须走同一个 _run —— 这个项目一路的教训是：标准立了但没有机械判据，
        等于没立。新开一条执行路径而不把它钉进契约，正是最容易漏的那种。
        """
        calls = []
        real_run = judge_module.subprocess.run

        def spy(command, **kwargs):
            calls.append(kwargs.get("preexec_fn"))
            return real_run(command, **kwargs)

        with mock.patch.object(judge_module.subprocess, "run", spy):
            result = judge_module.run_sample(BOOK, PROBLEM, "python", SUM_SOURCE, "1 2\n")
        self.assertEqual(result["status"], "OK", result)
        self.assertEqual(result["stdout"].strip(), "3")
        self.assertTrue(calls)
        for fn in calls:
            self.assertIsNotNone(fn)
            seen = {}
            with mock.patch.object(resource, "setrlimit", lambda k, v: seen.__setitem__(k, v)):
                fn()
            self.assertEqual(sorted(seen), sorted([resource.RLIMIT_CPU, resource.RLIMIT_FSIZE,
                                                   resource.RLIMIT_AS]))
            self.assertEqual(seen[resource.RLIMIT_FSIZE], (2 * 1024 * 1024, 2 * 1024 * 1024))
            self.assertEqual(seen[resource.RLIMIT_AS], (768 * 1024 * 1024, 768 * 1024 * 1024))
            self.assertGreaterEqual(seen[resource.RLIMIT_CPU][0], judge_module.CASE_FLOOR_S)
            self.assertLessEqual(seen[resource.RLIMIT_CPU][0], judge_module.CASE_CAP_S)

    def test_run_sample_child_environment_is_the_fixed_minimal_set(self):
        """子进程 env 必须恰好是 {PATH, HOME}，运行样例这条路径也一样。"""
        seen = []
        real_run = judge_module.subprocess.run

        def spy(command, **kwargs):
            if kwargs.get("preexec_fn") is not None:
                seen.append(kwargs.get("env"))
            return real_run(command, **kwargs)

        with mock.patch.object(judge_module.subprocess, "run", spy):
            judge_module.run_sample(BOOK, PROBLEM, "python", SUM_SOURCE, "1 2\n")
        self.assertTrue(seen)
        for env in seen:
            self.assertEqual(sorted(env), ["HOME", "PATH"], env)
            self.assertEqual(env["PATH"], judge_module.CHILD_PATH)


CPP_SOURCE = "#include <cstdio>\nint main(){int a,b;scanf(\"%d %d\",&a,&b);printf(\"%d\\n\",a+b);}\n"


class ToolchainProbeTests(unittest.TestCase):
    """查版本号不能把页面打崩。

    2026-07-27：`language_version("swift")` 直接 `subprocess.run(["swiftc", "--version"])`，
    本机没装 Swift 就抛 FileNotFoundError —— 提交页整个连接断掉（`RemoteDisconnected`），
    交接闸门连红三个提交没人发现。g++/gcc/clang 当时是同样的写法，只是本机恰好装了。
    """

    def test_missing_toolchain_never_raises(self):
        for language in ("python", "pypy3", "cpp", "c", "swift", "objc",
                         "csharp", "fsharp", "vbnet", "no-such-language"):
            judge_module.LANGUAGE_VERSION_CACHE.pop(language, None)
            with mock.patch.object(judge_module.shutil, "which", lambda _: None):
                try:
                    label = judge_module.language_version(language)
                except Exception as error:  # noqa: BLE001
                    self.fail(f"{language} 抛了 {type(error).__name__}：查版本号不该让页面打不开")
            self.assertIsInstance(label, str)
            self.assertTrue(label)
            judge_module.LANGUAGE_VERSION_CACHE.pop(language, None)

    def test_missing_toolchain_says_so(self):
        """标签要如实说「未安装」，不能装作探到了一个版本号。"""
        judge_module.LANGUAGE_VERSION_CACHE.pop("swift", None)
        with mock.patch.object(judge_module.shutil, "which", lambda _: None):
            self.assertIn("未安装", judge_module.language_version("swift"))
        judge_module.LANGUAGE_VERSION_CACHE.pop("swift", None)

    def test_probe_survives_a_toolchain_that_blows_up(self):
        """工具链在但跑起来就炸（权限、损坏）也不能把页面带走。"""
        def boom(*args, **kwargs):
            raise OSError("boom")
        with mock.patch.object(judge_module.shutil, "which", lambda x: "/usr/bin/" + x), \
             mock.patch.object(judge_module.subprocess, "run", boom):
            self.assertIsNone(judge_module._toolchain_probe("g++", "--version"))


class PyPy3Tests(unittest.TestCase):
    """PyPy3 档（人拍板 2026-07-26 加入；红线 1 已获签字）。"""

    @classmethod
    def setUpClass(cls):
        patcher = mock.patch.object(judge_module, "MIRROR", FIXTURE_MIRROR)
        patcher.start()
        cls.addClassCleanup(patcher.stop)

    @unittest.skipUnless(shutil.which("pypy3"), "本机没有 pypy3")
    def test_pypy3_accepts_a_correct_solution(self):
        result = judge(BOOK, PROBLEM, "pypy3", SUM_SOURCE)
        self.assertEqual(result["status"], "Accepted")
        self.assertEqual(result["cases"], 2)

    @unittest.skipUnless(shutil.which("pypy3"), "本机没有 pypy3")
    def test_pypy3_syntax_error_is_compile_error_not_runtime_error(self):
        # 语法检查交给 PyPy 自己：宿主 CPython 是 3.12、PyPy 是 3.9，两者语法能力不同，
        # 用宿主 compile() 代劳会把 CE 误判成 RE。
        result = judge(BOOK, PROBLEM, "pypy3", "def f(:\n    pass\n")
        self.assertEqual(result["status"], "Compile Error")

    @unittest.skipUnless(shutil.which("pypy3"), "本机没有 pypy3")
    def test_pypy3_runtime_error_stays_runtime_error(self):
        result = judge(BOOK, PROBLEM, "pypy3", "raise SystemExit(3)\n")
        self.assertEqual(result["status"], "Runtime Error")

    def test_missing_interpreter_is_reported_not_crashed(self):
        # 部署机上可能没装 pypy3：要给出可读状态，而不是抛异常或误判成 RE。
        with mock.patch.object(judge_module.shutil, "which", return_value=None):
            result = judge(BOOK, PROBLEM, "pypy3", SUM_SOURCE)
        self.assertEqual(result["status"], "Language Unavailable")
        self.assertIn("pypy3", result["message"])

    @unittest.skipUnless(shutil.which("pypy3"), "本机没有 pypy3")
    def test_pypy3_and_python3_are_actually_different_interpreters(self):
        # 这条防的是「加了语言其实还在跑 CPython」的假覆盖：
        # 让代码把自己的实现名打出来，两档必须给出不同的结果。
        source = "import sys\nprint(sys.implementation.name)\n"
        seen = {}
        real_run = judge_module.subprocess.run

        def spy(command, **kwargs):
            out = real_run(command, **kwargs)
            # command[0] 现在是绝对路径（见 judge.py 里解析 interpreter_path 的注释），
            # 所以按 basename 归类。
            name = Path(command[0]).name
            if name in ("python3", "pypy3") and "-c" not in command:
                seen[name] = out.stdout.decode().strip()
            return out

        for language in ("python", "pypy3"):
            with mock.patch.object(judge_module.subprocess, "run", spy):
                judge(BOOK, PROBLEM, language, source)
        self.assertEqual(seen.get("python3"), "cpython")
        self.assertEqual(seen.get("pypy3"), "pypy")


class SpecialJudgeTests(unittest.TestCase):
    """答案不唯一（逐题 checker.py）、交互题（逐题 interactor.py）、预设代码（preset_code.py）。

    2026-09-17 加。三条新路径都必须：①学生程序仍走 _limits 与 {PATH, HOME} 环境；
    ②判题器自身出错给 Judge Error，不冤枉学生；③「运行样例」给出同一个判定。
    """

    GUESS = """n = int(input())
lo, hi = 0, n
while True:
    mid = (lo + hi) // 2
    print("?", mid, flush=True)
    reply = int(input())
    if reply == 0:
        print("!", mid, flush=True)
        break
    if reply > 0:
        hi = mid - 1
    else:
        lo = mid + 1
"""

    @classmethod
    def setUpClass(cls):
        patcher = mock.patch.object(judge_module, "MIRROR", FIXTURE_MIRROR)
        patcher.start()
        cls.addClassCleanup(patcher.stop)

    def test_checker_accepts_any_correct_answer_and_explains_a_wrong_one(self):
        # 参考答案是 "5 5" / "3 4"，换一种同样正确的拆法必须 Accepted —— 这正是精确比对做不到的
        self.assertEqual(judge(BOOK, "SPLIT", "python", "n = int(input())\nprint(1, n - 1)\n")["status"],
                         "Accepted")
        wrong = judge(BOOK, "SPLIT", "python", "print(1, 1)\n")
        self.assertEqual((wrong["status"], wrong["case"]), ("Wrong Answer", 1))
        self.assertEqual(wrong["message"], "两数之和不等于 n")
        self.assertEqual(judge(BOOK, "SPLIT", "python", "print('x')\n")["status"], "Wrong Answer")

    def test_broken_checker_is_a_judge_error_not_a_wrong_answer(self):
        result = judge(BOOK, "BADCHECK", "python", "print(5, 5)\n")
        self.assertEqual(result["status"], "Judge Error")
        self.assertIn("不是你的问题", result["message"])

    def test_interactive_verdicts(self):
        self.assertEqual(judge(BOOK, "GUESS", "python", self.GUESS)["status"], "Accepted")
        cpp = ('#include <iostream>\nint main(){int n;std::cin>>n;int lo=0,hi=n;while(1){int m=(lo+hi)/2;'
               'std::cout<<"? "<<m<<std::endl;int r;std::cin>>r;if(!r){std::cout<<"! "<<m<<std::endl;return 0;}'
               'if(r>0)hi=m-1;else lo=m+1;}}\n')
        self.assertEqual(judge(BOOK, "GUESS", "cpp", cpp)["status"], "Accepted")
        linear = "n = int(input())\nfor i in range(n + 1):\n    print('?', i, flush=True)\n    if input() == '0':\n        print('!', i, flush=True)\n        break\n"
        wrong = judge(BOOK, "GUESS", "python", linear)
        self.assertEqual((wrong["status"], wrong["case"], wrong["message"]),
                         ("Wrong Answer", 1, "询问超过 15 次"))
        crash = judge(BOOK, "GUESS", "python", "n = int(input())\nraise SystemExit(3)\n")
        self.assertEqual(crash["status"], "Runtime Error")
        spin = judge(BOOK, "GUESS", "python", "n = int(input())\nwhile True:\n    pass\n")
        self.assertEqual(spin["status"], "Time Limit Exceeded")
        # 等输入却没先 flush：双方都在等，只能靠墙钟收场
        with mock.patch.object(judge_module, "case_seconds", return_value=1):
            stuck = judge(BOOK, "GUESS", "python", "import sys\nn = sys.stdin.readline()\nsys.stdout.write('? 1\\n')\nsys.stdin.readline()\n")
        self.assertEqual(stuck["status"], "Time Limit Exceeded")
        self.assertIn("flush", stuck["message"])

    def test_interactive_exit_order_survives_delayed_polling(self):
        wait4 = judge_module.os.wait4

        def delayed_wait4(pid, options):
            if options == os.WNOHANG:
                time.sleep(0.05)
            return wait4(pid, options)

        with mock.patch.object(judge_module.os, "wait4", delayed_wait4):
            crash = judge(BOOK, "GUESS", "python", "input()\nraise SystemExit(3)\n")
            self.assertEqual(crash["status"], "Runtime Error", crash)
            wrong = judge(BOOK, "GUESS", "python", "input()\nprint('! -1', flush=True)\ninput()\n")
            self.assertEqual(wrong["status"], "Wrong Answer", wrong)

    def test_interactive_jury_eof_before_exit_does_not_blame_the_student(self):
        # 交互器必须等学生stdout的EOF才退出；因此学生崩溃时poll仍显示交互器存活。
        # 学生的EOFError却是交互器先关闭输出造成的，不能据此把WA/Judge Error改成RE。
        for exit_code, expected in ((42, "wrong"), (3, "judge_error"), (0, "re")):
            with self.subTest(exit_code=exit_code), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                (work / "student.py").write_text("print('! -1', flush=True)\ninput()\n")
                (work / "interactor.py").write_text(
                    "import os, sys\nsys.stdin.readline()\n"
                    "os.close(1)\nsys.stdin.read()\n"
                    f"os._exit({exit_code})\n")
                with mock.patch.object(judge_module, "MIRROR", work):
                    result = judge_module.run_interactive(
                        [judge_module._trusted_python(), "-I", str(work / "student.py")],
                        "interactor.py", b"", b"", work, 1,
                        768 * 1024 * 1024, 2 * 1024 * 1024)
                self.assertEqual(expected, result["outcome"], result)
                self.assertEqual(1, result["student_returncode"], result)
                self.assertIn("EOFError", result["stderr"])

    def test_interactive_student_process_keeps_the_sandbox_contract(self):
        seen = []
        real_popen = judge_module.subprocess.Popen

        def spy(command, **kwargs):
            seen.append((command, kwargs.get("env"), kwargs.get("preexec_fn")))
            return real_popen(command, **kwargs)

        with mock.patch.object(judge_module.subprocess, "Popen", spy):
            self.assertEqual(judge(BOOK, "GUESS", "python", self.GUESS)["status"], "Accepted")
        self.assertTrue(seen)
        for command, env, preexec in seen:
            self.assertEqual(sorted(env), ["HOME", "PATH"])
            self.assertEqual(env["PATH"], "/usr/local/bin:/usr/bin:/bin")
            self.assertIn("-I", command)
            limits = {}
            with mock.patch.object(resource, "setrlimit", lambda k, v: limits.__setitem__(k, v)):
                preexec()
            self.assertEqual(limits[resource.RLIMIT_FSIZE], (2 * 1024 * 1024, 2 * 1024 * 1024))
            self.assertEqual(limits[resource.RLIMIT_AS], (768 * 1024 * 1024, 768 * 1024 * 1024))
            self.assertLessEqual(limits[resource.RLIMIT_CPU][0], judge_module.CASE_CAP_S)

    def test_checker_process_keeps_the_sandbox_contract(self):
        seen = []
        real_run = judge_module.subprocess.run

        def spy(command, **kwargs):
            seen.append((command, kwargs.get("env"), kwargs.get("preexec_fn")))
            return real_run(command, **kwargs)

        with mock.patch.object(judge_module.subprocess, "run", spy):
            judge(BOOK, "SPLIT", "python", "n = int(input())\nprint(1, n - 1)\n")
        checker_calls = [row for row in seen if any(str(part).endswith("checker.py") for part in row[0])]
        self.assertTrue(checker_calls)
        for _command, env, preexec in checker_calls:
            self.assertEqual(sorted(env), ["HOME", "PATH"])
            self.assertIsNotNone(preexec)

    def test_run_sample_reports_the_checker_and_interactor_verdicts(self):
        ok = judge_module.run_sample(BOOK, "SPLIT", "python", "n = int(input())\nprint(2, n - 2)\n", "10\n")
        self.assertEqual((ok["status"], ok["checker"]["ok"]), ("OK", True))
        custom = judge_module.run_sample(BOOK, "SPLIT", "python", "n = int(input())\nprint(2, n - 2)\n", "99\n")
        self.assertIsNone(custom["checker"]["ok"])                 # 没有参考答案的输入不判
        guess = judge_module.run_sample(BOOK, "GUESS", "python", self.GUESS, "1000 377\n")
        self.assertEqual(guess["interactive"]["verdict"], "Accepted")
        self.assertIn("< 1000", guess["stdout"])
        self.assertIn("> ! 377", guess["stdout"])
        broken = judge_module.run_sample(BOOK, "GUESS", "python", self.GUESS, "not numbers\n")
        self.assertEqual(broken["interactive"]["verdict"], "Judge Error")

    def test_preset_code_is_prepended_and_python_only(self):
        self.assertEqual(judge(BOOK, "PRESET", "python", "print(secret)\n")["status"], "Accepted")
        self.assertEqual(judge_module.run_sample(BOOK, "PRESET", "python", "print(secret)\n", "\n")["stdout"], "42\n")
        refused = judge(BOOK, "PRESET", "cpp", "int main(){}\n")
        self.assertEqual(refused["status"], "Language Unavailable")
