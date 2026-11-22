"""Shared GUI constants."""

import logging


LOGGER = logging.getLogger("hpcjm")
TERMINAL_STATES = {
    "COMPLETED", "FAILED", "CANCELLED", "TIMEOUT", "OUT_OF_MEMORY",
    "NODE_FAIL", "PREEMPTED", "BOOT_FAIL", "DEADLINE", "UNKNOWN",
}
MONITOR_WATCH_INTERVAL_MS = 5000
