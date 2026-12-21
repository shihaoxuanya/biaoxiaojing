"""Consent only narrows an edit plan that already passed the format checks.

Initial and post-save analyses always see the full set of fields. Apply the
restriction while generating and verifying the permitted edits.
"""
from contextlib import contextmanager
from contextvars import ContextVar


_keep = ContextVar("preserve_optional_device_records", default=False)


def device_kind(kind):
    return kind.startswith(("设备标识字段 · ", "待核实标识 · hdid"))


def device_record(record):
    return any(device_kind(kind) for kind, _, _ in record.hits)


@contextmanager
def edit_scope(include_devices):
    token = _keep.set(include_devices is not True)
    try:
        yield
    finally:
        _keep.reset(token)


def keeping_devices():
    return _keep.get()


def keep_unselected(items):
    """Leave the original, already vetted candidates intact for the preview."""
    return [
        dict(item, action="info", reason="未勾选删除，已保留此属性")
        if item.get("deviceOptional") and item["action"] == "clean" else item
        for item in items
    ]
