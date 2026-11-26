import hashlib
import time
from datetime import datetime, timezone

from sqlalchemy import delete, select

from core.config import WORKBENCH_CAPACITY, claim_ttl_seconds
from core.queueing import result, submit
from core.records import get, need, scan
from domain.looms_model import looms
from domain.segments_model import segments
from domain.workbench_model import workbench_claims, workbench_predictions

PATTERNS = ('平纹', '斜纹', '缎纹')


def now_ts():
    """统一用 epoch 秒落库，避免不同数据库对 DATETIME 精度处理不一致。"""
    return time.time()


def iso(ts):
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def scope_id(prefix, lesson, loom, segment):
    """节次+织架+样段范围内唯一的编号（列长 64，散列防中文/超长）。"""
    digest = hashlib.sha256(f'{lesson}|{loom}|{segment}'.encode('utf-8')).hexdigest()[:16]
    return f'{prefix}-{digest}'


def model_key_for(archive):
    raw = '|'.join(f"{row['code']}:{row['pattern']}:{row['right_rate']}:{row['left_rate']}:{row['pause']}"
                   for row in sorted(archive, key=lambda row: row['code']))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:32]


def lesson_rows(conn, table, lesson, loom):
    rows = conn.execute(select(table).where(table.c.lesson == lesson, table.c.loom == loom)
                        .order_by(table.c.segment)).mappings().all()
    return [dict(row) for row in rows]


def sweep_expired(conn, lesson, loom, now):
    """超时未交的领样腾位：只改状态，不删行，保留审计痕迹。"""
    stale = conn.execute(
        select(workbench_claims).where(
            workbench_claims.c.lesson == lesson,
            workbench_claims.c.loom == loom,
            workbench_claims.c.status == 'held',
            workbench_claims.c.expires_at <= now)
        .with_for_update()).mappings().all()
    for row in stale:
        conn.execute(workbench_claims.update()
                     .where(workbench_claims.c.id == row['id'])
                     .values(status='expired'))
    return len(stale)


def occupied_claims(conn, lesson, loom):
    """已领（held）和已对拍（submitted）都占名额。"""
    rows = conn.execute(select(workbench_claims).where(
        workbench_claims.c.lesson == lesson,
        workbench_claims.c.loom == loom,
        workbench_claims.c.status.in_(('held', 'submitted')))).mappings().all()
    return [dict(row) for row in rows]


def rank_candidates(predictions, occupied_segments, occupied_patterns):
    """名额排序：先给未占名额的预测纹样各挑把握最低的一段，余位按把握从低到高补。

    返回的整段序列按把握（次按样段号）升序；第一梯队保证每个未占名额的纹样
    至少有其最低把握段入选，剩余名额再从全部未占样段里按把握补位。
    """
    pool = sorted(
        (row for row in predictions if row['segment'] not in occupied_segments),
        key=lambda row: (row['confidence'], row['segment']))
    first_tier, picked = [], set()
    for pattern in PATTERNS:
        if pattern in occupied_patterns:
            continue
        for row in pool:
            if row['suggestion'] == pattern and row['segment'] not in picked:
                first_tier.append(row)
                picked.add(row['segment'])
                break
    # 第一梯队内部同样按把握从低到高，保证整列是一条可直接领取的有序队列
    first_tier.sort(key=lambda row: (row['confidence'], row['segment']))
    rest = [row for row in pool if row['segment'] not in picked]
    return first_tier + rest


def occupied_patterns_for(predictions, held_segments):
    suggestion = {row['segment']: row['suggestion'] for row in predictions}
    return {suggestion[seg] for seg in held_segments if seg in suggestion}


def predict(conn, user, data):
    get(conn, looms, data.loom)
    all_segments = scan(conn, segments)
    archive = sorted((row for row in all_segments
                      if row['loom'] == data.loom and row['checked']),
                     key=lambda row: row['code'])
    targets = [row for row in all_segments
               if row['loom'] == data.loom and not row['checked']]
    need(len(archive) >= 4 and len({row['pattern'] for row in archive}) >= 2,
         '同架已对拍样段不足，暂不能训练本节判别模型')
    need(targets, '该织架没有待对拍样段')
    payload = {'kind': 'lesson_predictions', 'lesson': data.lesson, 'loom': data.loom,
               'model_key': model_key_for(archive), 'archive': archive, 'targets': targets}
    return submit(user, payload)


def record_predictions(conn, user, data):
    run = result(user, data.token)
    job_input = run['input']
    need(job_input.get('kind') == 'lesson_predictions', '计算号不是课堂判别任务')
    need(job_input['loom'] == data.loom and job_input['lesson'] == data.lesson,
         '计算任务与填写的织架或节次不一致')
    get(conn, looms, data.loom)
    current = {row['code']: row for row in scan(conn, segments) if row['loom'] == data.loom}
    stats = run['result']
    now = now_ts()
    recorded, skipped = [], []
    for item in stats['predictions']:
        segment = current.get(item['segment'])
        # 迟到的计算结果：期间已对拍的样段不再需要本节判纹样
        if segment is None or segment['checked']:
            skipped.append(item['segment'])
            continue
        conn.execute(delete(workbench_predictions).where(
            workbench_predictions.c.lesson == data.lesson,
            workbench_predictions.c.loom == data.loom,
            workbench_predictions.c.segment == item['segment']))
        pred_id = scope_id('PRED', data.lesson, data.loom, item['segment'])
        conn.execute(workbench_predictions.insert().values(
            id=pred_id, lesson=data.lesson, loom=data.loom, segment=item['segment'],
            suggestion=item['label'], confidence=item['confidence'],
            model_key=job_input['model_key'], token=data.token, created_at=now))
        recorded.append(pred_id)
    need(recorded, '计算结果里的样段均已对拍，本节没有可入账的判别')
    return {'recorded': recorded, 'skipped': skipped, 'model_key': job_input['model_key'],
            'holdout_accuracy': stats.get('holdout_accuracy'), 'token': data.token}


def claim(conn, user, data):
    now = now_ts()
    # 织架行锁串行化同一织架的并发领样，保证“同一段只交给一人”和名额计数一致
    get(conn, looms, data.loom, lock=True)
    sweep_expired(conn, data.lesson, data.loom, now)
    target = get(conn, segments, data.segment, lock=True)
    need(target['loom'] == data.loom, '样段不属于该织架')
    need(not target['checked'], '样段已完成对拍')
    predictions = lesson_rows(conn, workbench_predictions, data.lesson, data.loom)
    prediction = next((row for row in predictions if row['segment'] == data.segment), None)
    need(prediction is not None, '该样段还没有本节判别纹样，先提交课堂判别计算')
    active = occupied_claims(conn, data.lesson, data.loom)
    held_segments = {row['segment'] for row in active}
    need(data.segment not in held_segments, '该样段已由技师领走')
    ranked = rank_candidates(
        predictions, held_segments, occupied_patterns_for(predictions, held_segments))
    need(any(row['segment'] == data.segment for row in ranked), '该样段不在本节待领排序中')
    need(len(active) < WORKBENCH_CAPACITY, f'本节名额已满（每架每节 {WORKBENCH_CAPACITY} 段）')
    existing = conn.execute(select(workbench_claims).where(
        workbench_claims.c.lesson == data.lesson,
        workbench_claims.c.loom == data.loom,
        workbench_claims.c.segment == data.segment)).mappings().first()
    claim_id = existing['id'] if existing else scope_id('CLAIM', data.lesson, data.loom, data.segment)
    ttl = claim_ttl_seconds()
    expires = now + ttl
    if existing:
        conn.execute(workbench_claims.update().where(workbench_claims.c.id == claim_id).values(
            loom=data.loom, technician=user['sub'], status='held',
            claimed_at=now, expires_at=expires, submitted_at=None))
    else:
        conn.execute(workbench_claims.insert().values(
            id=claim_id, lesson=data.lesson, loom=data.loom, segment=data.segment,
            technician=user['sub'], status='held', claimed_at=now, expires_at=expires))
    return {'claim': claim_id, 'segment': data.segment, 'loom': data.loom,
            'lesson': data.lesson, 'technician': user['sub'], 'status': 'held',
            'claimed_at': iso(now), 'expires_at': iso(expires), 'ttl_seconds': ttl}


def submit_check(conn, user, data):
    now = now_ts()
    row = conn.execute(select(workbench_claims).where(workbench_claims.c.id == data.claim)
                       .with_for_update()).mappings().first()
    if row is None:
        from fastapi import HTTPException
        raise HTTPException(404, detail='领样凭据不存在')
    row = dict(row)
    # 交对拍只认本人仍有效的领样凭据
    need(row['technician'] == user['sub'], '领样凭据属于其他技师，不能代为交对拍')
    need(row['status'] == 'held', '领样凭据已失效或已交过对拍')
    need(row['expires_at'] > now, '领样已超过十分钟，名额已腾出，请重新领样')
    segment = get(conn, segments, row['segment'], lock=True)
    need(not segment['checked'], '样段已完成对拍')
    conn.execute(workbench_claims.update().where(workbench_claims.c.id == data.claim).values(
        status='submitted', submitted_at=now))
    conn.execute(segments.update().where(segments.c.code == row['segment']).values(checked=True))
    return dict(conn.execute(select(workbench_claims).where(
        workbench_claims.c.id == data.claim)).mappings().first())


def _view_claim(row):
    return {**row,
            'claimed_at': iso(row['claimed_at']),
            'expires_at': iso(row['expires_at']),
            'submitted_at': iso(row['submitted_at'])}


def board(conn, lesson=None, loom=None):
    now = now_ts()
    pred_query = select(workbench_predictions).order_by(
        workbench_predictions.c.lesson, workbench_predictions.c.loom,
        workbench_predictions.c.confidence, workbench_predictions.c.segment)
    claim_query = select(workbench_claims).order_by(
        workbench_claims.c.lesson, workbench_claims.c.loom, workbench_claims.c.segment)
    if lesson:
        pred_query = pred_query.where(workbench_predictions.c.lesson == lesson)
        claim_query = claim_query.where(workbench_claims.c.lesson == lesson)
    if loom:
        pred_query = pred_query.where(workbench_predictions.c.loom == loom)
        claim_query = claim_query.where(workbench_claims.c.loom == loom)
    predictions = [dict(row) for row in conn.execute(pred_query).mappings().all()]
    claims = [dict(row) for row in conn.execute(claim_query).mappings().all()]

    scopes = sorted({(row['lesson'], row['loom']) for row in predictions}
                    | {(row['lesson'], row['loom']) for row in claims})
    boards = []
    for scope_lesson, scope_loom in scopes:
        scope_preds = [row for row in predictions
                       if row['lesson'] == scope_lesson and row['loom'] == scope_loom]
        scope_claims = [row for row in claims
                        if row['lesson'] == scope_lesson and row['loom'] == scope_loom]
        for row in scope_claims:
            if row['status'] == 'held' and row['expires_at'] <= now:
                row['status'] = 'expired'
        active = [row for row in scope_claims if row['status'] in ('held', 'submitted')]
        held_segments = {row['segment'] for row in active}
        occupied_patterns = occupied_patterns_for(scope_preds, held_segments)
        ranked = rank_candidates(scope_preds, held_segments, occupied_patterns)
        remaining = max(0, WORKBENCH_CAPACITY - len(active))
        boards.append({
            'lesson': scope_lesson,
            'loom': scope_loom,
            'capacity': WORKBENCH_CAPACITY,
            'used_slots': len(active),
            'remaining_slots': remaining,
            'claimable': ranked[:remaining],
            'predictions': scope_preds,
            'claims': [_view_claim(row) for row in scope_claims],
            'now': iso(now),
        })
    return {'capacity': WORKBENCH_CAPACITY, 'ttl_seconds': claim_ttl_seconds(), 'boards': boards}
