"""本仓库自写参考解；原题：dsa.openjudge.cn/2021final/3/（树上求和）。

先删空白、把空树 "()" 换成一个空格：叶子 "(v () ())" 变成 "(v  )"，一个 token
就能认出；换成空格而不是删掉，是为了不让相邻两组的目标值粘在一起。
每组开头的目标值是不带括号的裸数字，遇到下一个裸数字时结算上一组。
"""
import re
import sys

TOKEN = re.compile(r'\(-?\d+ *\)|\(-?\d+|\)|-?\d+')


def solve(text):
    data = re.sub(r'\s+', '', text).replace('()', ' ')
    res, target, found = [], None, False
    cur, stack = 0, []                 # 当前路径和；祖先结点的值
    for tok in TOKEN.findall(data):
        if tok == ')':                 # 离开一个非叶结点
            cur -= stack.pop()
        elif tok[0] == '(':
            if tok[-1] == ')':         # "(v  )"：叶子
                if cur + int(tok[1:-1]) == target:
                    found = True
            else:                      # "(v"：进入一个非叶结点
                v = int(tok[1:])
                cur += v
                stack.append(v)
        else:                          # 裸数字：新一组的目标值
            if target is not None:
                res.append('yes' if found else 'no')
            target, found, cur, stack = int(tok), False, 0, []
    if target is not None:
        res.append('yes' if found else 'no')
    return '\n'.join(res) + '\n'


if __name__ == '__main__':
    print(solve(sys.stdin.read()), end='')
