"""Inspect the selected adapter without bypassing inference wrappers."""

from __future__ import annotations

from typing import Any


def selected_engine_capabilities(engine: Any, model: str) -> Any:
    """Resolve only known routing/telemetry/security wrappers for metadata.

    Callers must still generate or stream through the original outer engine.
    The returned object is for capability/readiness inspection only; otherwise
    unwrapping would bypass security scanning and telemetry.
    """
    from openjarvis.engine.multi import MultiEngine
    from openjarvis.security.guardrails import GuardrailsEngine
    from openjarvis.telemetry.instrumented_engine import InstrumentedEngine

    if not isinstance(model, str) or not model.strip():
        raise ValueError("Configured model is required for capability inspection")
    current, seen = engine, set()
    for _ in range(16):
        if id(current) in seen:
            raise ValueError("Engine wrapper cycle prevents capability inspection")
        seen.add(id(current))
        if isinstance(current, InstrumentedEngine):
            current = current._inner
        elif isinstance(current, GuardrailsEngine):
            current = current._engine
        elif isinstance(current, MultiEngine):
            current = current._engine_for(model)
        else:
            return current
    raise ValueError("Engine wrapper depth prevents capability inspection")
