"""名额排序规则的纯单元测试，不依赖数据库或网络。

运行（仓库根目录）：
    .venv/bin/python -I backend/tests/ranking_test.py
"""
import os
import sys
from pathlib import Path

os.environ.setdefault('DATABASE_URL', 'sqlite://')
os.environ.setdefault('JWT_SECRET', 'test-secret')
os.environ.setdefault('REDIS_URL', 'redis://127.0.0.1:6397/0')

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from domain.workbench_service import rank_candidates  # noqa: E402

PASS = FAIL = 0


def check(name, cond, detail=''):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f'  PASS {name}')
    else:
        FAIL += 1
        print(f'  FAIL {name} {detail}')


def pred(segment, suggestion, confidence):
    return {'segment': segment, 'suggestion': suggestion, 'confidence': confidence}


# 三类纹样，把握（confidence）故意交错
preds = [
    pred('S1', '平纹', 0.90), pred('S2', '平纹', 0.40),
    pred('S3', '斜纹', 0.80), pred('S4', '斜纹', 0.30),
    pred('S5', '缎纹', 0.70), pred('S6', '缎纹', 0.20),
]

print('\n[R1] 无占用：先每纹样各取最低把握，再按全局把握补位')
ranked = rank_candidates(preds, set(), set())
segs = [r['segment'] for r in ranked]
# 第一梯队：平纹最低 S2(0.40)、斜纹最低 S4(0.30)、缎纹最低 S6(0.20)
check('first picks are per-pattern minima',
      set(segs[:3]) == {'S2', 'S4', 'S6'}, str(segs))
# 第一梯队内部也按把握升序
check('first tier sorted by confidence', segs[:3] == ['S6', 'S4', 'S2'], str(segs))
# 余位按把握从低到高：S5(0.70) S3(0.80) S1(0.90)
check('rest sorted globally by confidence', segs[3:] == ['S5', 'S3', 'S1'], str(segs))

print('\n[R2] 已占用一个纹样：该纹样不再优先，且占用段被剔除')
ranked = rank_candidates(preds, {'S6'}, {'缎纹'})
segs = [r['segment'] for r in ranked]
check('occupied segment removed', 'S6' not in segs)
check('缎纹 skipped in first tier', set(segs[:2]) == {'S2', 'S4'}, str(segs))
check('full order', segs == ['S4', 'S2', 'S5', 'S3', 'S1'], str(segs))

print('\n[R3] 同把握时按样段号稳定排序')
tie = [pred('B', '平纹', 0.5), pred('A', '斜纹', 0.5), pred('C', '缎纹', 0.5)]
segs = [r['segment'] for r in rank_candidates(tie, set(), set())]
check('tie broken by segment code', segs == ['A', 'B', 'C'], str(segs))

print('\n[R4] 只出现两类纹样时不会编造第三类')
two = [pred('A', '平纹', 0.5), pred('B', '平纹', 0.2), pred('C', '斜纹', 0.7)]
segs = [r['segment'] for r in rank_candidates(two, set(), set())]
# 第一梯队：每纹样最低 → B(平纹 0.2)、C(斜纹 0.7)，按把握排；余位再补 A
check('two patterns only', segs == ['B', 'C', 'A'], str(segs))

print('\n[R5] 全部占用后没有可领段')
check('empty when all occupied',
      rank_candidates(preds, {p['segment'] for p in preds}, {'平纹', '斜纹', '缎纹'}) == [])

print(f'\n==== {PASS} passed, {FAIL} failed ====')
sys.exit(1 if FAIL else 0)
