"""数算 A 往年私有题：题面样例、独立定义、输入契约和实际判题。"""
import importlib.util
import itertools
import random
import unittest
from pathlib import Path

from judge import judge
from server import Handler

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / 'data/openjudge/tests/private'
IDS = range(1000004, 1000018)


def load(number, name):
    path = BASE / f'{number}_made' / f'{name}.py'
    spec = importlib.util.spec_from_file_location(f'{name}_{number}', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


GENERATORS = {n: load(n, 'producecase') for n in IDS}


class DsaPrivateFinalTests(unittest.TestCase):
    def test_contracts_reject_out_of_range_and_malformed_inputs(self):
        invalid = {
            1000004: ['1 1 0 1\na\nb\n2\n', '1 1 1 1\na\nb\na b\n0\n',
                      '1 1 0 1\nA\nb\n0\n'],
            1000005: ['2\n1 1\n1 2\n', '1\n200001 1\n', '1\n1 0\n'],
            1000006: ['1\n-1 0\n', '1\n0 1000000001\n', '2\n0 0\n'],
            1000007: ['a\n00\n', 'A\n1\n', 'a\n2\n'],
            1000008: ['1\n2\n1\n', '1\n1\n200001\n', '0\n'],
            1000009: ['A\n', 'a'*100001+'\n', 'a\nb\n'],
            1000010: ['3\n1 2 1\n1 2 1\n', '2\n1 2 0\n', '2\n1 3 1\n'],
            1000011: ['3\n2 3\n3 2\n', '4\n1 2\n1 3\n1 4\n', '1\n'],
            1000012: ['1\n2\n1 2 3\n', '1\n1\n01\n', '0\n', '1\n1\n1000000001\n', '1\n2\n1  2\n'],
            1000013: ['\n', '(a)\n', '(' * 1000001 + '\n', '()\n()\n'],
            1000014: ['5 ()', '5()\n', '5 (1 ())\n', '5 (1 () () ())\n', '5 (x () ())\n',
                      '%d (1 () ())\n' % 2**31, '5 ' + '(1 ' * 50001 + '()' + ' ())' * 50001 + '\n',
                      # 5 万结点合法，但整棵树没有空白，单个无空白串超过 40 万
                      '5 ' + '(12345' * 50000 + '()' + '())' * 50000 + '\n'],
            1000015: ['1 1\n1 1\n1 1 1 1\n', '3 1\n1 1\n1 2 1 1\n', '2 1\n1 1\n1 3 1 1\n',
                      '2 1\n0 1\n1 2 1 1\n', '2 1\n1 1\n1 2 1000000001 1\n', '2 2\n1 1\n1 2 1 1\n'],
            # k > n、k = 0、个数不符、超出 32 位、-0、多余空格、缺第二行
            1000016: ['2 3\n1 2\n', '2 0\n1 2\n', '3 1\n1 2\n', '1 1\n2147483648\n',
                      '1 1\n-0\n', '2 1\n1  2\n', '1 1\n', '1000001 1\n' + '0 ' * 1000000 + '0\n'],
            # 缺 #、非法字符、提前回到根之上、没回到根、只有根、超过 1 万结点、超过 100 棵
            1000017: ['du\n', 'dx\n#\n', 'udud\n#\n', 'ddu\n#\n', '\n#\n',
                      'd' * 10000 + 'u' * 10000 + '\n#\n', 'du\n' * 101 + '#\n', '#\n'],
        }
        for number, examples in invalid.items():
            for text in examples:
                self.assertFalse(GENERATORS[number].valid(text), (number, text[:80]))

    def test_samples_and_all_input_contracts(self):
        handler = Handler.__new__(Handler)
        for number, module in GENERATORS.items():
            with self.subTest(problem=number):
                data = BASE / f'{number}_made/data'
                paths = sorted(data.glob('*.in'), key=lambda p: int(p.stem))
                self.assertEqual(len(paths), 21)
                self.assertEqual(paths[0].read_text(), module.SAMPLE_IN)
                self.assertEqual(paths[0].with_suffix('.out').read_text(), module.SAMPLE_OUT)
                page = ROOT / f'data/openjudge/pages/private__{number}.html'
                samples = handler.sample_io(page)['cases']
                self.assertEqual(samples[0]['input'].strip(), module.SAMPLE_IN.strip())
                self.assertEqual(samples[0]['output'].strip(), module.SAMPLE_OUT.strip())
                self.assertEqual(len(samples), {1000006: 2, 1000007: 3, 1000013: 3}.get(number, 1))
                for path in paths:
                    self.assertTrue(module.valid(path.read_text()), (number, path.name))
                self.assertFalse(module.valid(''), number)
                regenerated = list(module.cases(1))
                self.assertEqual(regenerated, [p.read_text() for p in paths])

    def test_small_data_match_independent_oracles(self):
        for number, module in GENERATORS.items():
            checked = 0
            for path in (BASE / f'{number}_made/data').glob('*.in'):
                # 最大组已经真判；这里对小组使用不同算法，避免自洽地全错。
                if path.stat().st_size > 20000:
                    continue
                expected = module.oracle(path.read_text())
                if expected is not None:
                    self.assertEqual(path.with_suffix('.out').read_text(), expected,
                                     (number, path.name))
                    checked += 1
            if number != 1000007:
                self.assertGreaterEqual(checked, 10, number)

    def test_common_wrong_answers_have_counterexamples(self):
        # 禁用后可能出现零长度块，且查询是从 0 开始。
        m = GENERATORS[1000004]
        self.assertEqual(m.reference.solve(m.render('ba', 'a', [('b', 'a')], [0, 1])), 'a\na\n')
        # 单叶哈夫曼树的代价为 0；不能把叶子数当作输入行数。
        self.assertEqual(GENERATORS[1000005].reference.solve('1\n7 1\n'), '0\n')
        self.assertEqual(GENERATORS[1000005].reference.solve('1\n7 3\n'), '35\n')
        # 重合点、斜率 ±1 包含在内，垂直且不重合的点不包含。
        self.assertEqual(GENERATORS[1000006].reference.solve('4\n0 0\n0 0\n1 1\n0 1\n'), '4\n')
        # 相邻相等不能组成三元回文，首尾重复可以。
        self.assertEqual(GENERATORS[1000008].reference.solve('2\n2\n1 1\n3\n1 2 1\n'), 'NO\nYES\n')
        # 已经重复两次无需添加；无真周期则必须再加一整份。
        self.assertEqual(GENERATORS[1000009].reference.solve('abab\n'), '0\n')
        self.assertEqual(GENERATORS[1000009].reference.solve('ab\n'), '2\n')
        # 唯一 MST 要求新边严格大于路径最大值，且树边也计入总和。
        self.assertEqual(GENERATORS[1000010].reference.solve('3\n1 2 1\n2 3 1\n'), '4\n')
        # 删除叶子会使原本平衡的祖先变得不平衡。
        self.assertEqual(GENERATORS[1000011].reference.solve('3\n1 2\n1 3\n'), '1\n')
        # 每组单独去重（不能跨组记“见过”），并保持第一次出现的顺序（不能排序）。
        self.assertEqual(GENERATORS[1000012].reference.solve('2\n3\n1 2 3\n3\n3 2 1\n'), '1 2 3\n3 2 1\n')
        self.assertEqual(GENERATORS[1000012].reference.solve('1\n4\n4 1 4 0\n'), '4 1 0\n')
        # 多出的右括号、剩下的左括号、奇数长度都不可能；替换不能改变左右。
        for text in (']]\n', '((\n', '(()\n', ')(\n'):
            self.assertEqual(GENERATORS[1000013].reference.solve(text), 'Impossible\n', text)
        self.assertEqual(GENERATORS[1000013].reference.solve('([)]\n'), '2\n')
        # 只有一个空孩子的结点不是叶子；空树即使目标是 0 也是 no；中间结点的路径和不算。
        self.assertEqual(GENERATORS[1000014].reference.solve('5 (5 (1 () ()) ())\n'), 'no\n')
        self.assertEqual(GENERATORS[1000014].reference.solve('0 ()\n'), 'no\n')
        self.assertEqual(GENERATORS[1000014].reference.solve('3 (1 (2 (5 () ()) ()) ())\n'), 'no\n')
        # 重边要按 A、B 的贵贱取舍：防御贵时选 w 小的那条。
        self.assertEqual(GENERATORS[1000015].reference.solve('2 2\n1 100\n2 1 1 50\n1 2 50 1\n'), '150\n')
        # 花费是 A*max v + B*max w（选边 1、3：5+3），不是各边 A*v+B*w 之和（那样是 12）。
        self.assertEqual(GENERATORS[1000015].reference.solve('3 3\n1 1\n1 2 5 1\n2 3 1 5\n1 3 3 3\n'), '8\n')
        # 窗口最值在左端、下一步滑出：出队写成 < i-k 会多留一步；k = n 只有一个窗口。
        self.assertEqual(GENERATORS[1000016].reference.solve('4 2\n1 9 9 0\n'), '1 9 0\n9 9 9\n')
        self.assertEqual(GENERATORS[1000016].reference.solve('3 3\n2 -5 7\n'), '-5\n7\n')
        # 第 c 个孩子在二叉树里深 c 层：菊花 h2 = 孩子数；中途回到根，根的孩子计数不能重置。
        self.assertEqual(GENERATORS[1000017].reference.solve('dududu\n#\n'), 'Tree 1: 1 => 3\n')
        self.assertEqual(GENERATORS[1000017].reference.solve('dduudduu\n#\n'), 'Tree 1: 2 => 3\n')

    def test_huffman_matches_exhaustive_optimal_merging(self):
        """枚举所有二元合并顺序，与哈夫曼贪心算法独立。"""
        from functools import lru_cache

        @lru_cache(None)
        def optimum(weights):
            if len(weights) < 2:
                return 0
            return min(weights[i] + weights[j] + optimum(tuple(sorted(
                [v for k, v in enumerate(weights) if k not in (i, j)] + [weights[i]+weights[j]])))
                for i in range(len(weights)) for j in range(i+1, len(weights)))

        module = GENERATORS[1000005]
        for weights in itertools.combinations_with_replacement(range(1, 5), 6):
            rows = [(w, weights.count(w)) for w in sorted(set(weights))]
            self.assertEqual(int(module.reference.solve(module.render(rows))), optimum(weights))

    def test_conflict_count_matches_all_pairs(self):
        rng = random.Random(2024)
        module = GENERATORS[1000006]
        for _ in range(60):
            points = [(rng.randrange(10), rng.randrange(10)) for _ in range(30)]
            count = sum(abs(y-v) <= abs(x-u)
                        for (x, y), (u, v) in itertools.combinations(points, 2))
            self.assertEqual(int(module.reference.solve(module.render(points))), count)

    def test_matching_checker_accepts_alternatives_and_rejects_bad_answers(self):
        checker = load(1000007, 'checker')
        self.assertTrue(checker.check('abc\n000\n', 'z\n', 'abca\n'))
        self.assertTrue(checker.check('abc\n100\n', 'a\n', 'abc\n'))
        self.assertTrue(checker.check('aaaaa\n11110\n', 'aa\n', 'aa\n'))
        for data, output, answer in [
            ('abc\n100\n', '-1', 'abc'),
            ('abc\n000\n', 'a', 'z'),
            ('aaaaa\n11110\n', 'a', 'aa'),
            ('ababa\n10100\n', 'ababa', 'aba'),
            ('abc\n100\n', 'A', 'abc'),
            ('abc\n100\n', 'a b', 'abc'),
            ('abc\n100\n', '', 'abc'),
            ('abc\n100\n', 'x'*1000002, 'abc'),
        ]:
            self.assertFalse(checker.check(data, output, answer), (data, output[:20]))

    def test_matching_exhaustive_small_strings(self):
        module = GENERATORS[1000007]
        checker = load(1000007, 'checker')
        for n in range(1, 6):
            for chars in itertools.product('ab', repeat=n):
                s = ''.join(chars)
                for bits in itertools.product('01', repeat=n):
                    p = ''.join(bits)
                    text = module.render(s, p)
                    answer = module.reference.solve(text)
                    self.assertEqual(answer.strip() != '-1', module.possible(s, p), (s, p))
                    self.assertTrue(checker.check(text, answer, answer), (s, p))

    def test_brackets_match_interval_dp_on_all_short_strings(self):
        """区间 DP 枚举所有配对方式，与栈贪心独立；穷举长度 1..4 的全部 8^n 个串。"""
        module = GENERATORS[1000013]
        for n in range(1, 5):
            for chars in itertools.product('<>{}[]()', repeat=n):
                text = ''.join(chars) + '\n'
                self.assertEqual(module.reference.solve(text), module.oracle(text), text)

    def test_tree_sum_matches_recursive_definition(self):
        rng = random.Random(2021)
        module = GENERATORS[1000014]
        for _ in range(200):
            items = []
            for _ in range(rng.randint(1, 3)):
                tree = module.random_tree(rng, rng.randint(0, 9), -4, 4)
                items.append((module.pick_target(rng, tree, rng.random() < 0.5), tree))
            text = module.render(rng, items, style=rng.randint(0, 2))
            self.assertTrue(module.valid(text), text)
            self.assertEqual(module.reference.solve(text), module.oracle(text), text)

    def test_magic_tower_matches_enumeration_of_attack(self):
        rng = random.Random(2021)
        module = GENERATORS[1000015]
        for _ in range(200):
            n = rng.randint(2, 6)
            edges = module.connected_edges(rng, n, rng.randint(n - 1, 12),
                                           lambda: rng.randint(1, 6), lambda: rng.randint(1, 6))
            text = module.render(n, rng.randint(1, 5), rng.randint(1, 5), edges)
            self.assertTrue(module.valid(text), text)
            self.assertEqual(module.reference.solve(text), module.oracle(text), text)

    def test_large_tree_answers_and_integer_width(self):
        data = lambda n, i: (BASE / f'{n}_made/data/{i}.out').read_text()
        # 等权树：每条新边必须是 w+1；长链删掉唯一叶子后的大小是 n-1。
        self.assertEqual(int(data(1000010, 18)), 100001*100000*99999//2 - 99999)
        self.assertEqual(int(data(1000010, 19)), 100000*99999 - 99999)
        self.assertEqual(int(data(1000011, 18)), 49999*49998//2)
        self.assertEqual(int(data(1000006, 18)), 200000*199999//2)
        # 魔塔：A=B=v=w=10^9 那组答案 2*10^18，超出 32 位、仍在 64 位内（C++ 要 long long）。
        self.assertEqual(int(data(1000015, 17)), 2 * 10**18)
        # 数字去重：n 取满 10^6；两两不同的 3*10^5 排列应原样输出。
        self.assertEqual(len((BASE / '1000012_made/data/15.in').read_text().split()), 2 + 10**6)
        self.assertEqual(data(1000012, 18).split(), (BASE / '1000012_made/data/18.in').read_text().split()[2:])
        # 滑动窗口：n 取满 10^6 的三组，窗口数是 n-k+1；k = n 只有一个窗口。
        for i, (n, k) in {18: (10**6, 900001), 19: (10**6, 999000), 20: (10**6, 10**6)}.items():
            self.assertEqual((BASE / f'1000016_made/data/{i}.in').read_text().split('\n')[0], f'{n} {k}')
            self.assertEqual([len(line.split()) for line in data(1000016, i).split('\n')[:2]], [n - k + 1] * 2)
        # 树的转换：菊花 h2 = 9999，链 h1 = h2 = 9999；100 棵树的编号连续到 100。
        self.assertEqual(data(1000017, 3), 'Tree 1: 1 => 9999\n')
        self.assertEqual(data(1000017, 4), 'Tree 1: 9999 => 9999\n')
        self.assertTrue(data(1000017, 19).split('\n')[-2].startswith('Tree 100: '))
        self.assertEqual(data(1000017, 19).count('\n'), 100)

    def test_reference_programs_accepted(self):
        for number in IDS:
            with self.subTest(problem=number):
                source = (BASE / f'{number}_made/samplecode.py').read_text()
                self.assertEqual(judge('private', str(number), 'python', source)['status'], 'Accepted')

    def test_public_matching_accepts_a_different_valid_answer(self):
        """公开题库沿用原题语义，不能退化为精确字符串比对。"""
        source = (BASE / '1000007_made/samplecode.py').read_text()
        source = source.replace("return s + 'a\\n'",
                                "return 'a' * (len(s)+1) + '\\n'")
        self.assertEqual(judge('practice', '1000007', 'python', source)['status'], 'Accepted')


    def test_wrong_answer_is_reported_as_wrong_answer(self):
        """checker 判错要退出 42：2026-12-06 前用的是 1，答错一律显示成 Judge Error。"""
        source = "print(-1)\n"  # 第 1 组（样例）答案是 aba
        for book in ('private', 'practice'):
            with self.subTest(book=book):
                self.assertEqual(judge(book, '1000007', 'python', source)['status'], 'Wrong Answer')

    def test_every_checker_uses_the_wrong_answer_exit_code(self):
        """所有逐题 checker 都用判题器约定的 42 表示答案错误，退出码 1 会被当成判题器出错。"""
        from judge import WRONG_ANSWER_EXIT
        tests = ROOT / 'data/openjudge/tests'
        for path in sorted(tests.rglob('checker.py')):
            with self.subTest(checker=str(path.relative_to(tests))):
                text = path.read_text(encoding='utf-8')
                self.assertTrue(str(WRONG_ANSWER_EXIT) in text or 'WRONG_ANSWER' in text, '没找到退出码 42')
                self.assertNotIn('else 1)', text)

    def test_public_practice_mirrors_are_identical_to_private_originals(self):
        """2026-12-02 发布到平台 practice 的六题：本站 practice 镜像与私有原题逐字节一致。"""
        import json
        catalog = json.loads((ROOT / 'data/openjudge/catalog.json').read_text(encoding='utf-8'))['problems']
        rows = {(p['book'], p['id']): p for p in catalog}
        for public, private in {'31844': 1000013, '31845': 1000012, '31846': 1000014, '31847': 1000015,
                               '31848': 1000016, '31849': 1000017}.items():
            with self.subTest(public=public):
                mirror = ROOT / f'data/openjudge/tests/30000-/{public}_made'
                origin = BASE / f'{private}_made'
                for name in ('samplecode.py', 'producecase.py'):
                    self.assertEqual((mirror / name).read_bytes(), (origin / name).read_bytes(), name)
                ins = sorted((origin / 'data').glob('*.*'))
                self.assertEqual(len(ins), 42)
                for path in ins:
                    self.assertEqual((mirror / 'data' / path.name).read_bytes(), path.read_bytes(), path.name)
                row = rows[('practice', public)]
                self.assertEqual(row['test_count'], 21)
                self.assertEqual(str(row['global_number']), public)
                self.assertEqual(row['test_cases'][0]['input'], f'tests/30000-/{public}_made/data/0.in')
                self.assertTrue((ROOT / f'data/openjudge/pages/practice__{public}.html').is_file())
                source = (mirror / 'samplecode.py').read_text()
                self.assertEqual(judge('practice', public, 'python', source)['status'], 'Accepted')

if __name__ == '__main__':
    unittest.main()
