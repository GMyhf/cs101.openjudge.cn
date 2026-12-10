# 平台核对过的参考实现（2026-12-10）：
#   本代码是 Claude Opus 5.5 在 cs101 历年机考题编程评测里写的，以 GMyhf 账号交到 cs101.openjudge.cn：
#   Accepted submission: 54133258
#   Source: http://cs101.openjudge.cn/practice/solution/54133258/
#   GPT-6.2 Sol 的独立实现 54133259 也是 Accepted；下面每组数据的答案两份实现一致。
# 替换原参考解（Accepted submission 51539263）的原因：它算间距时漏了最后一块石头到终点的一段，平台数据没覆盖到；第 24 组（L=1555069 N=2 M=0）答案应为 13124，原来生成的是 195028。
# License: 本项目生成，随仓库 MIT 许可。

import sys

def main():
    data = sys.stdin.buffer.read().split()
    L, N, M = int(data[0]), int(data[1]), int(data[2])
    rocks = sorted(int(x) for x in data[3:3+N])
    rocks.append(L)

    def feasible(d):
        removed = 0
        last = 0
        for r in rocks:
            if r - last < d:
                removed += 1
                if removed > M:
                    return False
            else:
                last = r
        return True

    lo, hi = 0, L
    ans = 0
    while lo <= hi:
        mid = (lo + hi) // 2
        if feasible(mid):
            ans = mid
            lo = mid + 1
        else:
            hi = mid - 1
    print(ans)

main()
