"""本仓库自写参考解；原题：dsa.openjudge.cn/2020final/1/（数字去重）。"""
import sys


def solve(text):
    data = text.split()
    t = int(data[0])
    pos, out = 1, []
    for _ in range(t):
        n = int(data[pos])
        pos += 1
        seen, kept = set(), []
        for token in data[pos:pos + n]:
            x = int(token)
            if x not in seen:          # 每组单独去重，只保留第一次出现
                seen.add(x)
                kept.append(token)
        pos += n
        out.append(' '.join(kept))
    return '\n'.join(out) + '\n'


if __name__ == '__main__':
    print(solve(sys.stdin.read()), end='')
