import os

DATABASE_URL = os.environ['DATABASE_URL']
REDIS_URL = os.environ['REDIS_URL']
JWT_SECRET = os.environ['JWT_SECRET']
SEED_DEMO = os.getenv('SEED_DEMO', 'false').lower() == 'true'
DEFAULT_CLAIM_TTL_SECONDS = int(os.getenv('CLAIM_TTL_SECONDS', '600'))
WORKBENCH_CAPACITY = int(os.getenv('WORKBENCH_CAPACITY', '4'))


def claim_ttl_seconds():
    """领样有效期（秒）。允许运行时通过环境变量覆盖，默认十分钟。"""
    return int(os.getenv('CLAIM_TTL_SECONDS', str(DEFAULT_CLAIM_TTL_SECONDS)))
