"""Bind a completed Auto Focus session to its direct Globus consumer in Raman's orchestrator."""
from collections import Counter
from uuid import uuid4

from intersect_orchestrator.app.api.v1.endpoints.orchestrator.models.campaign import (
    Input, Output, Value,
)
from intersect_orchestrator.app.core.campaign_orchestrator import CampaignOrchestrator


FOCUS = ("vtech.pcl.raman.station.portable-raman", "Portable_Raman", "auto_focus")
TRANSFER = ("vtech.pcl.raman.station.raman-globus-transfer", "Globus_Transfer", "globus_transfer")


def _endpoint(task):
    return task.hierarchy, task.capability, task.operation_id


def _field(port, key):
    if port is None:
        return None, None
    ids = [v.id for v in port.values if v.var == key]
    prop = port.json_schema.get("properties", {}).get(key, {})
    if len(ids) > 1 or not isinstance(prop, dict):
        raise ValueError(f"Ambiguous {key} on the Raman connection.")
    return (ids[0] if ids else None), prop.get("default")


def _bind(port, kind, key, value_id, default=None):
    """Keep all existing unrelated mappings, including renderer output fields."""
    schema = port.json_schema if port else {"type": "object"}
    prop = {"type": "string"}
    if default is not None:
        prop["default"] = default
    schema.setdefault("properties", {})[key] = prop
    values = [v for v in port.values if v.var != key] if port else []
    values.append(Value(id=value_id, var=key))
    return kind(schema=schema, values=values)


def bind_campaign(campaign):
    # Scope changes to the submitted run. The saved editor document is untouched.
    run = campaign.model_copy(deep=True)
    tasks = [task for group in run.task_groups for task in group.tasks]
    sources = Counter(v.id for port in [*run.inputs, *(t.output for t in tasks)]
                      if port for v in port.values)
    for group in run.task_groups:
        focuses = {t.id: t for t in group.tasks if _endpoint(t) == FOCUS}
        if not focuses:
            continue
        paired = set()
        for target in group.tasks:
            if _endpoint(target) != TRANSFER:
                continue
            parents = [focuses[dep] for dep in target.task_dependencies if dep in focuses]
            incoming, session = _field(target.input, "session_id")
            if not parents:
                # An independent saved-session request remains explicit. An idle picker
                # on the same canvas must not take the instrument's setup window.
                if not session and not sources[incoming]:
                    target.input = _bind(target.input, Input, "focus_id", uuid4(), "unlinked")
                continue
            if len(parents) != 1 or parents[0].id in paired:
                raise ValueError("Connect each Auto Focus to exactly one Globus Transfer.")
            focus = parents[0]
            paired.add(focus.id)
            outgoing, _ = _field(focus.output, "session_id")
            if session or (sources[incoming] and incoming != outgoing) or sources[outgoing] > 1:
                raise ValueError("Clear the saved session ID and competing mappings before linking Auto Focus.")
            for task in (focus, target):
                current, _ = _field(task.input, "focus_id")
                if sources[current]:
                    raise ValueError("Remove the focus_id mapping. The connection supplies it.")

            # Native INTERSECT data flow resolves a downstream input by output UUID.
            # No session default is allowed. Only the actual result can supply it.
            session_value = outgoing or uuid4()
            focus.output = _bind(focus.output, Output, "session_id", session_value)
            target.input = _bind(target.input, Input, "session_id", session_value)
            link = uuid4().hex
            focus.input = _bind(focus.input, Input, "focus_id", uuid4(), link)
            target.input = _bind(target.input, Input, "focus_id", uuid4(), link)
    return run


class RamanOrchestrator(CampaignOrchestrator):
    def submit_campaign(self, campaign):
        return super().submit_campaign(bind_campaign(campaign))


if __name__ == "__main__":
    from intersect_orchestrator.__main__ import main
    from intersect_orchestrator.app.core.environment import settings

    if not settings.PRODUCTION or settings.SERVER_WORKERS != 1:
        raise RuntimeError("Raman requires one production worker for the in-memory campaign state.")
    # In v0.1.4 the ASGI lifespan creates the orchestrator from this module attribute.
    from intersect_orchestrator.app import main as server
    server.CampaignOrchestrator = RamanOrchestrator
    main()
