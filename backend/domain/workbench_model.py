from sqlalchemy import CheckConstraint, Column, Float, ForeignKey, Index, String, Table

from core.db import metadata


workbench_predictions = Table('workbench_predictions', metadata,
    Column('id', String(64), primary_key=True),
    Column('lesson', String(160), nullable=False),
    Column('loom', String(160), ForeignKey('looms.code'), nullable=False),
    Column('segment', String(160), ForeignKey('segments.code'), nullable=False),
    Column('suggestion', String(160), nullable=False),
    Column('confidence', Float, nullable=False),
    Column('model_key', String(64), nullable=False),
    Column('token', String(64), nullable=False),
    Column('created_at', Float, nullable=False),
    CheckConstraint('confidence between 0 and 1'),
    Index('ix_workbench_prediction_scope', 'lesson', 'loom', 'segment'),
    Index('ix_workbench_prediction_lesson_loom', 'lesson', 'loom'),
)


workbench_claims = Table('workbench_claims', metadata,
    Column('id', String(64), primary_key=True),
    Column('lesson', String(160), nullable=False),
    Column('loom', String(160), ForeignKey('looms.code'), nullable=False),
    Column('segment', String(160), ForeignKey('segments.code'), nullable=False),
    Column('technician', String(160), nullable=False),
    Column('status', String(32), nullable=False),
    Column('claimed_at', Float, nullable=False),
    Column('expires_at', Float, nullable=False),
    Column('submitted_at', Float, nullable=True),
    CheckConstraint("status in ('held','submitted','expired')"),
    Index('ix_workbench_claim_scope', 'lesson', 'loom', 'segment', unique=True),
    Index('ix_workbench_claim_lesson_loom', 'lesson', 'loom'),
)
