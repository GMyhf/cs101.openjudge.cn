"""数算 2026 第 6 章练习 A 树的转换（多组输入）：确定性数据、逐项输入契约与独立 oracle。

本仓库自写；参考解见同目录 samplecode.py。单组版是 practice/04081。
"""
import importlib.util
import random
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('reference_' + HERE.name, HERE / 'samplecode.py')
reference = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reference)

SAMPLE_IN = 'dudduduudu\nddddduuuuu\ndddduduuuu\ndddduuduuu\n#\n'
SAMPLE_OUT = 'Tree 1: 2 => 4\nTree 2: 5 => 5\nTree 3: 4 => 5\nTree 4: 4 => 4\n'
WORD = re.compile(r'[ud]+')


def valid(text):
    """题面：若干行 u/d 串，每行一棵树（结点数 2..10000），最后一行是 #。
    每行必须是一次合法的 DFS：前缀中 u 不多于 d，整行 u、d 个数相等。
    题面没给树的数目，本站约定 1..100 棵。"""
    if not text.endswith('\n'):
        return False
    lines = text[:-1].split('\n')
    if len(lines) < 2 or lines[-1] != '#' or len(lines) - 1 > 100:
        return False
    for line in lines[:-1]:
        if not WORD.fullmatch(line):
            return False
        depth = 0
        for ch in line:
            depth += 1 if ch == 'd' else -1
            if depth < 0:
                return False
        downs = line.count('d')
        if depth != 0 or not 1 <= downs <= 9999:
            return False
    return True


def oracle(text):
    """显式建出原树和“左儿子右兄弟”二叉树，各自按层 BFS 求高度（与参考解的一遍扫描不同）。"""
    out = []
    for t, line in enumerate(text.split('\n')[:-2], 1):
        parent, children, cur = [None], [[]], 0
        for ch in line:
            if ch == 'd':
                parent.append(cur); children.append([])
                children[cur].append(len(parent) - 1)
                cur = len(parent) - 1
            else:
                cur = parent[cur]
        left = {u: c[0] for u, c in enumerate(children) if c}
        right = {a: b for c in children for a, b in zip(c, c[1:])}

        def bfs_height(nexts):
            level, h = [0], -1
            while level:
                h += 1
                level = [v for u in level for v in nexts(u)]
            return h

        h1 = bfs_height(lambda u: children[u])
        h2 = bfs_height(lambda u: [x for x in (left.get(u), right.get(u)) if x is not None])
        out.append(f'Tree {t}: {h1} => {h2}')
    return '\n'.join(out) + '\n'


def dfs_string(children):
    """children[u] 是 u 的孩子列表（0 为根），返回 DFS 的 u/d 串（迭代，避免深树爆栈）。"""
    parts, stack = [], [(0, 0)]
    while stack:
        u, i = stack.pop()
        if i < len(children[u]):
            stack.append((u, i + 1))
            parts.append('d')
            stack.append((children[u][i], 0))
        elif u != 0:
            parts.append('u')
    return ''.join(parts)


def random_tree(rng, n, spread):
    """n 个结点；spread 越小越像链，越大越像菊花。"""
    children = [[] for _ in range(n)]
    for v in range(1, n):
        children[rng.randrange(max(0, v - spread), v)].append(v)
    return dfs_string(children)


def render(trees):
    return ''.join(s + '\n' for s in trees) + '#\n'


def cases(seed):
    rng = random.Random(1000017 + seed)
    yield SAMPLE_IN
    yield render(['du'])                                        # 最小：两个结点
    yield render(['dudu', 'ddu' 'u'])                           # 根有两个孩子 / 两层的链
    yield render(['du' * 9999])                                 # 菊花：h1 = 1，h2 = 9999
    yield render(['d' * 9999 + 'u' * 9999])                     # 链：h1 = h2 = 9999
    # 最深的子树挂在最后一个孩子下面：h2 要加上前面兄弟的个数
    yield render(['du' * 50 + 'd' * 30 + 'u' * 30, 'd' * 30 + 'u' * 30 + 'du' * 50])
    # 中途回到根再往下：根的孩子计数不能被重置
    yield render(['dduudduudduu', 'ddudduuddduuuu'])
    # 深处的结点也有很多兄弟：每一层都要累加“第几个孩子”
    yield render(['d' + 'du' * 20 + 'd' + 'du' * 20 + 'd' + 'du' * 20 + 'uuu'])
    yield render([random_tree(rng, rng.randint(2, 12), 3) for _ in range(10)])
    yield render([random_tree(rng, rng.randint(2, 60), rng.randint(1, 60)) for _ in range(30)])
    yield render([random_tree(rng, 200, 5) for _ in range(20)])
    yield render(['du'] * 100)                                  # 树的数目取到 100：编号要连续
    yield render([random_tree(rng, 1000, 2) for _ in range(5)])  # 近似链
    yield render([random_tree(rng, 1000, 1000) for _ in range(5)])  # 随机树（较浅、分叉多）
    caterpillar = []                                            # 毛毛虫：主链每个结点挂若干叶子
    for _ in range(2000):
        caterpillar.append('d' + 'du' * 3)
    yield render([''.join(caterpillar) + 'u' * 2000])
    yield render([random_tree(rng, 10000, 10000)])
    yield render([random_tree(rng, 10000, 3)])
    yield render([random_tree(rng, 10000, rng.choice((2, 10, 100, 10000))) for _ in range(20)])
    yield render([random_tree(rng, rng.randint(2, 10000), rng.randint(1, 50)) for _ in range(100)])
    yield render([random_tree(rng, 10000, 50) for _ in range(100)])     # 100 棵满 10000 结点
    yield render([('du' * 4999 + 'd' * 5000 + 'u' * 5000) if i % 2 else random_tree(rng, 10000, 7)
                  for i in range(60)])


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
