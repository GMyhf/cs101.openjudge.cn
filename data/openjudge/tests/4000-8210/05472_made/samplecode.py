# 来源：本仓库为 practice/05472 按题意独立编写；归并排序计数。
import sys


def inversions(a):
    if len(a) < 2:
        return 0
    mid = len(a) // 2
    left, right = a[:mid], a[mid:]
    answer = inversions(left) + inversions(right)
    i = j = k = 0
    while i < len(left) and j < len(right):
        if left[i] <= right[j]:
            a[k] = left[i]
            i += 1
        else:
            a[k] = right[j]
            j += 1
            answer += len(left) - i
        k += 1
    a[k:] = left[i:] + right[j:]
    return answer


def solve(text):
    tokens = iter(map(int, text.split()))
    answers = []
    for n in tokens:
        if n == 0:
            break
        answers.append(str(inversions([next(tokens) for _ in range(n)])))
    return "\n".join(answers) + ("\n" if answers else "")


if __name__ == "__main__":
    sys.stdout.write(solve(sys.stdin.read()))
