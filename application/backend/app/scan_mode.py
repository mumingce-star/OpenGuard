"""Durable Web scan scope using the saved P0 provenance fields."""

from app.domain.models import ProducerRef

SINGLE_ROOT_PRODUCER = ProducerRef(type="parser", name="openguard.scan-mode.single-root", version="1")


def is_single_root(run) -> bool:
    return SINGLE_ROOT_PRODUCER in run.provenance.tool_versions


def scan_mode(run):
    return "single-root" if is_single_root(run) else "monorepo"
