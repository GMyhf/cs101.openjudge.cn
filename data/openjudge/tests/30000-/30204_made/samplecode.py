# External reference: http://cs101.openjudge.cn/practice/30204/statistics/
# Accepted submission: 52203120
# Source: http://cs101.openjudge.cn/practice/solution/52203120/
# License: not declared on the submission page; no license is inferred.
# Modified 2026-12-13: 原提交按剩余能量是否达到最小 x+y 的一半决定再加 1，会在能量不够启动任何核时多算；改为枚举取几个最小的 x

n,m=[int(i) for i in input().split()]
x=[]
y=[]
z=[]
for i in range(n):
    query=input().split()
    x.append(int(query[0]))
    y.append(int(query[1]))
    z.append(int(query[0])+int(query[1]))

result=min(z)
x.sort()
count=m//result*2
sum1=0
for k,i in enumerate(x,1):
    sum1+=i
    if sum1>m:
        break
    count=max(count,k+(m-sum1)//result*2)
print(count)
