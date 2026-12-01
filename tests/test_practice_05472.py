"""按树状数组独立核对归并排序产出的答案。"""
import importlib.util
import json
import re
import unittest
from pathlib import Path

from tests.test_input_constraints import check_05472

ROOT = Path(__file__).resolve().parents[1]
MIRROR = ROOT / "data/openjudge"
MADE = MIRROR / "tests/4000-8210/05472_made"


def oracle(text):
    tokens = iter(map(int, text.split()))
    answers = []
    for n in tokens:
        if n == 0:
            break
        a = [next(tokens) for _ in range(n)]
        ranks = {v: i + 1 for i, v in enumerate(sorted(set(a)))}
        bit = [0] * (len(ranks) + 1)
        answer = 0
        for v in reversed(a):
            k = ranks[v] - 1
            while k:
                answer += bit[k]
                k -= k & -k
            k = ranks[v]
            while k < len(bit):
                bit[k] += 1
                k += k & -k
        answers.append(str(answer))
    return "\n".join(answers) + ("\n" if answers else "")


class Practice05472Tests(unittest.TestCase):
    def test_sample_and_all_active_outputs(self):
        page = (MIRROR / "pages/practice__05472.html").read_text()
        self.assertIn("05472:求逆序对数", page)
        self.assertRegex(page, r"全局题号\s*</dt>\s*<dd>5472</dd>")
        samples = re.findall(r"<pre>(.*?)</pre>", page, re.S)
        self.assertEqual(oracle(samples[0]).strip(), samples[1].strip())
        catalog = json.loads((MIRROR / "catalog.json").read_text())
        row = next(p for p in catalog["problems"] if (p["book"], p["id"]) == ("practice", "05472"))
        self.assertEqual(row["global_number"], 5472)
        self.assertEqual(row["test_count"], 21)
        arrays = []
        for case in row["test_cases"]:
            text = (MIRROR / case["input"]).read_text()
            self.assertIsNone(check_05472(text))
            self.assertEqual(oracle(text), (MIRROR / case["output"]).read_text())
            lines = text.splitlines()
            arrays.extend(list(map(int, lines[i].split())) for i in range(1, len(lines), 2))
        self.assertTrue(any(len(a) == 20000 and a == sorted(a, reverse=True) and len(set(a)) == 20000 for a in arrays))
        self.assertTrue(any(len(a) == 20000 and len(set(a)) == 1 for a in arrays))
        self.assertTrue(any(min(a) < 0 for a in arrays))

    def test_contract_rejects_malformed_inputs(self):
        for text in ("1\n2\n", "20001\n1\n0\n", "2\n1\n0\n", "0\n1\n2\n"):
            self.assertIsNotNone(check_05472(text))

    def test_generator_reproduces_every_input(self):
        spec = importlib.util.spec_from_file_location("produce_05472", MADE / "producecase.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.solve(module.SAMPLE), module.SAMPLE_OUT)
        for i in range(21):
            text = module.SAMPLE if i == 0 else module.generate(5472, i)
            self.assertTrue(module.valid(text))
            self.assertEqual(text, (MADE / "data" / f"{i}.in").read_text())
