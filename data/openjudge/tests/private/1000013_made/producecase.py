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

SAMPLE_IN = '[<}){}\n'
SAMPLE_OUT = '2\n'
LEFT, RIGHT = '<{[(', '>}])'


def valid(text):
    """题面：一行字符串 S，只含四种括号，非空，长度不超过 10^6。"""
    if not text.endswith('\n') or text.count('\n') != 1:
        return False
    s = text[:-1]
    return 1 <= len(s) <= 10**6 and all(c in LEFT + RIGHT for c in s)


def oracle(text):
    """与栈贪心无关的区间 DP：f[i][j] = 把 s[i:j] 变成 RBS 的最少替换数。
    s[i] 必须是左括号并与某个右括号 s[k] 配对，枚举 k。只在短串上用。"""
    s = text.strip()
    n = len(s)
    if n > 80:
        return None
    INF = float('inf')
    f = [[INF] * (n + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        f[i][i] = 0
    for length in range(2, n + 1, 2):
        for i in range(n - length + 1):
            j = i + length
            if s[i] not in LEFT:
                continue
            best = INF
            for k in range(i + 1, j, 2):
                if s[k] in RIGHT:
                    cost = (LEFT.index(s[i]) != RIGHT.index(s[k])) + f[i + 1][k] + f[k + 1][j]
                    if cost < best:
                        best = cost
            f[i][j] = best
    return 'Impossible\n' if f[0][n] == INF else f'{f[0][n]}\n'


def balanced(rng, n, depth_bias):
    """随机合法结构（长度 n，偶数），括号种类随机；depth_bias 越大嵌套越深。"""
    out, opened, stack = [], 0, []
    while len(out) < n:
        remaining = n - len(out)
        if stack and (remaining == len(stack) or rng.random() > depth_bias):
            out.append(RIGHT[rng.randrange(4)]); stack.pop()
        else:
            out.append(LEFT[rng.randrange(4)]); stack.append(1)
    return ''.join(out)


def cases(seed):
    rng = random.Random(1000013 + seed)
    yield SAMPLE_IN
    for s in [']]', '((', '()', '(]', '><', '([)]', '(((', '<{[(>}])', ')(', '{}[]<>()']:
        yield s + '\n'
    for _ in range(4):
        yield balanced(rng, rng.choice([20, 40, 60, 80]), 0.5) + '\n'
    yield balanced(rng, 79, 0.5)[:79] + '\n'                          # 奇数长度
    big = 10**6
    yield balanced(rng, big, 0.999) + '\n'                            # 极深嵌套
    yield balanced(rng, big, 0.3) + '\n'                              # 很浅
    yield ''.join('(' if i < big // 2 else ')' for i in range(big)) + '\n'   # 全部同种，答案 0
    yield balanced(rng, big - 2, 0.6) + ')' + '(' + '\n'               # 末尾多出一对反向的，Impossible
    yield balanced(rng, big - 1, 0.6)[:big - 1] + '\n'                # 长度奇数，Impossible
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
