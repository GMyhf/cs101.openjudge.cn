"""本仓库自写参考解；原题：dsa.openjudge.cn/2026dsachapter6/A/（树的转换，多组输入）。"""
import sys


def heights(s):
    """一遍扫描求原树高度 h1 与“左儿子右兄弟”二叉树高度 h2。
    栈元素 [二叉树中的深度, 已有孩子数]：原树中第 c 个孩子在二叉树里位于父结点下方 c 层。"""
    stack = [[0, 0]]
    h1 = h2 = 0
    for ch in s:
        if ch == 'd':
            top = stack[-1]
            top[1] += 1
            depth = top[0] + top[1]
            stack.append([depth, 0])
            h1 = max(h1, len(stack) - 1)
            h2 = max(h2, depth)
        else:
            stack.pop()
    return h1, h2


def solve(text):
    out = []
    for t, line in enumerate(text.split(), 1):
        if line == '#':
            break
        h1, h2 = heights(line)
        out.append(f'Tree {t}: {h1} => {h2}')
    return '\n'.join(out) + '\n'


if __name__ == '__main__':
    sys.stdout.write(solve(sys.stdin.read()))
