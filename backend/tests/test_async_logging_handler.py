"""Regression coverage for logging.Handler's lock and batched delivery."""
import io
import logging

from logging_config import AsyncLogHandler


def test_batched_handler_does_not_deadlock_or_lose_records():
    stream = io.StringIO()
    target = logging.StreamHandler(stream)
    handler = AsyncLogHandler(batch_size=1, batch_interval=0.01, handlers=[target])
    try:
        record = logging.LogRecord("test", logging.INFO, __file__, 1, "one record", (), None)
        assert handler.handle(record)
        assert stream.getvalue() == "one record\n"
    finally:
        handler.shutdown()
        handler.close()
