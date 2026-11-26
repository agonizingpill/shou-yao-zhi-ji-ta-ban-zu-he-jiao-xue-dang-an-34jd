"""既有判别轴（axes）流程回归测试：确认 worker 增加课堂任务分支后旧计算不受影响。

运行（仓库根目录）：
    .venv/bin/python -I backend/tests/axes_flow_test.py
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
os.environ.setdefault('REDIS_URL', 'redis://127.0.0.1:6398/0')
os.environ.setdefault('SEED_DEMO', 'false')
os.environ.setdefault('CLAIM_TTL_SECONDS', '600')

import fakeredis  # noqa: E402
import httpx  # noqa: E402
import uvicorn  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

import core.db as db_mod  # noqa: E402

engine = create_engine('sqlite://', connect_args={'check_same_thread': False},
                       poolclass=StaticPool)
db_mod.engine = engine
txn_lock = threading.RLock()
_orig = db_mod.transaction


@contextmanager
def locked_transaction():
    with txn_lock:
        with _orig() as conn:
            yield conn


db_mod.transaction = locked_transaction

import core.queueing as queueing  # noqa: E402
fake_redis = fakeredis.FakeRedis(decode_responses=True)
queueing.broker = fake_redis

from core.app import app  # noqa: E402
from core.db import metadata, transaction  # noqa: E402
from domain.demo import FIXTURES  # noqa: E402

metadata.create_all(engine)
with transaction() as conn:
    for table, rows in FIXTURES:
        for row in rows:
            conn.execute(table.insert().values(**row))

stop = threading.Event()


def worker_loop():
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
BASE = f'http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}'

PASS = FAIL = 0


def check(name, cond, detail=''):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f'  PASS {name}')
    else:
        FAIL += 1
        print(f'  FAIL {name} {detail}')


with httpx.Client(base_url=BASE, timeout=30) as client:
    login = client.post('/auth/login',
                        json={'email': 'reviewer@demo.test',
                              'password': 'DemoC0de!2026'}).json()
    headers = {'Authorization': 'Bearer ' + login['token']}

    print('\n[A1] 旧 axes/fit-axes 计算仍然走单样段 calculate')
    r = client.post('/axes/fit-axes', headers=headers, json={'segment': 'SEG-03'})
    check('fit queued', r.status_code == 200 and r.json()['status'] == 'queued', r.text)
    token = r.json()['token']
    for _ in range(50):
        view = client.get(f'/compute/{token}', headers=headers).json()
        if view['status'] != 'queued':
            break
        time.sleep(0.1)
    check('fit ready', view['status'] == 'ready', str(view))
    check('single-target result shape',
          set(view['result']) == {'label', 'confidence', 'coordinates',
                                  'holdout_accuracy', 'held_out'}, str(view['result']))

    print('\n[A2] record-axis 入账不受影响')
    r = client.post('/axes/record-axis', headers=headers,
                    json={'code': 'AXIS-REG', 'token': token})
    check('axis recorded', r.status_code == 200 and r.json()['code'] == 'AXIS-REG', r.text)

    print('\n[A3] segments/verify-segment 旧接口仍可用')
    # 先登记一个未对拍样段再复核
    r = client.post('/segments/record-segment', headers=headers,
                    json={'code': 'SEG-REG', 'loom': 'LM-EAST', 'pattern': '斜纹',
                          'right_rate': 1.9, 'left_rate': 2.7, 'pause': 0.62})
    check('segment recorded', r.status_code == 200, r.text)
    r = client.post('/segments/verify-segment', headers=headers, json={'segment': 'SEG-REG'})
    check('segment verified', r.status_code == 200 and r.json()['checked'] is True, r.text)

stop.set()
server.should_exit = True
print(f'\n==== {PASS} passed, {FAIL} failed ====')
sys.exit(1 if FAIL else 0)
