#!/usr/bin/env bash
# Shared reporting only: sourcing this file performs no work.

write_run_metadata() {
    local results_dir="$1" gam_network="$2" adcp_pin
    shift 2
    # Query the interpreter that runs the suites. Unknown is recorded honestly.
    adcp_pin="$("$@" -m scripts.audit.run_identity --adcp 2>/dev/null | tail -1)" || adcp_pin=""
    python3 -m scripts.audit.run_identity --write "$results_dir" --adcp-json "$adcp_pin" \
        --commit "${SA_RUN_COMMIT:-}" --branch "${SA_RUN_BRANCH:-}" --tree "${SA_RUN_TREE:-}" \
        --gam-network "$gam_network"
}

report_security_audit() {
    local results_dir="$1" audit_log audit_rc=0
    echo "Running security audit (uv-secure)..."
    if ! audit_log="$(mktemp "$results_dir/.security-audit.XXXXXX")"; then
        echo "Security audit FAILED — could not create audit log in $results_dir"
        return 1
    fi
    ./scripts/security-audit.sh --no-check-uv-tool >"$audit_log" 2>&1 || audit_rc=$?
    # Publish atomically, retaining both streams on success and failure.
    if ! mv "$audit_log" "$results_dir/security_audit.log"; then
        echo "Security audit FAILED — could not retain audit output: $audit_log"
        return 1
    fi
    if [ "$audit_rc" -eq 0 ]; then
        echo "Security audit passed"
    else
        echo "Security audit FAILED (exit $audit_rc) — run: ./scripts/security-audit.sh"
        echo "--- security audit output ---"
        cat "$results_dir/security_audit.log"
        echo "--- end security audit output ---"
    fi
    return "$audit_rc"
}
