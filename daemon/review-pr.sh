#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=daemon/lib.sh disable=SC1091
source "$SCRIPT_DIR/lib.sh"

# shellcheck source=daemon/review-stage-init.sh
source "$SCRIPT_DIR/review-stage-init.sh"
# shellcheck source=daemon/review-stage-checkout.sh
source "$SCRIPT_DIR/review-stage-checkout.sh"
# shellcheck source=daemon/review-stage-find.sh
source "$SCRIPT_DIR/review-stage-find.sh"
# shellcheck source=daemon/review-stage-verify.sh
source "$SCRIPT_DIR/review-stage-verify.sh"
# shellcheck source=daemon/review-stage-publish.sh
source "$SCRIPT_DIR/review-stage-publish.sh"
