"""数算 2026 第 3 章练习 A 滑动窗口：确定性数据、逐项输入契约与独立 oracle。

本仓库自写；参考解见同目录 samplecode.py。原题页面没有输入输出格式，按 POJ 2823 补全。
判题器输出上限 2MiB，所以 n 取满 10^6 的组让 k 接近 n，窗口数（输出长度）受控。
"""
import importlib.util
import random
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('reference_' + HERE.name, HERE / 'samplecode.py')
reference = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reference)

SAMPLE_IN = '8 3\n1 3 -1 -3 5 3 6 7\n'
SAMPLE_OUT = '-1 -3 -3 -3 3 3\n3 3 5 5 6 7\n'
POS = re.compile(r'[1-9][0-9]*')
INT = re.compile(r'0|-?[1-9][0-9]*')
LO, HI = -2**31, 2**31 - 1


def valid(text):
    """题面：第一行 n k（1 <= k <= n <= 10^6），第二行 n 个整数，单个空格分隔。
    题面没给元素范围，本站约定在 32 位有符号整数内（十进制、无前导零、无 -0）。"""
    if not text.endswith('\n'):
        return False
    lines = text[:-1].split('\n')
    if len(lines) != 2:
        return False
    head = lines[0].split(' ')
    if len(head) != 2 or not all(POS.fullmatch(t) for t in head):
        return False
    n, k = map(int, head)
    if not 1 <= k <= n <= 10**6:
        return False
    tokens = lines[1].split(' ')
    if len(tokens) != n:
        return False
    for tok in tokens:
        if not INT.fullmatch(tok) or not LO <= int(tok) <= HI:
            return False
    return True


def oracle(text):
    """不用单调队列：稀疏表 O(1) 区间最值。只核小规模组（n <= 2*10^5）。"""
    data = text.split()
    n, k = int(data[0]), int(data[1])
    if n > 2 * 10**5:
        return None
    a = list(map(int, data[2:2 + n]))
    res = []
    for f in (min, max):
        table = [a]
        j = 1
        while 2 * j <= k:
            prev = table[-1]
            table.append([f(prev[i], prev[i + j]) for i in range(len(prev) - j)])
            j *= 2
        top, span = table[-1], j       # j 是不超过 k 的最大 2 的幂
        res.append(' '.join(str(f(top[i], top[i + k - span])) for i in range(n - k + 1)))
    return '\n'.join(res) + '\n'


def render(k, a):
    return f'{len(a)} {k}\n' + ' '.join(map(str, a)) + '\n'


def cases(seed):
    rng = random.Random(1000016 + seed)
    yield SAMPLE_IN
    yield render(1, [5])                                       # n = k = 1
    yield render(1, [3, -1, 4, -1, 5, -9, 2, 6])               # k = 1：最小值、最大值都是自身
    yield render(6, [2, 7, 1, 8, 2, 8])                        # k = n：只有一个窗口
    yield render(3, [4] * 10)                                  # 全部相等（出队条件 >= 与 > 的取舍）
    yield render(4, list(range(1, 21)))                        # 严格递增：最小值总在窗口左端，逐步滑出
    yield render(4, list(range(20, 0, -1)))                    # 严格递减：最大值总在左端
    # 窗口最值恰好在左端、下一步就滑出：出队写成 < i-k 会多留一步
    yield render(3, [1, 9, 9, 9, 2, 9, 9, 9, 3, 9, 9, 9, 0, 9])
    yield render(2, [LO, HI, LO, HI, 0, -1, 1, HI, LO])         # 32 位上下界、负数
    yield render(5, [0, 0, -1, 0, 0, 1, 0, 0, -1, -1, 1, 1])  # 0 与负数混排、重复的最值
    yield render(3, [rng.randint(-10, 10) for _ in range(30)])
    yield render(7, [rng.randint(-100, 100) for _ in range(200)])
    yield render(50, [rng.randint(LO, HI) for _ in range(1000)])
    yield render(1000, [rng.randint(-10**9, 10**9) for _ in range(20000)])
    zig = [(i % 7) * (1 if i % 2 else -1) for i in range(50000)]
    yield render(13, zig)                                      # 周期性锯齿
    yield render(1, [rng.randint(-9, 9) for _ in range(100000)])   # k = 1，窗口最多
    yield render(150001, list(range(10**9, 10**9 - 200000, -1)))   # n = 2*10^5 递减：最小值队列每步清空
    yield render(150001, list(range(-10**9, -10**9 + 200000)))     # 递增：最大值队列每步清空
    yield render(900001, [rng.randint(0, 9999) for _ in range(10**6)])            # n 取满 10^6
    yield render(999000, [rng.randint(-99, 99) for _ in range(10**6)])            # n 取满、k 接近 n
    yield render(10**6, [(i * 7919) % 1000003 - 500000 for i in range(10**6)])    # k = n = 10^6


def generate(number, seed):
    """固定种子；number 选择边界形状，seed 控制内容。"""
    return list(cases(seed))[number % 21]


def build():
    data = HERE / 'data'
    data.mkdir(exist_ok=True)
    seen = set()
    for i, text in enumerate(cases(1)):
        assert valid(text), (i, text[:200])
        assert text not in seen, i
        seen.add(text)
        answer = reference.solve(text)
        expected = oracle(text)
        if expected is not None:
            assert answer == expected, (i, answer[:200], expected[:200])
        if i == 0:
            assert text == SAMPLE_IN and answer == SAMPLE_OUT, answer
        assert len(answer.encode()) < 2 * 1024 * 1024, (i, len(answer))
        (data / f'{i}.in').write_text(text, encoding='utf-8')
        (data / f'{i}.out').write_text(answer, encoding='utf-8')
    assert len(seen) == 21
    print(HERE.name, '21 组，样例与独立 oracle 通过')


if __name__ == '__main__':
    build()
