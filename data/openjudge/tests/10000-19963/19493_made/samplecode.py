# External reference: statistics page /practice/19493/
# Accepted submission: 43122575
# Source: http://cs101.openjudge.cn/practice/solution/43122575/
# License: not declared on the submission page; no license is inferred.

# External reference: cs101.openjudge.cn practice/19493 statistics, Accepted solution 43122575.
# Source: http://cs101.openjudge.cn/practice/solution/43122575/
# Statistics: http://cs101.openjudge.cn/practice/19493/statistics/
# License: not declared on submission page; no license inferred
# Modified 2026-12-13: 题面规定 round(moving_ave, 2)，原提交按每行首个数的小数位数决定保留几位（354.78 会写成 354.8），已改为一律两位
m=int(input())
for _ in range(m):
    l=list(map(float,input().split()))
    ans=[]
    for i in range(len(l)-4):
        c=sum(l[i:i+5])/5
        ans.append(round(c,2))
    print(*ans)
