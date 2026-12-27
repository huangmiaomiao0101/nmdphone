"""Offline Android Wi-Fi evidence and acceptance checks."""

STATUSES = ("PASS", "FAIL", "UNKNOWN", "UNSUPPORTED", "NOT_APPLICABLE")
EXIT_PRIORITY = (4, 3, 1, 2, 0)


def worst_exit(codes):
    codes = set(codes)
    if not codes.issubset(EXIT_PRIORITY):
        raise ValueError("invalid exit code")
    return next((code for code in EXIT_PRIORITY if code in codes), 0)


def aggregate(statuses):
    statuses = set(statuses)
    if not statuses.issubset(STATUSES):
        raise ValueError("invalid status")
    return next((s for s in ("FAIL", "UNKNOWN", "UNSUPPORTED", "PASS")
                 if s in statuses), "NOT_APPLICABLE")


def status_code(status):
    return {"FAIL": 1, "UNKNOWN": 2, "UNSUPPORTED": 2,
            "NOT_APPLICABLE": 0, "PASS": 0}[status]
