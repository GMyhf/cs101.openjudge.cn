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

SAMPLE_IN = ('22 (5(4(11(7()())(2()()))()) (8(13()())(4()(1()()))))\n'
             '20 (5(4(11(7()())(2()()))()) (8(13()())(4()(1()()))))\n'
             '10 (3\n'
             '        (2 (4 () () )\n'
             '            (8 () () ) )\n'
             '        (1 (6 () () )\n'
             '            (4 () () ) ) )\n'
             '5 ()\n')
SAMPLE_OUT = 'yes\nno\nyes\nno\n'
LEX = re.compile(r'\s+|-?\d+|[()]')
LIMIT = 2**31


def lex(text):
    """切成 token；遇到非法字符返回 None。"""
    pos, toks = 0, []
    while pos < len(text):
        m = LEX.match(text, pos)
        if not m:
            return None
        if not m.group().isspace():
            toks.append((m.group(), m.start()))
        pos = m.end()
    return toks


def valid(text):
    """题面：若干组「整数 + 一个或多个空白 + S 表达式」，S 表达式合法、可跨行、可有多余空格；
    每棵树结点不超过 50000 个；两个空白之间的串长度不超过 400000。
    题面没给数值范围，本站数据约定所有整数在 32 位有符号范围内。"""
    if not text.endswith('\n'):
        return False
    if any(len(run) > 400000 for run in text.split()):
        return False
    toks = lex(text)
    if not toks:
        return False
    i = 0
    while i < len(toks):
        tok, at = toks[i]
        if tok in '()' or not -LIMIT <= int(tok) < LIMIT:
            return False
        end = at + len(tok)
        if end >= len(text) or not text[end].isspace():      # 整数后面至少一个空白
            return False
        i += 1
        # 栈式检查 S 表达式：'(' 之后要么 ')'（空树），要么 整数 子树 子树 ')'
        nodes, stack = 0, []        # stack 元素：该结点还缺几棵子树
        need_tree = True
        while True:
            if i >= len(toks):
                return False
            tok = toks[i][0]
            if need_tree:
                if tok != '(':
                    return False
                if i + 1 < len(toks) and toks[i + 1][0] == ')':   # 空树
                    i += 2
                else:
                    if i + 1 >= len(toks) or toks[i + 1][0] in '()':
                        return False
                    if not -LIMIT <= int(toks[i + 1][0]) < LIMIT:
                        return False
                    nodes += 1
                    stack.append(2)
                    i += 2
                    continue
                # 空树：给父结点记一棵
                if not stack:
                    break
                stack[-1] -= 1
                need_tree = stack[-1] > 0
                continue
            if tok != ')' or stack[-1] != 0:
                return False
            stack.pop()
            i += 1
            if not stack:
                break
            stack[-1] -= 1
            need_tree = stack[-1] > 0
        if nodes > 50000:
            return False
    return True


def oracle(text):
    """递归下降建树，再递归枚举所有根到叶路径和；只在小输入上用。"""
    toks = [t for t, _ in lex(text)]
    if len(toks) > 4000:
        return None
    pos = 0

    def tree():
        nonlocal pos
        assert toks[pos] == '('
        if toks[pos + 1] == ')':
            pos += 2
            return None
        value = int(toks[pos + 1]); pos += 2
        left, right = tree(), tree()
        assert toks[pos] == ')'
        pos += 1
        return (value, left, right)

    def sums(node, acc):
        if node is None:
            return set()
        acc += node[0]
        if node[1] is None and node[2] is None:
            return {acc}
        return sums(node[1], acc) | sums(node[2], acc)

    out = []
    while pos < len(toks):
        target = int(toks[pos]); pos += 1
        out.append('yes' if target in sums(tree(), 0) else 'no')
    return '\n'.join(out) + '\n'


def random_tree(rng, n, lo=-20, hi=20):
    """n 个结点的随机二叉树，返回 (value, left, right) 的父指针形式：列表 nodes。"""
    nodes = [[rng.randint(lo, hi), None, None] for _ in range(n)]
    for i in range(1, n):
        while True:
            p = rng.randrange(i)
            side = rng.randrange(1, 3)
            if nodes[p][side] is None:
                nodes[p][side] = i
                break
    return nodes


def chain(values, side):
    nodes = [[v, None, None] for v in values]
    for i in range(len(values) - 1):
        nodes[i][side] = i + 1
    return nodes


def render_tree(nodes, rng, style):
    """迭代输出 S 表达式。style 控制空白：0 紧凑（仍在每个结点后留空格，避免超过 40 万的无空白串），
    1 随机空格，2 随机换行与缩进。"""
    if not nodes:
        return '()'
    out, stack = [], [('T', 0)]
    while stack:
        kind, x = stack.pop()
        if kind == 'S':
            out.append(x)
            continue
        if x is None:
            out.append('()')
            continue
        v, l, r = nodes[x]
        if style == 0:
            gap = ' '
        elif style == 1:
            gap = ' ' * rng.randint(1, 3)
        else:
            gap = rng.choice([' ', '\n', '\n    ', '  '])
        out.append(f'({v}{gap}')
        stack.append(('S', ')'))
        stack.append(('T', r))
        stack.append(('S', gap if style else ''))
        stack.append(('T', l))
    return ''.join(out)


def leaf_sums(nodes):
    if not nodes:
        return []
    res, stack = [], [(0, nodes[0][0])]
    while stack:
        i, acc = stack.pop()
        _, l, r = nodes[i]
        if l is None and r is None:
            res.append(acc)
        for c in (l, r):
            if c is not None:
                stack.append((c, acc + nodes[c][0]))
    return res


def render(rng, items, style=1):
    """items: [(target, nodes)]"""
    return ''.join(f'{t}{" " * rng.randint(1, 2)}{render_tree(nodes, rng, style)}\n' for t, nodes in items)


def pick_target(rng, nodes, hit):
    sums = leaf_sums(nodes)
    if hit and sums:
        return rng.choice(sums)
    t = rng.randint(-50, 50)
    while t in sums:
        t += 101
    return t


def cases(seed):
    rng = random.Random(1000014 + seed)
    yield SAMPLE_IN
    yield '0 ()\n'                                                   # 空树：即使目标是 0 也是 no
    yield '0 (0 () ())\n'                                            # 单结点叶子
    yield '-3 (-1 (-2 () ()) ())\n'                                  # 负数
    yield '5 (5 (1 () ()) ())\n6 (5 (1 () ()) ())\n'                 # 只有一个孩子的结点不是叶子
    yield '7\n(\n3\n(\n4\n()\n()\n)\n()\n)\n'                        # 每个 token 单独一行
    yield '1 (1 () ())\n1 ()\n2 (1 (1 () ()) (0 () ()))\n'          # 一个文件里多组、穿插空树
    yield '3 (1 (2 (5 () ()) ()) ())\n'                             # 中间结点的路径和等于目标，但它不是叶子
    for k in range(4):                                               # 随机小树，命中/不命中交替
        items = []
        for j in range(3):
            t = random_tree(rng, rng.randint(1, 12))
            items.append((pick_target(rng, t, (j + k) % 2 == 0), t))
        yield render(rng, items, style=1 + (k % 2))
    t = random_tree(rng, 60)
    yield render(rng, [(pick_target(rng, t, True), t), (pick_target(rng, t, False), t)], style=2)
    yield render(rng, [(rng.randint(-5, 5), random_tree(rng, rng.randint(1, 4), -3, 3))
                       for _ in range(2000)], style=0)               # 很多组小树
    big = 50000
    left = chain([rng.randint(-1000, 1000) for _ in range(big)], 1)
    yield render(rng, [(sum(v for v, _, _ in left), left)], style=0)  # 左链，答案 yes
    right = chain([rng.randint(-1000, 1000) for _ in range(big)], 2)
    yield render(rng, [(sum(v for v, _, _ in right) + 1, right)], style=0)
    zig = [[rng.randint(-1000, 1000), None, None] for _ in range(big)]
    for i in range(big - 1):
        zig[i][1 + i % 2] = i + 1
    yield render(rng, [(sum(v for v, _, _ in zig), zig)], style=1)  # 左右交替的锯齿链
    items = []
    for j in range(5):
        t = random_tree(rng, big, -1000, 1000)
        items.append((pick_target(rng, t, j % 2 == 0), t))
    yield render(rng, items, style=1)                                 # 5 棵 5 万结点随机树
    full = [[0, None, None] for _ in range(big)]
    for i in range(1, big):
        full[(i - 1) // 2][1 + (i - 1) % 2] = i
    yield render(rng, [(0, full), (1, full)], style=0)               # 全 0 的完全二叉树
    t = random_tree(rng, big, -40000, 40000)                        # 任意深度的路径和都在 32 位内
    yield render(rng, [(pick_target(rng, t, True), t)], style=2)     # 大数值、跨行
    yield render(rng, [(rng.randint(-100, 100), random_tree(rng, rng.randint(50, 500), -100, 100))
                       for _ in range(60)], style=2)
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
