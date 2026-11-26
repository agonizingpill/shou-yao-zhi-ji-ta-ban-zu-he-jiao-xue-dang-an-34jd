from fastapi import APIRouter, Depends

from core.audit import record
from core.auth import actor, allow
from core.db import transaction
from domain import workbench_service as service
from domain.workbench_schemas import ClaimSegment, PredictLesson, RecordPredictions, SubmitCheck

router = APIRouter()


@router.get('/workbench')
def workbench_board(lesson: str | None = None, loom: str | None = None,
                    user=Depends(actor)):
    with transaction() as conn:
        return service.board(conn, lesson=lesson, loom=loom)


@router.post('/workbench/predict')
def predict(data: PredictLesson, user=Depends(actor)):
    allow(user, ('operator', 'reviewer'))
    with transaction() as conn:
        output = service.predict(conn, user, data)
        record(conn, user, 'workbench.predict')
        return output


@router.post('/workbench/record-predictions')
def record_predictions(data: RecordPredictions, user=Depends(actor)):
    allow(user, ('operator', 'reviewer'))
    with transaction() as conn:
        output = service.record_predictions(conn, user, data)
        record(conn, user, 'workbench.record_predictions')
        return output


@router.post('/workbench/claim')
def claim(data: ClaimSegment, user=Depends(actor)):
    allow(user, ('operator', 'reviewer'))
    with transaction() as conn:
        output = service.claim(conn, user, data)
        record(conn, user, 'workbench.claim')
        return output


@router.post('/workbench/submit-check')
def submit_check(data: SubmitCheck, user=Depends(actor)):
    allow(user, ('operator', 'reviewer'))
    with transaction() as conn:
        output = service.submit_check(conn, user, data)
        record(conn, user, 'workbench.submit_check')
        return output
