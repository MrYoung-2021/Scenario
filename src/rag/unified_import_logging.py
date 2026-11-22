"""Document progress while native extraction is scheduled one chunk at a time."""
from contextlib import contextmanager
from contextvars import ContextVar
import logging
import re

from lightrag.kg.shared_storage import PipelineStatusLogger
from lightrag.utils import logger


_single_chunk_scope = ContextVar('scenario_native_single_chunk_logging', default=False)
_completion = re.compile(r'^Chunk \d+ of \d+ extracted \d+ Ent \+ \d+ Rel ')


class _NativeCompletionFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not (_single_chunk_scope.get() and _completion.match(record.getMessage()))


_completion_filter = _NativeCompletionFilter()


class _HistoryView:
    """Keep native warnings/errors and its bounded, shared history in place."""
    def __init__(self, history):
        self.history = history

    def extend(self, messages) -> None:
        self.history.extend([message for message in messages if not _completion.match(message)])

    def __len__(self) -> int:
        return len(self.history)

    def __delitem__(self, key) -> None:
        del self.history[key]


class _StatusView:
    """Delegate cancellation reads; replace only singleton completion messages."""
    def __init__(self, status):
        self.status = status

    def get(self, key, default=None):
        value = self.status.get(key, default)
        return _HistoryView(value) if key == 'history_messages' and value is not None else value

    def __getitem__(self, key):
        return self.status[key]

    def __setitem__(self, key, value) -> None:
        if key != 'latest_message' or not _completion.match(value):
            self.status[key] = value


@contextmanager
def native_chunk_log_scope(pipeline_status=None):
    """Suppress native per-call counters only in this task and its children."""
    logger.addFilter(_completion_filter)
    token = _single_chunk_scope.set(True)
    try:
        yield _StatusView(pipeline_status) if pipeline_status is not None else None
    finally:
        _single_chunk_scope.reset(token)


class DocumentExtractionProgress:
    def __init__(self, total: int, completed: int, document_id: str, pipeline_status=None):
        self.total, self.completed, self.document_id = total, completed, document_id
        self.status_logger = PipelineStatusLogger(pipeline_status)
        if completed:
            self.log(f'Chunk {completed} of {total} resumed {completed} completed extractions {document_id}')

    def log(self, message: str) -> None:
        logger.info(message)
        self.status_logger.log(message)

    def extracted(self, chunk_id: str, result: tuple) -> None:
        # No await: concurrent chunk completions cannot reorder this counter.
        self.completed += 1
        nodes, edges = result
        self.log(f'Chunk {self.completed} of {self.total} extracted '
            f'{len(nodes)} Ent + {len(edges)} Rel {chunk_id} document={self.document_id}')
