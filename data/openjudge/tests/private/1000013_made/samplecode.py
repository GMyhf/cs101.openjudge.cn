"""本仓库自写参考解；原题：dsa.openjudge.cn/2021final/1/（括号替换）。"""
import sys

MATCH = {')': '(', ']': '[', '}': '{', '>': '<'}


def solve(text):
    stack, count = [], 0
    for c in text.strip():
        if c in MATCH:
            if not stack:              # 右括号没有可配对的左括号，怎么换都没用
                return 'Impossible\n'
            if stack.pop() != MATCH[c]:
                count += 1             # 配对结构唯一；种类不同时换其中一个即可
        else:
            stack.append(c)
    return 'Impossible\n' if stack else f'{count}\n'


if __name__ == '__main__':
    print(solve(sys.stdin.read()), end='')
