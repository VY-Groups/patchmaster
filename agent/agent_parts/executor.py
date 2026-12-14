"""Patch execution route and worker (split out of agent.py, plan.md S0-5)."""
import re
import threading
import time
import uuid

try:
    from flask import jsonify, request
except ImportError:
    jsonify = request = None

from . import _hub


# === PATCH EXECUTION with snapshot + rollback ===


def _run_patch_task(
    packages,
    hold,
    dry_run,
    auto_snapshot,
    auto_rollback,
    security_only=False,
    exclude_kernel=False,
    auto_reboot=False,
    pre_patch_script=None,
    post_patch_script=None,
    extra_flags=None,
):
    _hub.patch_gauge.set(1)
    result = {
        "success": False,
        "snapshot": None,
        "patch_output": "",
        "rollback": None,
        "dry_run": dry_run,
        "reboot_required": False,
        "pre_script_output": "",
        "post_script_output": "",
        "verification": {},
        "execution_performed": False,
    }
    try:
        if dry_run:
            # No refresh, hold, snapshot, scripts, installation or reboot.
            result.update(success=True, plan_only=True,
                          planned_packages=list(packages), planned_holds=list(hold))
            _hub.patch_gauge.set(2)
            return result
        if auto_rollback and not auto_snapshot:
            result["error"] = "Automatic rollback requires a pre-patch snapshot"
            _hub.patch_gauge.set(3)
            return result
        if hold:
            # Existing managers do not provide a verified hold/unhold contract.
            # Never silently ignore requested package exclusions.
            result["error"] = "Verified package hold enforcement unavailable"
            _hub.patch_gauge.set(3)
            return result
        if auto_snapshot:
            snap_result = _hub._create_snapshot(
                f"pre-patch-{int(time.time())}-{uuid.uuid4().hex[:8]}"
            )
            result["snapshot"] = snap_result
            if (not isinstance(snap_result, dict) or snap_result.get("success") is not True
                    or not snap_result.get("name")
                    or not isinstance(snap_result.get("details"), dict)
                    or type(snap_result["details"].get("packages_count")) is not int
                    or snap_result["details"]["packages_count"] <= 0):
                result["error"] = "Required pre-patch package snapshot could not be verified"
                _hub.patch_gauge.set(3)
                return result
        # From here onwards commands may change the endpoint.
        result["execution_performed"] = True
        # Pre-patch script
        if pre_patch_script and not dry_run:
            rc_pre, out_pre = _hub.run_cmd(["bash", "-c", pre_patch_script], timeout=120)
            result["pre_script_output"] = out_pre
            if rc_pre != 0:
                result["error"] = (
                    f"Pre-patch script failed (rc={rc_pre}): {out_pre[:500]}"
                )
                _hub.patch_gauge.set(3)
                return result

        # Capture versions before patch for verification
        before_versions = {}
        if packages and not dry_run:
            for pkg in packages:
                installed = _hub.pkg_mgr.list_installed()
                match = next((p for p in installed if p["name"] == pkg), None)
                if match:
                    before_versions[pkg] = match.get("version", "")

        _hub.pkg_mgr.refresh()
        rc, out = _hub.pkg_mgr.install(
            packages,
            security_only=security_only,
            exclude_kernel=exclude_kernel,
            extra_flags=extra_flags or [],
        )
        result["patch_output"] += out
        patch_success = rc == 0

        # Post-patch verification: check versions changed
        if patch_success and packages and not dry_run:
            after_installed = _hub.pkg_mgr.list_installed()
            after_map = {p["name"]: p.get("version", "") for p in after_installed}
            verification = {}
            for pkg in packages:
                before = before_versions.get(pkg, "")
                after = after_map.get(pkg, "")
                verification[pkg] = {
                    "before": before,
                    "after": after,
                    "updated": bool(after and after != before),
                }
            result["verification"] = verification
            if any(not item["after"] for item in verification.values()):
                patch_success = False
                result["error"] = "Requested package inventory verification failed"

        # Post-patch script failure is a failed patch, not success.
        if post_patch_script and patch_success:
            rc_post, out_post = _hub.run_cmd(["bash", "-c", post_patch_script], timeout=120)
            result["post_script_output"] = out_post
            if rc_post != 0:
                patch_success = False
                result["error"] = "Post-patch validation script failed"

        if not patch_success and auto_rollback and not dry_run:
            if (result.get("snapshot") or {}).get("success") is True:
                rb = _hub._rollback_snapshot(result["snapshot"]["name"])
                result["rollback"] = rb
                _hub.record_job(
                    {
                        "type": "patch_rollback",
                        "patch_snapshot": result["snapshot"]["name"],
                        **rb,
                    }
                )

        result["success"] = patch_success
        _hub.patch_gauge.set(2 if patch_success else 3)
        if patch_success:
            _hub.last_patch_ts.set(time.time())

        # Reboot check
        checker = getattr(_hub.pkg_mgr, "check_reboot", None)
        if callable(checker):
            result["reboot_required"] = bool(checker())
        if result["reboot_required"] and auto_reboot and patch_success and not dry_run:
            result["reboot_scheduled"] = True
            threading.Timer(
                10.0,
                lambda: _hub.run_cmd(
                    ["shutdown", "/r", "/t", "30"]
                    if _hub.IS_WINDOWS
                    else ["shutdown", "-r", "+1"]
                ),
            ).start()

    except Exception:
        result["success"] = False
        result["error"] = "Patch execution interrupted; reconciliation required"
        _hub.patch_gauge.set(3)
    return result


@_hub.app.route("/patch/execute", methods=["POST"])
@_hub._require_auth
def execute_patch():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Patch request must be a JSON object"}), 400
    # Invalid entries must never be discarded into an empty list (upgrade all).
    valid_pkg = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9.+_-]{0,199}$")
    packages = data.get("packages", [])
    hold = data.get("hold", [])
    for values in (packages, hold):
        if (not isinstance(values, list) or len(values) > 10000
                or any(not isinstance(value, str) or not valid_pkg.fullmatch(value) for value in values)
                or len(set(values)) != len(values)):
            return jsonify({"error": "Invalid or duplicate package selection"}), 400
    defaults = {"dry_run": False, "auto_snapshot": True, "auto_rollback": True,
                "security_only": False, "exclude_kernel": False, "auto_reboot": False}
    options = {key: data.get(key, default) for key, default in defaults.items()}
    if any(type(value) is not bool for value in options.values()):
        return jsonify({"error": "Patch options must be JSON booleans"}), 400
    dry_run = options["dry_run"]
    auto_snapshot = options["auto_snapshot"]
    auto_rollback = options["auto_rollback"]
    security_only = options["security_only"]
    exclude_kernel = options["exclude_kernel"]
    auto_reboot = options["auto_reboot"]
    # Arbitrary scripts and package-manager flags bypass a package approval.
    # Require a separate, reviewed execution mechanism rather than silently
    # accepting them in the patch endpoint.
    if data.get("pre_patch_script") or data.get("post_patch_script") or data.get("extra_flags"):
        return jsonify({"error": "Arbitrary patch scripts and flags are not authorized"}), 400
    pre_patch_script = post_patch_script = None
    extra_flags = []
    if not dry_run and auto_rollback and not auto_snapshot:
        return jsonify({"error": "Automatic rollback requires snapshot"}), 400
    if not dry_run and hold:
        return jsonify({"error": "Verified package hold enforcement unavailable"}), 409

    admission_kwargs = {}
    execution_id = None
    if not dry_run:
        from .execution_authorization import verified_grant, consume_grant
        payload = {key: value for key, value in data.items() if key != "authorization"}
        grant = data.get("authorization")
        body = verified_grant(payload, grant)
        if body is None:
            return jsonify({"error": "Signed host-bound patch authorization required"}), 403
        execution_id = body["execution_id"]
        admission_kwargs["execution_admission"] = lambda: consume_grant(payload, grant)

    ok, msg = _hub.run_async_job(
        "patch",
        _run_patch_task,
        packages,
        hold,
        dry_run,
        auto_snapshot,
        auto_rollback,
        security_only,
        exclude_kernel,
        auto_reboot,
        pre_patch_script,
        post_patch_script,
        extra_flags,
        **admission_kwargs,
    )
    if not ok:
        return jsonify({"error": msg}), 409
    response = {"status": "started", "job": "patch"}
    if execution_id is not None:
        response["execution_id"] = execution_id
    return jsonify(response)
