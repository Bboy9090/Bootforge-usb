#!/bin/bash
# BootForge Health Check Script
# Checks local build, read-only CLI report, and advisory binary inspection.

set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "BootForge Health Check"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo ""

# Change to project root
cd "$PROJECT_ROOT" || exit 1
# shellcheck source=readiness_helpers.sh
source "$SCRIPT_DIR/readiness_helpers.sh" || exit 1

# Track test results
TESTS_PASSED=0
TESTS_FAILED=0
TESTS_UNVERIFIED=0

# Color codes
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

pass() {
    echo -e "${GREEN}✓${NC} $1"
    ((TESTS_PASSED++))
}

fail() {
    echo -e "${RED}✗${NC} $1"
    ((TESTS_FAILED++))
}

unverified() {
    echo -e "${YELLOW}⚠ UNVERIFIED:${NC} $1"
    ((TESTS_UNVERIFIED++))
}

# Test 1: Rust toolchain
echo "1. Checking Rust toolchain..."
if RUST_VERSION=$(rustc --version) && [[ "$RUST_VERSION" =~ ^rustc[[:space:]][0-9]+\.[0-9]+\.[0-9]+ ]]; then
    pass "Rust compiler responds: $RUST_VERSION"
else
    fail "Rust compiler unavailable or invalid version response"
fi

# Test 2: Cargo available
echo ""
echo "2. Checking Cargo build tool..."
if CARGO_VERSION=$(cargo --version) && [[ "$CARGO_VERSION" =~ ^cargo[[:space:]][0-9]+\.[0-9]+\.[0-9]+ ]]; then
    pass "Cargo responds: $CARGO_VERSION"
else
    fail "Cargo unavailable or invalid version response"
fi

# Test 3: libusb system library
echo ""
echo "3. Checking libusb system library..."
if pkg-config --exists libusb-1.0 2>/dev/null &&
    LIBUSB_VERSION=$(pkg-config --modversion libusb-1.0) && [ -n "$LIBUSB_VERSION" ]; then
    pass "libusb-1.0 found via pkg-config: $LIBUSB_VERSION"
elif [ -f /usr/lib/libusb-1.0.so ] || [ -f /usr/local/lib/libusb-1.0.dylib ] || [ -f /opt/homebrew/lib/libusb-1.0.dylib ]; then
    unverified "libusb library file detected; version not established"
elif [ "$(uname)" = "Darwin" ]; then
    unverified "libusb not found via pkg-config (macOS may use native IOKit)"
elif [[ "$(uname)" == MINGW* || "$(uname)" == MSYS* ]]; then
    unverified "libusb detection skipped on Windows (WinUSB used)"
else
    unverified "libusb-1.0 not detected (install: apt install libusb-1.0-0-dev, yum install libusb1-devel, or brew install libusb) - build may still succeed via bundled libs"
fi

# Test 4: Project builds successfully
echo ""
echo "4. Testing project build..."
if cargo build --quiet; then
    pass "Project builds successfully"
else
    fail "Project build failed"
fi

# Test 5: Core library (libbootforge) builds
echo ""
echo "5. Testing libbootforge library..."
if cargo build -p libbootforge --quiet; then
    pass "libbootforge builds successfully"
else
    fail "libbootforge build failed"
fi

# Test 6: CLI binary builds
echo ""
echo "6. Testing bootforge-cli binary..."
if cargo build --bin bootforge-cli --quiet; then
    pass "bootforge-cli builds successfully"
else
    fail "bootforge-cli build failed"
fi

# Test 7: Unit tests pass
echo ""
echo "7. Running unit tests..."
if run_nonempty_tests cargo test --lib -p libbootforge --quiet; then
    pass "libbootforge unit tests pass"
else
    fail "libbootforge unit tests failed"
fi

# Test 8: USB detection capability
echo ""
echo "8. Testing USB device detection..."
# Capture only stdout. A successful process is not proof that a physical
# device was observed. The scanner may omit unreadable descriptors.
if ! CLI_OUTPUT=$(cargo run --quiet -p libbootforge --bin bootforge-cli); then
    fail "USB scan command failed"
elif [ "$CLI_OUTPUT" = "No USB devices found." ]; then
    unverified "USB scan reports no devices; physical-device detection not established"
elif printf '%s\n' "$CLI_OUTPUT" | grep -Fx 'USB Devices Found:' >/dev/null &&
    printf '%s\n' "$CLI_OUTPUT" | grep -E '^Bus [0-9]{3} Device [0-9]{3} ID [[:xdigit:]]{4}:[[:xdigit:]]{4}$' >/dev/null; then
    pass "CLI returned a device record (independent hardware comparison still required)"
else
    fail "USB scan returned unexpected or incomplete stdout"
fi

# Test 9: Binary strings are advisory, never proof of read-only safety.
echo ""
echo "9. Inspecting binary strings (advisory)..."
CLI_BINARY="${CARGO_TARGET_DIR:-target}/debug/bootforge-cli"
if [ ! -f "$CLI_BINARY" ] && [ -f "${CLI_BINARY}.exe" ]; then
    CLI_BINARY="${CLI_BINARY}.exe"
fi
if [ ! -s "$CLI_BINARY" ]; then
    fail "bootforge-cli binary unavailable for inspection"
else
    # Record extraction status separately; grep must consume the entire stream.
    if ! BINARY_STRINGS=$(strings "$CLI_BINARY") || [ -z "$BINARY_STRINGS" ]; then
        fail "Binary string extraction failed or returned no evidence"
    else
        printf '%s\n' "$BINARY_STRINGS" | grep -iE '(write_bulk|write_control|format|erase|flash)' >/dev/null
        match_status=$?
        if [ "$match_status" -gt 1 ]; then
            fail "Binary string inspection failed"
        elif [ "$match_status" -eq 0 ]; then
            unverified "Potential operation strings found; manual review required (including benign matches)"
        else
            pass "No matching strings observed (heuristic only; safety not established)"
        fi
    fi
fi

# Test 10: Audit logging service
echo ""
echo "10. Testing audit logging service..."
if run_nonempty_tests cargo test -p audit-logging --lib --quiet; then
    pass "Audit logging service tests completed"
else
    fail "Audit logging service tests failed"
fi

# Summary
echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "Health Check Summary"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo ""
echo -e "Tests Passed: ${GREEN}$TESTS_PASSED${NC}"
echo -e "Tests Failed: ${RED}$TESTS_FAILED${NC}"
echo -e "Checks Unverified: ${YELLOW}$TESTS_UNVERIFIED${NC}"
echo ""

echo "Not a safety, native artifact, or release certification."
if [ "$TESTS_FAILED" -gt 0 ]; then
    echo -e "${RED}✗ Health checks failed.${NC}"
    exit 1
elif [ "$TESTS_UNVERIFIED" -gt 0 ]; then
    echo -e "${YELLOW}⚠ Health checks incomplete; resolve unverified checks.${NC}"
    exit 2
else
    echo -e "${GREEN}✓ Automated health checks passed.${NC}"
    echo "Independent hardware and read-only safety verification remain required."
    exit 0
fi
