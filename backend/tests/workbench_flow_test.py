"""工作台端到端测试：SQLite + fakeredis + 真实 uvicorn 服务，不依赖 Docker。

运行（仓库根目录）：
    .venv/bin/python -I backend/tests/workbench_flow_test.py
"""
import os
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault('DATABASE_URL', 'sqlite://')
os.environ.setdefault('JWT_SECRET', 'test-secret')
os.environ.setdefault('REDIS_URL', 'redis://127.0.0.1:6399/0')
os.environ.setdefault('SEED_DEMO', 'false')
os.environ.setdefault('CLAIM_TTL_SECONDS', '600')

import fakeredis  # noqa: E402
import httpx  # noqa: E402
import uvicorn  # noqa: E402
from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

import core.db as db_mod  # noqa: E402

# 全进程共享一个内存 SQLite
engine = create_engine(
    'sqlite://',
    connect_args={'check_same_thread': False},
    poolclass=StaticPool,
)
db_mod.engine = engine

# SQLite 无行锁，用进程锁模拟 MySQL 行锁串行化效果
txn_lock = threading.RLock()
_original_transaction = db_mod.transaction


@contextmanager
def locked_transaction():
    with txn_lock:
        with _original_transaction() as conn:
            yield conn


db_mod.transaction = locked_transaction

import core.queueing as queueing  # noqa: E402
fake_redis = fakeredis.FakeRedis(decode_responses=True)
queueing.broker = fake_redis

from core.audit import audit  # noqa: E402
from core.app import app  # noqa: E402
from core.db import metadata, transaction  # noqa: E402
from domain import workbench_service as service  # noqa: E402
from domain.demo import FIXTURES  # noqa: E402
from domain.looms_model import looms  # noqa: E402
from domain.segments_model import segments  # noqa: E402
from domain.workbench_model import workbench_claims, workbench_predictions  # noqa: E402

metadata.create_all(engine)
with transaction() as conn:
    for table, rows in FIXTURES:
        for row in rows:
            conn.execute(table.insert().values(**row))

stop = threading.Event()


def worker_loop():
    """后台消费计算队列（fakeredis 的阻塞命令可跨线程工作）。"""
    import json
    from domain.learning import calculate, calculate_lesson
    while not stop.is_set():
        item = fake_redis.blmove('compute_requests', 'compute_requests:processing',
                                 timeout=1, src='LEFT', dest='RIGHT')
        if item is None:
            continue
        job = json.loads(item)
        status = {'owner': job['owner'], 'input': job['input']}
        calc = calculate_lesson if job['input'].get('kind') == 'lesson_predictions' else calculate
        status.update(status='ready', result=calc(job['input']))
        pipe = fake_redis.pipeline()
        pipe.set(f'compute:{job["token"]}', json.dumps(status, allow_nan=False), ex=86400)
        pipe.lrem('compute_requests:processing', 1, item)
        pipe.execute()


threading.Thread(target=worker_loop, daemon=True).start()

config = uvicorn.Config(app, host='127.0.0.1', port=0, log_level='warning')
server = uvicorn.Server(config)
threading.Thread(target=server.run, daemon=True).start()
for _ in range(100):
    if server.started and server.servers:
        break
    time.sleep(0.1)
PORT = server.servers[0].sockets[0].getsockname()[1]
BASE = f'http://127.0.0.1:{PORT}'
assert httpx.get(f'{BASE}/health').status_code == 200

PASS, FAIL = 0, 0


def check(name, condition, detail=''):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f'  PASS {name}')
    else:
        FAIL += 1
        print(f'  FAIL {name} {detail}')


def wait_compute(client, token, headers):
    for _ in range(50):
        view = client.get(f'/compute/{token}', headers=headers).json()
        if view['status'] != 'queued':
            return view
        time.sleep(0.1)
    raise AssertionError('compute timeout')


def login(client, role):
    resp = client.post('/auth/login', json={'email': f'{role}@demo.test',
                                            'password': 'DemoC0de!2026'})
    assert resp.status_code == 200, resp.text
    return {'Authorization': 'Bearer ' + resp.json()['token']}


with httpx.Client(base_url=BASE, timeout=30) as client:
    op = login(client, 'operator')
    op2 = login(client, 'operator')  # 第二位技师（另一会话，演示账号同身份）
    reviewer = login(client, 'reviewer')
    viewer = login(client, 'viewer')
    LESSON = '上午练习'

    print('\n[1] 权限：只读访客不能触发判别计算')
    r = client.post('/workbench/predict', headers=viewer,
                    json={'loom': 'LM-EAST', 'lesson': LESSON})
    check('viewer forbidden', r.status_code == 403, r.text)

    print('\n[2] 提交本节课堂判别计算（同架已对拍训练，同模型判全部待对拍）')
    r = client.post('/workbench/predict', headers=op,
                    json={'loom': 'LM-EAST', 'lesson': LESSON})
    check('predict queued', r.status_code == 200 and r.json()['status'] == 'queued', r.text)
    token = r.json()['token']
    view = wait_compute(client, token, op)
    check('compute ready', view['status'] == 'ready', str(view))
    preds = view['result']['predictions']
    check('six target predictions', len(preds) == 6, str(view['result']))
    check('all confidences valid', all(0 <= p['confidence'] <= 1 for p in preds))
    check('same model key for whole lesson', len(view['input'].get('model_key', '')) == 32)

    print('\n[3] 计算号只认提交人/复核员')
    r = client.get(f'/compute/{token}', headers=viewer)
    check('viewer cannot view compute', r.status_code == 403)
    r = client.get(f'/compute/{token}', headers=reviewer)
    check('reviewer can view compute', r.status_code == 200)

    print('\n[4] 入账判别记录')
    r = client.post('/workbench/record-predictions', headers=op,
                    json={'loom': 'LM-EAST', 'lesson': LESSON, 'token': token})
    check('recorded', r.status_code == 200, r.text)
    check('six recorded ids', len(r.json()['recorded']) == 6, r.text)

    print('\n[5] 看板：先给未占名额的纹样各挑把握最低，余位按把握升序，容量 4')
    r = client.get('/workbench', headers=op, params={'lesson': LESSON, 'loom': 'LM-EAST'})
    board = r.json()['boards'][0]
    check('capacity 4', board['capacity'] == 4 and board['remaining_slots'] == 4)
    claimable = board['claimable']
    check('claimable truncated to capacity', len(claimable) == 4)
    first_three_suggestions = {row['suggestion'] for row in claimable[:3]}
    check('first three cover all three patterns',
          first_three_suggestions == {'平纹', '斜纹', '缎纹'}, str(first_three_suggestions))
    for pat in ('平纹', '斜纹', '缎纹'):
        same_pat = sorted((p for p in board['predictions'] if p['suggestion'] == pat),
                          key=lambda p: (p['confidence'], p['segment']))
        pick = next(p for p in claimable[:3] if p['suggestion'] == pat)
        check(f'{pat} lowest confidence first', pick['segment'] == same_pat[0]['segment'],
              f"{pick} vs {same_pat[0]}")
    rest = [p for p in board['predictions'] if p['segment']
            not in {c['segment'] for c in claimable[:3]}]
    check('fourth slot is next lowest confidence',
          claimable[3]['segment']
          == sorted(rest, key=lambda p: (p['confidence'], p['segment']))[0]['segment'])

    print('\n[6] 领样第一位：领排序第一的段')
    first_seg = claimable[0]['segment']
    r = client.post('/workbench/claim', headers=op,
                    json={'loom': 'LM-EAST', 'lesson': LESSON, 'segment': first_seg})
    check('claim ok', r.status_code == 200, r.text)
    claim_id = r.json()['claim']
    check('ttl returned', r.json()['ttl_seconds'] == 600)
    print('\n[7] 两位技师同时领同一段，只交给一人')
    fresh_seg = claimable[1]['segment']
    barrier = threading.Barrier(2)
    results = []

    def concurrent_claim(headers):
        barrier.wait()
        resp = httpx.post(f'{BASE}/workbench/claim', headers=headers, timeout=30,
                          json={'loom': 'LM-EAST', 'lesson': LESSON, 'segment': fresh_seg})
        results.append((resp.status_code, resp.json() if resp.status_code == 200 else None))

    t1 = threading.Thread(target=concurrent_claim, args=(op,))
    t2 = threading.Thread(target=concurrent_claim, args=(op2,))
    t1.start(); t2.start(); t1.join(); t2.join()
    check('exactly one winner', sorted(s for s, _ in results) == [200, 409],
          str(sorted(s for s, _ in results)))
    fresh_claim_id = next(body['claim'] for status, body in results if status == 200)

    print('\n[8] 交对拍只认本人仍有效的领样凭据')
    r = client.post('/workbench/submit-check', headers=reviewer, json={'claim': claim_id})
    check('reviewer cannot use operator claim', r.status_code == 409, r.text)
    r = client.post('/workbench/submit-check', headers=op, json={'claim': 'CLAIM-NOT-EXIST'})
    check('unknown credential rejected', r.status_code == 404, r.text)

    print('\n[9] 本人有效凭据交对拍，样段转 checked 且名额仍占')
    r = client.post('/workbench/submit-check', headers=op, json={'claim': claim_id})
    check('submit ok', r.status_code == 200 and r.json()['status'] == 'submitted', r.text)
    with transaction() as conn:
        checked = conn.execute(
            select(segments.c.checked).where(segments.c.code == first_seg)).scalar()
    check('segment marked checked', checked is True)

    print('\n[10] 重复交对拍被拒')
    r = client.post('/workbench/submit-check', headers=op, json={'claim': claim_id})
    check('double submit rejected', r.status_code == 409, r.text)

    print('\n[11] 已对拍段被排除出待领；[9] 已对拍 1 段 + [7] 已领 1 段，共占 2 名额')
    r = client.get('/workbench', headers=op, params={'lesson': LESSON, 'loom': 'LM-EAST'})
    board = r.json()['boards'][0]
    check('two slots used', board['used_slots'] == 2 and board['remaining_slots'] == 2)
    check('checked segment absent from claimable',
          all(c['segment'] != first_seg for c in board['claimable']))
    check('held segment absent from claimable',
          all(c['segment'] != fresh_seg for c in board['claimable']))

    print('\n[12] 领样十分钟没交自动腾位（临时把 TTL 缩到 1 秒）')
    second_seg = board['claimable'][0]['segment']
    other_seg = board['claimable'][1]['segment']
    os.environ['CLAIM_TTL_SECONDS'] = '1'
    try:
        r = client.post('/workbench/claim', headers=op2,
                        json={'loom': 'LM-EAST', 'lesson': LESSON, 'segment': second_seg})
        check('second claim ok', r.status_code == 200, r.text)
        second_claim = r.json()['claim']
        check('short ttl applied', r.json()['ttl_seconds'] == 1)
        time.sleep(1.6)
        # 过期凭据交对拍被拒
        r = client.post('/workbench/submit-check', headers=op2, json={'claim': second_claim})
        check('expired claim cannot submit', r.status_code == 409, r.text)
        # 用另一段的正常领样触发超时清扫，把过期状态落库（不抢占 second_seg）
        r = client.post('/workbench/claim', headers=op,
                        json={'loom': 'LM-EAST', 'lesson': LESSON, 'segment': other_seg})
        check('other segment claim triggers sweep', r.status_code == 200, r.text)
        other_claim = r.json()['claim']
        with transaction() as conn:
            status_val = conn.execute(
                select(workbench_claims.c.status)
                .where(workbench_claims.c.id == second_claim)).scalar()
        check('expired row keeps audit trail', status_val == 'expired', status_val)
        # 腾位后同一段可被重新领走，凭据编号复用
        r = client.post('/workbench/claim', headers=op,
                        json={'loom': 'LM-EAST', 'lesson': LESSON, 'segment': second_seg})
        check('re-claim after expiry ok', r.status_code == 200, r.text)
        check('same claim credential reused', r.json()['claim'] == second_claim)
    finally:
        os.environ['CLAIM_TTL_SECONDS'] = '600'

    print('\n[13] 迟到的判别记录：重排待领，已领/已对拍仍占名额')
    r = client.post('/workbench/submit-check', headers=op, json={'claim': second_claim})
    check('submit second', r.status_code == 200, r.text)
    with transaction() as conn:
        conn.execute(segments.insert().values(
            code='SEG-LATE', loom='LM-EAST', pattern='斜纹',
            right_rate=1.3, left_rate=3.1, pause=0.5, checked=False))
    r = client.post('/workbench/predict', headers=op,
                    json={'loom': 'LM-EAST', 'lesson': LESSON})
    view2 = wait_compute(client, r.json()['token'], op)
    check('late compute ready', view2['status'] == 'ready')
    r = client.post('/workbench/record-predictions', headers=op,
                    json={'loom': 'LM-EAST', 'lesson': LESSON, 'token': r.json()['token']})
    check('late predictions recorded', r.status_code == 200, r.text)
    late_id = service.scope_id('PRED', LESSON, 'LM-EAST', 'SEG-LATE')
    check('late segment included', late_id in r.json()['recorded'], r.text)
    r = client.get('/workbench', headers=op, params={'lesson': LESSON, 'loom': 'LM-EAST'})
    board = r.json()['boards'][0]
    # [9] first_seg 已对拍、[7] fresh_seg 持有、[12] other_seg 持有、second_seg 刚重领 → 共 4 名额
    check('four slots occupied', board['used_slots'] == 4, str(board['used_slots']))
    check('submitted segments never re-queued',
          all(c['segment'] not in {first_seg, second_seg}
              for c in board['claimable']))

    print('\n[14] 容量打满后拒绝新领样')
    r = client.get('/workbench', headers=op, params={'lesson': LESSON, 'loom': 'LM-EAST'})
    check('no slot remains', r.json()['boards'][0]['remaining_slots'] == 0,
          str(r.json()['boards'][0]['remaining_slots']))
    with transaction() as conn:
        all_pred_segments = {row['segment'] for row in conn.execute(
            select(workbench_predictions.c.segment).where(
                workbench_predictions.c.lesson == LESSON)).mappings()}
    occupied = {row['segment'] for row in r.json()['boards'][0]['claims']
                if row['status'] in ('held', 'submitted')}
    overflow = sorted(all_pred_segments - occupied)
    if overflow:
        rr = client.post('/workbench/claim', headers=op,
                         json={'loom': 'LM-EAST', 'lesson': LESSON, 'segment': overflow[0]})
        check('full capacity rejected', rr.status_code == 409, rr.text)

    print('\n[15] 节次与织架隔离：另一节课名额独立')
    r = client.post('/workbench/predict', headers=op,
                    json={'loom': 'LM-EAST', 'lesson': '下午练习'})
    view3 = wait_compute(client, r.json()['token'], op)
    check('afternoon compute ready', view3['status'] == 'ready')
    r = client.post('/workbench/record-predictions', headers=op,
                    json={'loom': 'LM-EAST', 'lesson': '下午练习', 'token': r.json()['token']})
    check('other lesson predictions', r.status_code == 200, r.text)
    r = client.get('/workbench', headers=op, params={'lesson': '下午练习'})
    afternoon = next(b for b in r.json()['boards'] if b['lesson'] == '下午练习')
    check('afternoon fresh capacity',
          afternoon['used_slots'] == 0 and afternoon['remaining_slots'] == 4)

    print('\n[16] 无训练样段的织架拒绝建模')
    with transaction() as conn:
        conn.execute(looms.insert().values(
            code='LM-EMPTY', machine='测试机', pedal_count=2, mapping_signed=False))
    r = client.post('/workbench/predict', headers=op,
                    json={'loom': 'LM-EMPTY', 'lesson': LESSON})
    check('insufficient archive rejected', r.status_code == 409, r.text)

    print('\n[17] 任务与节次不符拒绝入账')
    r = client.post('/workbench/record-predictions', headers=op,
                    json={'loom': 'LM-EAST', 'lesson': '别的课', 'token': token})
    check('lesson mismatch rejected', r.status_code == 409, r.text)

    print('\n[18] 审计留痕')
    with transaction() as conn:
        ops = [row[0] for row in conn.execute(select(audit.c.operation)).all()]
    check('audit recorded',
          'workbench.claim' in ops and 'workbench.submit_check' in ops
          and 'workbench.predict' in ops, str(ops))

    print('\n[19] 织架隔离：两台织架在同节次名额独立、凭据按织架区分')
    with transaction() as conn:
        conn.execute(looms.insert().values(
            code='LM-WEST2', machine='松木四框', pedal_count=6, mapping_signed=False))
        checked_rows = [
            ('SEG-X1', '斜纹', 1.9, 2.7, 0.62), ('SEG-X2', '斜纹', 1.95, 2.75, 0.63),
            ('SEG-X3', '平纹', 1.3, 3.1, 0.52), ('SEG-X4', '平纹', 1.25, 3.15, 0.55),
            ('SEG-X5', '缎纹', 2.6, 2.1, 0.72)]
        for code, pattern, rr, lr, pause in checked_rows:
            conn.execute(segments.insert().values(
                code=code, loom='LM-WEST2', pattern=pattern,
                right_rate=rr, left_rate=lr, pause=pause, checked=True))
        conn.execute(segments.insert().values(
            code='SEG-X6', loom='LM-WEST2', pattern='斜纹',
            right_rate=1.85, left_rate=2.8, pause=0.6, checked=False))
    r = client.post('/workbench/predict', headers=op,
                    json={'loom': 'LM-WEST2', 'lesson': LESSON})
    check('second loom predict queued', r.status_code == 200, r.text)
    view4 = wait_compute(client, r.json()['token'], op)
    check('second loom compute ready', view4['status'] == 'ready')
    r = client.post('/workbench/record-predictions', headers=op,
                    json={'loom': 'LM-WEST2', 'lesson': LESSON, 'token': r.json()['token']})
    check('second loom predictions recorded', r.status_code == 200, r.text)
    r = client.get('/workbench', headers=op, params={'lesson': LESSON})
    west2 = next(b for b in r.json()['boards'] if b['loom'] == 'LM-WEST2')
    check('second loom independent capacity', west2['used_slots'] == 0)
    west2_seg = west2['claimable'][0]['segment']
    r = client.post('/workbench/claim', headers=op,
                    json={'loom': 'LM-WEST2', 'lesson': LESSON, 'segment': west2_seg})
    check('claim on second loom ok', r.status_code == 200, r.text)
    west2_claim = r.json()['claim']
    r = client.get('/workbench', headers=op, params={'lesson': LESSON})
    east_ids = {c['id'] for b in r.json()['boards'] if b['loom'] == 'LM-EAST'
                for c in b['claims']}
    check('scoped credential distinct', west2_claim not in east_ids)
    west2_board = next(b for b in r.json()['boards'] if b['loom'] == 'LM-WEST2')
    check('second loom slot independent from full east board',
          west2_board['used_slots'] == 1 and west2_board['remaining_slots'] == 3)

stop.set()
server.should_exit = True
print(f'\n==== {PASS} passed, {FAIL} failed ====')
sys.exit(1 if FAIL else 0)
