"""本仓库自写参考解；原题：dsa.openjudge.cn/2021final/5/（魔塔）。

边按防御力 v 从小到大解锁，动态维护关于攻击力 w 的最小生成森林：
新边连通两块就加入，成环就替换环上 w 最大的边（若新边更小）。
森林用有根树存（par/pw），求路径最大边时两端往上爬，替换时被切下的子树换根。
"""
import sys


def solve(text):
    data = text.split()
    n, m = int(data[0]), int(data[1])
    A, B = int(data[2]), int(data[3])
    edges = []
    for i in range(m):
        x, y, v, w = (int(t) for t in data[4 + 4 * i: 8 + 4 * i])
        if x != y:
            edges.append((v, w, x, y))
    edges.sort()
    par = [0] * (n + 1)
    pw = [0] * (n + 1)
    mark = [0] * (n + 1)
    stamp = 0

    def reroot(u):
        prev, prevw, cur = 0, 0, u
        while cur:
            nxt, w0 = par[cur], pw[cur]
            par[cur], pw[cur] = prev, prevw
            prev, prevw, cur = cur, w0, nxt

    tree_edges, best, cur_max = 0, -1, 0
    for v, w, x, y in edges:
        if tree_edges == n - 1 and w >= cur_max:
            continue                   # 不可能替换掉任何树边
        stamp += 1
        u = x
        while u:
            mark[u] = stamp
            u = par[u]
        u = y
        while u and mark[u] != stamp:
            u = par[u]
        if not u:                      # 不在同一棵树：直接连上
            reroot(x)
            par[x], pw[x] = y, w
            tree_edges += 1
            cur_max = max(cur_max, w)
        else:                          # 成环：找环上 w 最大的边 (c, par[c])
            lca = u
            mw, c, side = -1, 0, 0
            u = x
            while u != lca:
                if pw[u] > mw:
                    mw, c, side = pw[u], u, 0
                u = par[u]
            u = y
            while u != lca:
                if pw[u] > mw:
                    mw, c, side = pw[u], u, 1
                u = par[u]
            if w >= mw:
                continue
            par[c] = 0
            if side == 0:
                reroot(x)
                par[x], pw[x] = y, w
            else:
                reroot(y)
                par[y], pw[y] = x, w
            cur_max = max(pw)
        if tree_edges == n - 1:
            cost = A * v + B * cur_max
            if best < 0 or cost < best:
                best = cost
    return f'{best}\n'


if __name__ == '__main__':
    print(solve(sys.stdin.read()), end='')
