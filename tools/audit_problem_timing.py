#!/usr/bin/env python3
"""逐题复核参考解的单文件耗时，不修改数据、预算或上游配置。

例：python3 tools/audit_problem_timing.py practice 01384 \
    --reference python=data/openjudge/tests/1000-1999/1384_made/samplecode.py \
    --output /tmp/01384-timing.json
"""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import judge


def audit_problem(book, problem, references):
    """只保存判定、限制和耗时，不把隐藏输入、期望输出或源码写入报告。"""
    item = judge.catalog_item(book, problem)
    if not item or not item.get("test_cases"):
        raise ValueError("本地题库没有这道题的测试数据")
    match = re.search(r"(\d+)$", problem)
    number = int(match[1]) if match else None
    entries = []
    for language, source_path in references:
        language = language.lower()
        if language not in judge.LANGUAGE_TIME_MULTIPLIER:
            raise ValueError("未知语言：" + language)
        source_path = Path(source_path)
        source = source_path.read_bytes()
        limits = judge.execution_limits(number, language, len(item["test_cases"]),
                                        bool(item.get("interactor")))
        result = judge.judge(book, problem, language, source.decode("utf-8"), collect_case_times=True)
        timing = result.get("timing_audit", {})
        entries.append({"language": language, "reference": str(source_path),
                        "source_sha256": hashlib.sha256(source).hexdigest(), "limits": limits,
                        "verdict": {key: result[key] for key in ("status", "case", "cases", "time_ms")
                                    if key in result},
                        "timing_audit": timing,
                        "ready": result.get("status") == "Accepted" and timing.get("status") == "passed"})
    return {"book": book, "problem": problem, "test_files": len(item["test_cases"]),
            "required_max_case_ratio": 0.75, "references": entries,
            "ready": bool(entries) and all(entry["ready"] for entry in entries)}


def reference_arg(value):
    language, separator, path = value.partition("=")
    if not separator or not language or not path:
        raise argparse.ArgumentTypeError("参考解格式为 LANGUAGE=PATH")
    return language.lower(), Path(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("book")
    parser.add_argument("problem")
    parser.add_argument("--reference", action="append", type=reference_arg, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        report = audit_problem(args.book, args.problem, args.reference)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(text, encoding="utf-8")
    else:
        print(text, end="")
    return 0 if report["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
