"""数算 A 往年私有题：确定性数据、逐项输入契约与独立小规模 oracle。

本仓库自写；参考解出处见同目录 samplecode.py。大规模组另外经真判验证。
"""
import importlib.util
import random
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('reference_' + HERE.name, HERE / 'samplecode.py')
reference = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reference)

SAMPLE_IN = '2\n11\n1 2 18 3 3 19 2 3 6 5 4\n6\n1 2 3 4 5 6\n'
SAMPLE_OUT = '1 2 18 3 19 6 5 4\n1 2 3 4 5 6\n'
NUM = re.compile(r'0|[1-9][0-9]*')


def valid(text):
    """题面：第一行 T；每组一行 n（n <= 10^6）、一行 n 个数，空格分隔。
    题面没给 T 与数值的范围，本站数据约定 1 <= T <= 10、0 <= 数 <= 10^9（十进制、无前导零）。"""
    if not text.endswith('\n'):
        return False
    lines = text[:-1].split('\n')
    if not lines or not NUM.fullmatch(lines[0]):
        return False
    t = int(lines[0])
    if not 1 <= t <= 10 or len(lines) != 1 + 2 * t:
        return False
    for g in range(t):
        n_line, nums = lines[1 + 2 * g], lines[2 + 2 * g]
        if not NUM.fullmatch(n_line) or not 1 <= int(n_line) <= 10**6:
            return False
        tokens = nums.split(' ')
        if len(tokens) != int(n_line):
            return False
        for tok in tokens:
            if not NUM.fullmatch(tok) or int(tok) > 10**9:
                return False
    return True


def oracle(text):
    """不用哈希：按 (值, 下标) 排序取每个值的最小下标，再按下标排回原顺序。"""
    data = text.split()
    pos, out = 1, []
    for _ in range(int(data[0])):
        n = int(data[pos]); pos += 1
        a = data[pos:pos + n]; pos += n
        order = sorted(range(n), key=lambda i: (int(a[i]), i))
        first = [i for k, i in enumerate(order) if k == 0 or int(a[order[k - 1]]) != int(a[i])]
        out.append(' '.join(a[i] for i in sorted(first)))
    return '\n'.join(out) + '\n'


def render(groups):
    return f'{len(groups)}\n' + ''.join(f'{len(g)}\n' + ' '.join(map(str, g)) + '\n' for g in groups)


def cases(seed):
    rng = random.Random(1000012 + seed)
    yield SAMPLE_IN
    yield render([[7]])                                   # n = 1
    yield render([[3] * 5])                               # 全部相同
    yield render([[9, 8, 7, 6, 5, 4]])                    # 本来就不重复
    yield render([[1, 2, 3], [3, 2, 1]])                  # 每组要重新计数：不能跨组记“见过”
    yield render([[0, 0, 10, 0, 100], [0]])               # 0 与多位数，0 不能被当成“空”
    yield render([[5, 1, 5, 2, 5, 3, 5, 4]])              # 重复的数穿插在中间
    yield render([[4, 3, 2, 1, 1, 2, 3, 4]])              # 不能排序去重（会丢掉原顺序）
    yield render([[rng.randrange(10) for _ in range(rng.randint(10, 40))] for _ in range(3)])
    yield render([[rng.randrange(100) for _ in range(60)] for _ in range(10)])   # T 取到 10
    yield render([[10**9, 0, 10**9, 1, 999999999, 0]])   # 取值上下界
    yield render([[rng.randrange(50) for _ in range(1000)]])
    yield render([[rng.randrange(10**9 + 1) for _ in range(100000)]])            # 大值、几乎不重复
    yield render([[rng.randrange(101) for _ in range(200000)]])                  # 大量重复
    yield render([[rng.randrange(1001) for _ in range(20000)] for _ in range(10)])
    yield render([[rng.randrange(10) for _ in range(10**6)]])     # n 取满 10^6（取值很少，输出很短）
    yield render([[10**9] * 100000])
    yield render([[1, 2] * 100000])
    perm = list(range(1, 300001)); rng.shuffle(perm)
    yield render([perm])                                  # 两两不同：哈希表最大、输出最长的形状
    yield render([list(range(50000, 0, -1)) + list(range(1, 50001))])
    yield render([[rng.randrange(20) for _ in range(rng.randint(1, 30))] for _ in range(10)])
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
        (data / f'{i}.in').write_text(text, encoding='utf-8')
        (data / f'{i}.out').write_text(answer, encoding='utf-8')
    assert len(seen) == 21
    print(HERE.name, '21 组，样例与独立 oracle 通过')


if __name__ == '__main__':
    build()
