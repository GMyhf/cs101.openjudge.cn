"""05472 自产数据：严格逆序、跨半区计数、多组清零和满规模输入。"""
import random
import re
import runpy
from pathlib import Path

solve = runpy.run_path(str(Path(__file__).with_name("samplecode.py")))["solve"]

SAMPLE = "5\n1 2 3 4 5\n5\n5 4 3 2 1\n1\n1\n0\n"
SAMPLE_OUT = "0\n10\n0\n"


def valid(text):
    """每组两行，1<=N<=20000，第二行 N 个整数；最后单行 0。值域题面未限定。"""
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        if not re.fullmatch(r"\d+", lines[i]):
            return False
        n = int(lines[i])
        if n == 0:
            return i == len(lines) - 1
        if not 1 <= n <= 20000 or i + 1 >= len(lines):
            return False
        row = lines[i + 1].split()
        if len(row) != n or any(not re.fullmatch(r"[+-]?\d+", v) for v in row):
            return False
        i += 2
    return False


def generate(number, seed):
    r = random.Random(number * 100 + seed)
    n = 20000 if seed >= 12 else seed * 13 + 1
    kind = (seed - 1) % 10
    if kind == 0:
        a = list(range(n))
    elif kind == 1:
        a = list(range(n, 0, -1))
    elif kind == 2:
        a = [seed] * n
    elif kind == 3:
        a = [i % 2 for i in range(n)]
    elif kind == 4:
        a = [r.randint(-3, 3) for _ in range(n)]
    elif kind == 5:
        a = list(range(n // 2, n)) + list(range(n // 2))
    elif kind == 6:
        a = list(range(n))
        a[0], a[-1] = a[-1], a[0]
    elif kind == 7:
        a = [r.randint(-10**9, 10**9) for _ in range(n)]
    elif kind == 8:
        a = sorted([r.randrange(100) for _ in range(n)], reverse=True)
    else:
        a = list(range(n))
        r.shuffle(a)
    rows = [a, [2, 2, 1], [seed], [-1, 0, -1, 0]]
    return "".join(f"{len(row)}\n" + " ".join(map(str, row)) + "\n" for row in rows) + "0\n"


def _build():
    cases = [SAMPLE] + [generate(5472, seed) for seed in range(1, 21)]
    assert len(set(cases)) == 21
    assert solve(SAMPLE) == SAMPLE_OUT
    data = Path(__file__).resolve().parent / "data"
    data.mkdir(exist_ok=True)
    for i, text in enumerate(cases):
        assert valid(text)
        (data / f"{i}.in").write_text(text, encoding="utf-8")
        (data / f"{i}.out").write_text(solve(text), encoding="utf-8")


if __name__ == "__main__":
    _build()
