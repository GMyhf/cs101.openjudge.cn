#!/usr/bin/env python3
"""把私有题库（server.PRIVATE_BOOKS）里的题写进私有 catalog。

私有题不是抓来的，没有 OpenJudge 全局题号，catalog 条目与 test_cases 由这里写。
2026-12-07 起私有题全部放在 `data/private/`（私有仓库 GMyhf/cs101-private 的克隆，
公开仓库里 gitignore，见 judge.private_mirror），**一个字节都不进公开仓库**：
数据在 `data/private/tests/<题库>/<题号>_made/data/`，题面在 `data/private/pages/<题库>__<题号>.html`，
条目写进 `data/private/catalog.json`，路径相对 `data/private/`。

    python3 tools/activate_private_problems.py private 1000000
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
PRIVATE = ROOT / "data" / "private"
CATALOG = PRIVATE / "catalog.json"
sys.path.insert(0, str(ROOT / "scripts"))
from index_tests import JUDGE_HOOK_FILES  # noqa: E402


def cases_for(book: str, problem_id: str):
    root = PRIVATE / "tests" / book / f"{problem_id}_made"
    if not (root / "producecase.py").is_file() or not any(
            (root / name).is_file() for name in ("samplecode.py", "samplecode.cpp")):
        raise ValueError(f"{book}/{problem_id}: 缺 producecase.py 或 samplecode")
    if not (PRIVATE / "pages" / f"{book}__{problem_id}.html").is_file():
        raise ValueError(f"{book}/{problem_id}: 缺题面 data/private/pages/{book}__{problem_id}.html")
    data = root / "data"
    count = len(list(data.glob("*.in")))
    cases = []
    for index in range(count):
        input_path, output_path = data / f"{index}.in", data / f"{index}.out"
        if not input_path.is_file() or not output_path.is_file():
            raise ValueError(f"{book}/{problem_id}: 第 {index} 组不成对")
        cases.append({"input": str(input_path.relative_to(PRIVATE)),
                      "output": str(output_path.relative_to(PRIVATE))})
    if not cases or len({(PRIVATE / case["input"]).read_bytes() for case in cases}) != count:
        raise ValueError(f"{book}/{problem_id}: 没有数据或输入有重复")
    return root, cases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("book", help="私有题库名，如 private")
    parser.add_argument("problem", nargs="+", help="题号")
    options = parser.parse_args()
    if not PRIVATE.is_dir():
        raise SystemExit("没有 data/private/：先 git clone git@github.com:GMyhf/cs101-private.git data/private")
    catalog = (json.loads(CATALOG.read_text(encoding="utf-8")) if CATALOG.is_file()
               else {"problems": []})
    rows = {(item.get("book"), item.get("id")): item for item in catalog["problems"]}
    for problem_id in options.problem:
        root, cases = cases_for(options.book, problem_id)
        row = rows.get((options.book, problem_id))
        if row is None:
            row = {"book": options.book, "id": problem_id}
            catalog["problems"].append(row)
        row.update({"path": f"/{options.book}/{problem_id}/", "source": "private",
                    "tests": True, "test_count": len(cases), "test_cases": cases})
        # 与 scripts/index_tests.py 的 JUDGE_HOOK_FILES 同一口径
        for field, name in JUDGE_HOOK_FILES.items():
            if (root / name).is_file():
                row[field] = (json.loads((root / name).read_text(encoding="utf-8"))
                              if field in {"code_languages", "sample_cases"}
                              else str((root / name).relative_to(PRIVATE)))
            else:
                row.pop(field, None)
    catalog["count"] = len(catalog["problems"])
    # 与 index_tests.py 一致：规范 JSON 产物末尾没有换行
    CATALOG.write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"activated {len(options.problem)} problems in {options.book}")


if __name__ == "__main__":
    main()
