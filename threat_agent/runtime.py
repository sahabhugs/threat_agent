"""Runtime assembly shared by the HTTP and Kafka entry points."""
import logging
import os
from pathlib import Path

from .core import AssessmentService
from .evidence import evidence_policy_from_env
from .explanation_review import create_explanation_reviewer_from_env
from .local_paths import local_path
from .model import create_model_from_env
from .scoring_standard_loader import scoring_standard_from_env
from .pipeline import DurablePipeline
from .routing import KafkaRouting
from .sandbox import ERROR_TOPIC, INPUT_TOPICS, RESULT_TOPIC
from .storage import SQLiteStore


def configure_runtime_logging():
    logging.basicConfig()
    logger = logging.getLogger('threat_agent')
    if logger.level == logging.NOTSET:
        logger.setLevel(logging.INFO)


class Runtime:
    def __init__(self, store, model, service, pipeline, *, role='shadow'):
        self.store = store
        self.model = model
        self.service = service
        self.pipeline = pipeline
        self.role = role

    def close(self):
        self.store.close()


def _store_path(role):
    env_name = 'AGENT_DEBUG_DB_PATH' if role == 'debug' else 'AGENT_DB_PATH'
    value = os.environ.get(env_name)
    if value:
        path = local_path(value)
    else:
        local_app_data = os.environ.get('LOCALAPPDATA') if os.name == 'nt' else None
        root = Path(local_app_data) if local_app_data else Path.home()
        path = local_path(root / '.counteruav-agent-sandbox' / f'{role}.db')
    if any(os.path.lexists(parent / '.git') for parent in path.parents):
        raise ValueError(f'{env_name} must be outside a Git working tree')
    for suffix in ('-wal', '-shm', '-journal'):
        side_file = path.with_name(path.name + suffix)
        if os.name == 'nt':
            local_path(side_file)
        elif side_file.is_symlink():
            raise ValueError('SQLite side files may not be symbolic links')
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name != 'nt':
        directory = path.parent.stat()
        if directory.st_uid != os.getuid() or directory.st_mode & 0o077:
            raise ValueError(f'{env_name} requires a private directory owned by the runtime user')
    return path


def _fixtures_only_from_env():
    value = os.environ.get('AGENT_FIXTURES_ONLY', 'true').strip().lower()
    if value in ('1', 'true', 'yes'):
        return True
    if value in ('0', 'false', 'no'):
        return False
    raise ValueError('AGENT_FIXTURES_ONLY must be true or false')


def build_runtime(*, role='shadow', model=None, routing=None):
    fixtures_only = _fixtures_only_from_env()
    if routing is not None and not isinstance(routing, KafkaRouting):
        raise TypeError('routing must be a KafkaRouting instance')
    if role != 'shadow' and routing is not None:
        raise ValueError('explicit Kafka routing is only valid for the shadow runtime role')
    scoring_standard = scoring_standard_from_env()
    store = SQLiteStore(_store_path(role), role=role)
    try:
        if model is None:
            model = create_model_from_env()
        service = AssessmentService(store, model,
                                    explanation_reviewer=create_explanation_reviewer_from_env(),
                                    evidence_policy=evidence_policy_from_env(),
                                    scoring_standard=scoring_standard)
        result_topic = routing.result_topic if routing else RESULT_TOPIC
        error_topic = routing.error_topic if routing else ERROR_TOPIC
        input_topics = routing.input_topics if routing else INPUT_TOPICS
        publish_mode = routing.publish_mode if routing else 'shadow'
        pipeline = DurablePipeline(
            store, service,
            result_topic='agent.debug.threat-results.v1' if role == 'debug' else result_topic,
            error_topic='agent.debug.errors.v1' if role == 'debug' else error_topic,
            input_topics=input_topics if role == 'shadow' else None,
            fixtures_only=fixtures_only,
            publish_mode=publish_mode,
        )
        return Runtime(store, model, service, pipeline, role=role)
    except Exception:
        store.close()
        raise
