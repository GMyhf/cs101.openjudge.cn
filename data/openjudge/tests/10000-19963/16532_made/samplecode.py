# 平台核对过的参考实现（2026-12-10）：
#   本代码是 Claude Opus 5.5 在 cs101 历年机考题编程评测里写的，以 GMyhf 账号交到 cs101.openjudge.cn：
#   Accepted submission: 54133260
#   Source: http://cs101.openjudge.cn/practice/solution/54133260/
#   GPT-6.2 Sol 的独立实现 54133262 也是 Accepted；下面每组数据的答案两份实现一致。
# 替换原参考解（Accepted submission 52155643）的原因：第 13、18 组原答案 -1，两份平台 AC 实现都是 1；第 36 组两份 AC 实现答案不同（题面没说清白球撞黑球后停在哪一格，平台数据区分不出），删去该组。
# License: 本项目生成，随仓库 MIT 许可。

import sys

def main():
    data = sys.stdin.read().split()
    vals = list(map(int, data))
    wx, wy, bx, by, dx, dy, E = vals[:7]
    pockets = {(0,0),(8,0),(16,0),(0,5),(8,5),(16,5)}
    pos = [[wx, wy], [bx, by]]  # 0 white, 1 black
    mover = 0
    seen = set()
    while E > 0:
        state = (mover, pos[0][0], pos[0][1], pos[1][0], pos[1][1], dx, dy)
        if state in seen:
            print(0)
            return
        seen.add(state)
        cx, cy = pos[mover]
        nx, ny = cx + dx, cy + dy
        if nx < 0 or nx > 16:
            dx = -dx
        if ny < 0 or ny > 5:
            dy = -dy
        nx, ny = cx + dx, cy + dy
        other = 1 - mover
        E -= 1
        if nx == pos[other][0] and ny == pos[other][1]:
            # collision costs one unit: mover stops, other takes velocity
            mover = other
            continue
        pos[mover] = [nx, ny]
        if (nx, ny) in pockets:
            print(-1 if mover == 0 else 1)
            return
    print(0)

main()
