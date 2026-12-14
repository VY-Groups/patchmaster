"""Serialize synchronous storage mutations with asynchronous execution."""
import functools

from . import _hub


def fenced_storage_mutation(handler):
    @functools.wraps(handler)
    def guarded(*args, **kwargs):
        from flask import jsonify, make_response
        with _hub._JOB_ADMISSION_LOCK:
            if _hub.JOB_STATUS.get("state") == "running":
                return jsonify({"error": "Another operation is active"}), 409
            try:
                fence = _hub._claim_patch_execution(handler.__name__)
            except OSError:
                return jsonify({"error": "Execution reconciliation required"}), 409
        # The persistent fence, not the process-local lock, guards the handler.
        # Unhandled errors and server failures deliberately retain the fence.
        response = make_response(handler(*args, **kwargs))
        if response.status_code < 500:
            with _hub._JOB_ADMISSION_LOCK:
                try:
                    _hub._release_execution_fence(fence)
                except OSError:
                    return jsonify({"error": "Execution fence release failed"}), 503
        return response
    return guarded
