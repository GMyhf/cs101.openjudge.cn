#!/usr/bin/env python3
"""handoff.py — 把一方的 git 改动整理成给另一方 AI 的 review 输入包。

用法:
  python3 tools/handoff.py --from claude --to codex
  python3 tools/handoff.py --from claude --to codex --base main
  python3 tools/handoff.py --from codex --to claude --range HEAD~3..HEAD --verify
  python3 tools/handoff.py --from claude --stdout        # 打印而不写文件
  python3 tools/handoff.py --verify                      # 只跑验证（测试套件 + 语法检查）

参数:
  --from <name>   交接方（claude|codex），默认 claude
  --to <name>     接收方，默认取另一方
  --base <ref>    审查 <ref>..HEAD 的全部改动
  --range <a..b>  显式 git range，优先级高于 --base
  --out <path>    输出路径，默认 collab/review-input.md
  --verify        附带运行语法验证并写进包里；单独使用（无生成动作时也会生成）
  --jobs <n>      --verify 同时跑几步，默认核数减一、最多 4；查偶发失败时用 --jobs 1
  --records-only <ref>  从 ref 到工作区只动了 CHANGELOG.md / collab/*.md 时退出码 0，否则 1
  --stdout        打印到 stdout，不写文件

无 --base/--range 时自动推断：工作区有未提交改动 → 对比 HEAD；否则 → HEAD~1..HEAD。
只用 Python 标准库 + git，无第三方依赖。移植自 Redmoon 的 tools/handoff.mjs。
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COLLAB = ROOT / "collab"
OTHER = {"claude": "codex", "codex": "claude"}
MAX_DIFF_BYTES = 200_000  # 超过则截断，避免生成一个没法读的巨文件

CHECKLIST = """## Review 检查清单（本项目红线）

- [ ] **判题沙箱**：`judge.py` 的资源限制（CPU/文件/内存）、`env` 白名单、`python3 -I`、临时目录隔离是否原样还在？新语言/新路径有没有绕开 `_run`？
- [ ] **认证边界**：`/api/submit` 是否仍要求登录？新端点有没有想过要不要认证？管理员口令是否只来自环境变量或未跟踪的 `data/.admin_password`——**diff 里绝不能出现任何口令**？
- [ ] **路径安全**：静态文件是否仍有 `ROOT in file.parents` 防穿越？本地页面路由是否仍走题库名白名单正则？用户输入拼进路径的地方有没有新增？
- [ ] **SQL 与输入校验**：查询是否全部参数化？新的用户输入（用户名、题号、语言、代码）是否校验了类型、长度、字符集？
- [ ] **数据不入库**：`data/openjudge/tests/`、`data/*.db`、口令文件是否仍在 `.gitignore`？diff 里有没有混进抓取产物或二进制？
- [ ] **上游代理**：回源 `cs101.openjudge.cn` 是否仍只发生在 GET 兜底路径？有没有把本地 Cookie/凭据转发给上游？
- [ ] **极简风格**：是否引入了第三方依赖或框架？若有，PLAN 里有人拍板吗？
- [ ] **可回归**：`python3 tools/handoff.py --verify` 是否通过？交接记录里有没有真实的冒烟结论？"""


def git(args, soft=False):
    try:
        return subprocess.run(
            ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.rstrip("\n")
    except subprocess.CalledProcessError:
        if soft:
            return ""
        raise


def resolve_range(opts):
    if opts.range:
        return opts.range, "range"
    if opts.base:
        return f"{opts.base}..HEAD", "range"
    dirty = git(["status", "--porcelain"], soft=True)
    if dirty:
        return "HEAD", "worktree"  # git diff HEAD == 未提交(已跟踪)改动
    has_parent = git(["rev-parse", "--verify", "--quiet", "HEAD~1"], soft=True)
    if not has_parent:
        return "HEAD", "worktree"
    return "HEAD~1..HEAD", "range"


def collect(opts):
    rng, mode = resolve_range(opts)
    diff_args = ["diff", "HEAD"] if mode == "worktree" else ["diff", rng]
    data = {
        "range": rng,
        "mode": mode,
        "diff_args": diff_args,
        "branch": git(["rev-parse", "--abbrev-ref", "HEAD"], soft=True),
        "head_sha": git(["rev-parse", "--short", "HEAD"], soft=True),
        "stat": git([*diff_args, "--stat"], soft=True),
        "name_status": git([*diff_args, "--name-status"], soft=True),
        "untracked": git(["ls-files", "--others", "--exclude-standard"], soft=True),
        "log": git(["log", "--oneline", "--no-decorate", rng], soft=True) if mode == "range" else "",
    }
    diff = git(diff_args, soft=True)
    data["truncated"] = len(diff.encode()) > MAX_DIFF_BYTES
    if data["truncated"]:
        diff = diff.encode()[:MAX_DIFF_BYTES].decode(errors="replace")
    data["diff"] = diff
    return data


def read_notes(who):
    path = COLLAB / f"NOTES-{who}.md"
    return path.read_text(encoding="utf-8").strip() if path.is_file() else ""


def read_open_items():
    path = COLLAB / "PLAN.md"
    if not path.is_file():
        return ""
    # 抽出状态看板里非 Done 的任务行，给审查方一眼看到还在飞的任务
    rows = [
        line
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.lstrip().startswith("| T-") and "Done" not in line
    ]
    return "\n".join(rows)


def is_record(path):
    """只有这些文件算「纯记录」：没有任何测试或扫描读它们的内容来下判断。

    `collab/` 不能整个放行：里面三百多个 JSON 是 `full_sweep` 和单测的账本
    （`input-domains.json`、`valid-contracts.json`……），改错了只有闸门看得出来。
    """
    return path == "CHANGELOG.md" or re.fullmatch(r"collab/[^/]+\.md", path) is not None


def records_only(ref):
    """从 `ref` 到当前工作区（含未提交、未跟踪的文件）是不是只动了纯记录。

    拿不准一律答「不是」：没有改动、git 报错都要跑全套。
    `--no-renames` 不能省 —— 否则 `judge.py` 改名成 `collab/x.md` 只会报出新名字。
    """
    try:
        changed = git(["diff", "--name-only", "--no-renames", "-z", ref, "--"])
        changed += "\0" + git(["ls-files", "--others", "--exclude-standard", "-z"])
    except subprocess.CalledProcessError:
        return False
    paths = [path for path in changed.split("\0") if path]
    return bool(paths) and all(is_record(path) for path in paths)


def default_jobs():
    """留一个核给判题子进程和系统；最多 4 路，再多也快不过最慢的那一步（full_sweep）。"""
    return max(1, min(4, (os.cpu_count() or 2) - 1))


def verify_steps():
    """闸门的全部步骤。单元测试一个文件一步，好让它们并行跑。"""
    steps = [["python3", "-m", "unittest", "discover", "-s", "tests", "-p", path.name]
             for path in sorted((ROOT / "tests").glob("test_*.py"))]
    py_files = sorted(
        str(p.relative_to(ROOT))
        for p in [*ROOT.glob("*.py"), *(ROOT / "scripts").glob("*.py"), *(ROOT / "tools").glob("*.py")]
    )
    steps.append(["python3", "-m", "py_compile", *py_files])
    # 跨批次返工欠账：单元测试只验函数本身，验不了「这个仓库里还欠着谁」。
    # round13 的教训——当轮 20 题自检全绿，而上一轮留下的三条返工一组没动，
    # 因为 self_audit.failed 管的是当轮，管不到跨轮欠账。
    if (ROOT / "tools" / "check_pending_rework.py").is_file():
        steps.append(["python3", "tools/check_pending_rework.py"])
    # 全库横扫：每轮复核问的是「这一轮怎么样」，而缺陷的范围是「这个仓库」。
    # 2026-07-27 收官时临时扫了一遍，捞出两条挂了很久的（4140、15291）——
    # 那次是碰巧想起来做的，不是流程的一部分。现在是了。
    if (ROOT / "tools" / "full_sweep.py").is_file():
        steps.append(["python3", "tools/full_sweep.py"])
    # 前端 JS 现在只内联在 server.py 的页面模板里（T-010 删掉了没人引用的 app.js/style.css）。
    # 语法由 tests/test_server.py 的两条 node 用例真跑一遍页面里的编辑器代码来保证，
    # 比 `node --check` 一个死文件强得多。
    for asset in sorted((ROOT / "static").glob("*.js")) if (ROOT / "static").is_dir() else []:
        if shutil.which("node"):
            steps.append(["node", "--check", str(asset.relative_to(ROOT))])
    return steps


def run_step(step):
    """跑一步，返回 (是否通过, 输出, 用例数, 跳过数, 秒数)。"""
    started = time.monotonic()
    proc = subprocess.run(step, cwd=ROOT, capture_output=True, text=True)
    output = proc.stdout + proc.stderr
    ok, ran, skipped = proc.returncode == 0, 0, 0
    if "unittest" in step:
        found = re.findall(r"^Ran (\d+) tests? in", output, re.M)
        ran = int(found[-1]) if found else 0
        found = re.findall(r"^OK \(.*?skipped=(\d+)", output, re.M)
        skipped = int(found[-1]) if found else 0
        # 3.12 之前一条用例都没找到也返回 0，那样整个文件会悄悄漏跑。
        ok = ok and ran > 0
    return ok, output, ran, skipped, time.monotonic() - started


def run_verify(jobs=None):
    """并行跑回归测试、语法检查、返工检查和全库横扫；一步不过就算不过。"""
    steps = verify_steps()
    # 最慢的先开跑，免得别的都完了还在等它。
    slow = ("tools/full_sweep.py", "test_server.py", "test_expected_outputs.py", "test_judge.py")
    rank = {name: index for index, name in enumerate(slow)}
    order = sorted(range(len(steps)), key=lambda i: rank.get(steps[i][-1], len(slow)))
    with ThreadPoolExecutor(max_workers=jobs or default_jobs()) as pool:
        futures = {i: pool.submit(run_step, steps[i]) for i in order}
        results = [futures[i].result() for i in range(len(steps))]
    outputs, ran, skipped = [], 0, 0
    # 没过的排到最后：CI 失败时只摊开日志末尾，夹在中间就看不见了。
    for step, (ok, output, count, skips, seconds) in sorted(zip(steps, results), key=lambda row: not row[1][0]):
        label = " ".join(step if len(step) < 9 else [*step[:3], f"<{len(step) - 3} files>"])
        outputs.append(f"$ {label}\n{f'✅ ok（{seconds:.0f} 秒）' if ok else output + chr(10) + '❌ 未通过'}")
        ran, skipped = ran + count, skipped + skips
    failed = [" ".join(step[:8]) for step, result in zip(steps, results) if not result[0]]
    outputs.append(f"共 {ran} 条用例，跳过 {skipped} 条；"
                   + (f"{len(failed)} 步未通过：" + "；".join(failed) if failed else "全部步骤通过"))
    return not failed, "\n".join(outputs)


def build(opts, data, verify_result):
    to = opts.to or OTHER[opts.sender]
    lines = [f"# Review 输入包 · {opts.sender} → {to}", ""]
    lines += [
        "> 由 `tools/handoff.py` 自动生成，不入库。审查方读完请把意见写进 "
        f"`collab/NOTES-{to}.md`，并在 `collab/HANDOFF.md` 追加一条交接记录。",
        "",
        "## 概况",
        "",
        f"- 分支: `{data['branch']}` @ `{data['head_sha']}`",
        f"- 对比范围: `{data['range']}`（{'未提交改动 vs HEAD' if data['mode'] == 'worktree' else '提交区间'}）",
    ]
    if data["truncated"]:
        lines.append(
            f"- ⚠️ diff 超过 {MAX_DIFF_BYTES} 字节已截断，完整改动请用 `git {' '.join(data['diff_args'])}` 查看"
        )
    lines.append("")

    open_items = read_open_items()
    if open_items:
        lines += ["## PLAN 中未完成的任务", "", "```", open_items, "```", ""]
    if data["log"]:
        lines += ["## 本区间提交", "", "```", data["log"], "```", ""]

    lines += ["## 改动文件", "", "```", data["name_status"] or "(无跟踪改动)", "```"]
    if data["untracked"]:
        lines += ["", "未跟踪(新增未 add)文件：", "```", data["untracked"], "```"]
    lines.append("")

    if data["stat"]:
        lines += ["<details><summary>diffstat</summary>", "", "```", data["stat"], "```", "", "</details>", ""]

    notes = read_notes(opts.sender)
    if notes:
        lines += [f"## 交接方留言（NOTES-{opts.sender}.md）", "", notes, ""]

    if verify_result:
        ok, out = verify_result
        lines += [f"## 验证结果：{'✅ 通过' if ok else '❌ 失败'}", "", "```", out, "```", ""]

    lines += ["## 完整 Diff", "", "```diff", data["diff"] or "(空)", "```", "", CHECKLIST, ""]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(add_help=True, description="生成给另一方 AI 的 review 输入包")
    parser.add_argument("--from", dest="sender", default="claude", choices=["claude", "codex"])
    parser.add_argument("--to", choices=["claude", "codex"])
    parser.add_argument("--base")
    parser.add_argument("--range")
    parser.add_argument("--out")
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--jobs", type=int)
    parser.add_argument("--records-only", metavar="REF")
    parser.add_argument("--stdout", action="store_true")
    opts = parser.parse_args()

    if opts.records_only:
        only = records_only(opts.records_only)
        print("只改了记录文件，不用跑全套闸门" if only else "动了记录以外的文件（或无法判断），要跑全套闸门")
        sys.exit(0 if only else 1)

    # 只想跑验证时（无任何生成相关参数）快速返回
    only_verify = opts.verify and not any([opts.to, opts.base, opts.range, opts.out, opts.stdout]) and "--from" not in sys.argv
    verify_result = run_verify(opts.jobs) if opts.verify else None
    if only_verify:
        ok, out = verify_result
        print(out)
        sys.exit(0 if ok else 1)

    data = collect(opts)
    markdown = build(opts, data, verify_result)
    if opts.stdout:
        print(markdown)
        return
    out_path = (ROOT / opts.out) if opts.out else (COLLAB / "review-input.md")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(markdown, encoding="utf-8")
    rel = out_path.relative_to(ROOT)
    print(f"✅ 已生成 review 输入包: {rel}")
    print(f"   把它交给 {opts.to or OTHER[opts.sender]}，或让对方直接读这个文件。")
    if verify_result and not verify_result[0]:
        sys.exit(1)


if __name__ == "__main__":
    main()
