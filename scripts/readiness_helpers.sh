# Shared checks for developer-side health and smoke scripts.
# These are automated diagnostics, not hardware or release certification.

# Cargo can exit zero when zero tests execute. Require a nonempty successful
# test result, and preserve the command output for the caller's evidence.
run_nonempty_tests() {
    local output status
    output=$("$@")
    status=$?
    printf '%s\n' "$output"
    [ "$status" -eq 0 ] && printf '%s\n' "$output" |
        grep -E '^test result: ok\. [1-9][0-9]* passed; 0 failed;' >/dev/null
}

# Read the exact CLI help contract from stdout, not build output or stderr.
check_cli_help() {
    local output
    if ! output=$(cargo run --quiet -p libbootforge --bin bootforge-cli -- --help); then
        return 1
    fi
    printf '%s\n' "$output" | grep -Fx 'bootforge-cli - USB device detection tool' >/dev/null &&
        printf '%s\n' "$output" | grep -Fx '    bootforge-cli [OPTIONS]' >/dev/null &&
        printf '%s\n' "$output" | grep -E '^    --json[[:space:]]+Output in JSON format$' >/dev/null
}
