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

SAMPLE_IN = '3 3\n2 1\n1 2 10 5\n1 2 4 10\n1 3 5 1\n'
SAMPLE_OUT = '20\n'
NUM = re.compile(r'[1-9][0-9]*')


def valid(text):
    """题面：n m；A B；m 行 x y v w。2 <= n <= 200，1 <= m <= 50000，A,B,v,w <= 10^9；
    图是无向连通图。题面没写下界，本站数据约定 A,B,v,w >= 1、1 <= x,y <= n。"""
    if not text.endswith('\n'):
        return False
    lines = text[:-1].split('\n')
    try:
        head = lines[0].split(' ')
        if len(head) != 2 or not all(NUM.fullmatch(t) for t in head):
            return False
        n, m = map(int, head)
        if not (2 <= n <= 200 and 1 <= m <= 50000) or len(lines) != m + 2:
            return False
        ab = lines[1].split(' ')
        if len(ab) != 2 or not all(NUM.fullmatch(t) and int(t) <= 10**9 for t in ab):
            return False
        parent = list(range(n + 1))

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        for line in lines[2:]:
            parts = line.split(' ')
            if len(parts) != 4 or not all(NUM.fullmatch(t) for t in parts):
                return False
            x, y, v, w = map(int, parts)
            if not (1 <= x <= n and 1 <= y <= n and v <= 10**9 and w <= 10**9):
                return False
            parent[find(x)] = find(y)
        return len({find(i) for i in range(1, n + 1)}) == 1          # 连通
    except (ValueError, IndexError):
        return False


def oracle(text):
    """与动态 MST 无关：枚举攻击力 a（某条边的 v），对 v <= a 的边按 w 做 Kruskal，
    最小瓶颈就是使图连通时加入的最后一条边的 w。只在 m 不大时用。"""
    data = list(map(int, text.split()))
    n, m, A, B = data[:4]
    if m > 400:
        return None
    edges = [tuple(data[4 + 4 * i: 8 + 4 * i]) for i in range(m)]
    best = None
    for a in sorted({e[2] for e in edges}):
        parent = list(range(n + 1))

        def find(x):
            while parent[x] != x:
                x = parent[x]
            return x

        comps, b = n, None
        for x, y, v, w in sorted((e for e in edges if e[2] <= a), key=lambda e: e[3]):
            rx, ry = find(x), find(y)
            if rx != ry:
                parent[rx] = ry
                comps -= 1
                if comps == 1:
                    b = w
                    break
        if b is not None:
            cost = A * a + B * b
            best = cost if best is None else min(best, cost)
    return f'{-1 if best is None else best}\n'


def render(n, A, B, edges):
    return f'{n} {len(edges)}\n{A} {B}\n' + ''.join(f'{x} {y} {v} {w}\n' for x, y, v, w in edges)


def connected_edges(rng, n, m, vgen, wgen, multi=True):
    """先随机生成树保证连通，再补边；multi=False 时不产生重边。"""
    edges, used = [], set()
    order = list(range(1, n + 1)); rng.shuffle(order)
    for i in range(1, n):
        x, y = order[i], order[rng.randrange(i)]
        edges.append((x, y)); used.add((min(x, y), max(x, y)))
    while len(edges) < m:
        x, y = rng.sample(range(1, n + 1), 2)
        key = (min(x, y), max(x, y))
        if not multi and key in used:
            continue
        used.add(key)
        edges.append((x, y))
    rng.shuffle(edges)
    return [(x, y, vgen(), wgen()) for x, y in edges]


def cases(seed):
    rng = random.Random(1000015 + seed)
    yield SAMPLE_IN
    yield render(2, 1, 1, [(1, 2, 3, 4)])                               # 只有一条边
    yield render(2, 1, 100, [(2, 1, 1, 50), (1, 2, 50, 1)])           # 重边：防御贵就该选 w 小的
    yield render(2, 100, 1, [(2, 1, 1, 50), (1, 2, 50, 1)])           # 攻击贵就该选 v 小的
    yield render(3, 1, 1, [(1, 2, 5, 1), (2, 3, 1, 5), (1, 3, 3, 3)])  # 最优解混用两条边的 v、w
    yield render(4, 3, 7, [(1, 2, 1, 9), (2, 3, 9, 1), (3, 4, 2, 2), (4, 1, 2, 2), (1, 3, 1, 1)])
    for k in range(5):
        n = rng.randint(2, 6)
        yield render(n, rng.randint(1, 9), rng.randint(1, 9),
                     connected_edges(rng, n, rng.randint(n - 1, 10), lambda: rng.randint(1, 9),
                                     lambda: rng.randint(1, 9)))
    for k in range(3):
        n = rng.randint(20, 40)
        yield render(n, rng.randint(1, 10**3), rng.randint(1, 10**3),
                     connected_edges(rng, n, rng.randint(n, 300), lambda: rng.randint(1, 10**4),
                                     lambda: rng.randint(1, 10**4)))
    big_m = 50000
    yield render(200, rng.randint(1, 10**9), rng.randint(1, 10**9),
                 connected_edges(rng, 200, big_m, lambda: rng.randint(1, 10**9),
                                 lambda: rng.randint(1, 10**9)))    # 随机、有重边
    # v 递增 w 递减：每条新边都会替换掉树上的一条边（动态 MST 的最坏情况）
    pairs = connected_edges(rng, 200, big_m, lambda: 0, lambda: 0)
    yield render(200, 3, 7, [(x, y, i + 1, 10**9 - i) for i, (x, y, _, _) in enumerate(pairs)])
    # 链状森林 + 跨链长边：找环上最大边要走过整条链
    edges = [(i, i + 1, 1, 10**9) for i in range(1, 200)]
    edges += [(rng.randint(1, 10), rng.randint(190, 200), 2 + k, 10**9 - 1 - k) for k in range(big_m - 199)]
    yield render(200, 10**9, 10**9, edges)                           # 答案超过 2^63 的一半
    yield render(200, 10**9, 10**9, [(x, y, 10**9, 10**9)
                                     for x, y, _, _ in connected_edges(rng, 200, 2000, int, int, multi=False)])
    yield render(200, 1, 1, connected_edges(rng, 200, 199, lambda: rng.randint(1, 10**9),
                                             lambda: rng.randint(1, 10**9)))   # 恰好是一棵树
    yield render(200, rng.randint(1, 100), rng.randint(1, 100),
                 connected_edges(rng, 200, 19900, lambda: rng.randint(1, 1000),
                                 lambda: rng.randint(1, 1000), multi=False))   # 完全图、无重边
    yield render(3, rng.randint(1, 10**9), rng.randint(1, 10**9),
                 [(rng.choice((1, 2)), 3, rng.randint(1, 10**9), rng.randint(1, 10**9))
                  for _ in range(big_m)])                            # 3 个点、5 万条重边：反复换边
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
