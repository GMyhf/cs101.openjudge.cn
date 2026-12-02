"""本仓库自写参考解；原题：dsa.openjudge.cn/2026chapter3/A/（滑动窗口，POJ 2823）。"""
import sys
from collections import deque


def solve(text):
    data = text.split()
    n, k = int(data[0]), int(data[1])
    a = list(map(int, data[2:2 + n]))
    qmin, qmax = deque(), deque()      # 存下标：qmin 对应值单调递增，qmax 单调递减
    mins, maxs = [], []
    for i, x in enumerate(a):
        while qmin and a[qmin[-1]] >= x:
            qmin.pop()
        qmin.append(i)
        while qmax and a[qmax[-1]] <= x:
            qmax.pop()
        qmax.append(i)
        if qmin[0] <= i - k:           # 队头已滑出窗口
            qmin.popleft()
        if qmax[0] <= i - k:
            qmax.popleft()
        if i >= k - 1:
            mins.append(a[qmin[0]])
            maxs.append(a[qmax[0]])
    return ' '.join(map(str, mins)) + '\n' + ' '.join(map(str, maxs)) + '\n'


if __name__ == '__main__':
    sys.stdout.write(solve(sys.stdin.read()))
