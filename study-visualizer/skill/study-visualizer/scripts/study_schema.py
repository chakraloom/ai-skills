"""Schema, validation and step semantics for `.study.json` (standard library only).

Validation runs in two passes. The first walks the declared types and reports each problem with
its exact JSON path. The second checks meaning (references, graph rules, concurrency) and only
runs when the types are right, so malformed input can never raise an exception.
"""

from __future__ import annotations

import copy
import re
from typing import Any, Callable

SCHEMA_VERSION = "0.3.0"
SUPPORTED_VERSIONS = ("0.2.0", "0.3.0")

# --------------------------------------------------------------------- vocabulary

# name, meaning, closest Mermaid shape
SHAPES: dict[str, tuple[str, str, str, str]] = {
    "principal": ("Principal", "Client, user, browser or initiator", '[/"', '"\\]'),
    "authority": ("Authority", "Source of truth for others: issuer, leader or coordinator", '{{"', '"}}'),
    "service": ("Service", "Application, worker, engine or module (UML component)", '[["', '"]]'),
    "datastore": ("Datastore", "Database, cache, log or key store", '[("', '")]'),
    "gateway": ("Gateway", "Boundary, proxy, verifier or filter", '[/"', '"/]'),
    "decision": ("Decision", "A check with a yes and a no exit", '{"', '"}'),
    "envelope": ("Envelope", "Ticket, token, message or sealed data", '>"', '"]'),
    "terminal": ("Terminal", "Final outcome: granted or stopped", '(["', '"])'),
}
ACTOR_SHAPES = ("principal", "authority", "service", "datastore", "gateway", "envelope")
CONNECTIONS: dict[str, tuple[str, str, str]] = {
    "rpc": ("Synchronous call", "Request on the wire, caller waits", "-->"),
    "async": ("Async or front channel", "Redirect, event or out-of-band delivery", "-.->"),
    "envelope": ("Sealed envelope", "Carrier cannot read what it transports", "==>"),
    "local": ("Local memory or key use", "Never leaves the machine", "--o"),
    "attack": ("Attack or bypass", "Path an adversary takes", "--x"),
}
TRUST_BADGES = {
    "untrusted": ("UNTRUSTED", "Assume hostile: anyone can read or inject"),
    "dmz": ("DMZ", "Exposed edge, partially trusted"),
    "high": ("HIGH", "Internal, authenticated components"),
    "critical": ("CRITICAL ENCLAVE", "Compromise here breaks the whole system"),
}
# Boundaries that are not about trust. value: badge, meaning
BOUNDARIES = {
    "network": ("NETWORK", "Messages crossing it can be lost, late or repeated"),
    "failure": ("FAILURE DOMAIN", "Everything inside fails together"),
    "process": ("PROCESS", "Memory is lost when it stops"),
    "storage": ("DURABLE STORAGE", "Survives a crash once flushed"),
    "transaction": ("TRANSACTION", "Commits or rolls back as one"),
    "runtime": ("RUNTIME", "Separate execution environment or sandbox"),
    "ownership": ("OWNER", "Run by a different team or organization"),
}
PROTECTION_BADGES = {
    "encrypted": ("ENCRYPTED (OPAQUE)", "Only the key holder can read it"),
    "signed": ("SIGNED", "Readable, but tampering is detected"),
    "cleartext": ("CLEARTEXT", "Readable and forgeable in transit"),
}
# Scenario category. It says what the scenario is about, never whether it ends well.
SCENARIO_KINDS = {
    "happy": "Happy path",
    "alternative": "Alternative path",
    "recovery": "Recovery",
    "failover": "Failover",
    "race": "Race",
    "timeout": "Timeout",
    "degradation": "Degradation",
    "failure": "Failure",
    "attack": "Attack",
}
SCENARIO_RESULTS = {"goal-reached": "Goal reached", "stopped-safely": "Stopped safely", "harm-done": "Harm done"}
DELIVERIES = ("delivered", "delayed", "lost", "intercepted", "local")
CHECKS = ("accepted", "rejected", "waiting", "none")
IMPACTS = ("expected", "degraded", "harmful")
# The single `status` word of schema 0.2, translated to the three separate facts.
LEGACY_STATUS = {
    "ok": ("delivered", "accepted", "expected"),
    "warn": ("delivered", "accepted", "degraded"),
    "error": ("delivered", "rejected", "degraded"),
    "intercepted": ("intercepted", "none", "degraded"),
}
PROTECTIONS = ("cleartext", "encrypted", "signed", "internal")
BRANCHES = ("next", "yes", "no", "retry", "bypass")
OUTCOMES = ("grant", "reject", "skip", "retry", "bypass")
BASIS = {
    "required": "Required by the specification",
    "implementation": "Implementation choice",
    "default": "Common default",
    "example": "Example value",
}
CLI_KINDS = {
    "live": "Run against a live system",
    "lab": "Run in a local lab or simulation",
    "study-data": "Inspects the data behind this document, not a real system",
    "pseudocode": "Pseudocode, not a runnable command",
}
FACT_KINDS = {
    "requirement": "Required by the specification",
    "guarantee": "Guaranteed",
    "non-guarantee": "Not guaranteed",
    "assumption": "Assumed",
    "implementation": "Depends on the implementation",
}
# The review an agent performs after writing. The compiler checks that it happened, not that it is right.
REVIEW_QUESTIONS = {
    "intro-still-true": "Is the simple explanation still correct after the advanced sections?",
    "lost-conditions": "Did simplifying drop a condition that matters?",
    "contradictions": "Does any section contradict another?",
    "guarantee-assumptions": "Does every guarantee state what it depends on?",
    "exceptions": "Are exceptions kept apart from normal behaviour?",
    "examples-prove-claims": "Do the commands and examples show exactly what the text claims?",
    "implementation-specific": "Is product behaviour presented as a universal rule?",
    "safe-advice": "Could following the advice cause an outage, data loss or exposure?",
    "specialist-challenge": "What would a specialist challenge?",
}
REVIEW_RESULTS = {"clear": "No problem found", "fixed": "Found and corrected", "open": "Still open"}
ABSOLUTE_WORDS = re.compile(
    r"(?<![\w-])(always|never|only|immediately|instantly|guarantee[sd]?|stateless|impossible|automatically|zero)(?![\w-])", re.I
)
MAX_LABEL = 24
DEPTH_FLOORS = {
    "keyNumbers": (5, "limits, defaults, ports or timeouts an operator must know"),
    "deepDives": (4, "sections that explain internals beyond the walkthrough"),
    "nuances": (4, "non-obvious production behaviours"),
    "failureModes": (4, "failure or attack rows"),
    "readinessChecklist": (6, "production checks"),
    "glossary": (8, "terms"),
    "sources": (3, "primary sources such as an RFC, spec or official manual"),
}
# Asked of schema 0.3 packs only, so older packs keep compiling.
DEPTH_FLOORS_03 = {
    "facts": (6, "facts, guarantees and assumptions the whole document relies on"),
    "lifecycles": (3, "objects with their own lifetime"),
    "troubleshooting": (3, "symptoms with a next diagnostic step"),
    "checkpoints": (3, "reasoning questions with answers"),
}
OTHER_GATES = (*DEPTH_FLOORS_03, "blocks", "connections", "connectorKinds", "subModules", "decisions", "happySteps", "scenarioSteps")

# --------------------------------------------------------------------- report


class Report:
    """Collects every problem so an author can fix the spec in one edit."""

    def __init__(self) -> None:
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.waived: dict[str, str] = {}

    def error(self, path: str, message: str) -> None:
        self.errors.append(f"{path}: {message}")

    def warn(self, path: str, message: str) -> None:
        self.warnings.append(f"{path}: {message}")

    def depth(self, gate: str, path: str, found: int, floor: int, what: str) -> None:
        if found >= floor:
            return
        text = f"Depth gate '{gate}': found {found}, the floor is {floor} {what}"
        if gate in self.waived:
            self.warn(path, f"{text}. Waived: {self.waived[gate]}")
        else:
            self.error(path, f"{text}. If the topic truly needs less, explain it in depthExceptions")


# --------------------------------------------------------------------- pass 1: types

Rule = Callable[[Any, str, Report], None]


def type_name(value: Any) -> str:
    names = {type(None): "null", bool: "true/false", int: "number", float: "number", str: "text", list: "list", dict: "object"}
    return names.get(type(value), type(value).__name__)


def text(value: Any, path: str, r: Report) -> None:
    if not isinstance(value, str):
        r.error(path, f"expected text, found {type_name(value)}")
    elif not value.strip():
        r.error(path, "text cannot be empty")


def label(value: Any, path: str, r: Report) -> None:
    text(value, path, r)
    if isinstance(value, str) and len(value) > MAX_LABEL:
        r.error(path, f"'{value}' is {len(value)} characters, the limit is {MAX_LABEL}")


def identifier(value: Any, path: str, r: Report) -> None:
    text(value, path, r)
    if isinstance(value, str) and value.strip() and not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:-]*", value):
        r.error(path, f"id '{value}' may contain only letters, digits and _ . : -")


def boolean(value: Any, path: str, r: Report) -> None:
    if not isinstance(value, bool):
        r.error(path, f"expected true or false, found {type_name(value)}")


def whole(value: Any, path: str, r: Report) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        r.error(path, f"expected a whole number of 0 or more, found {value if isinstance(value, (int, float)) else type_name(value)}")


def state_value(value: Any, path: str, r: Report) -> None:
    if isinstance(value, (list, dict)):
        r.error(path, f"expected a short value, or null to remove it, found {type_name(value)}")


def one_of(allowed: Any) -> Rule:
    def rule(value: Any, path: str, r: Report) -> None:
        if not isinstance(value, str) or value not in allowed:
            shown = f"'{value}'" if isinstance(value, str) else type_name(value)
            r.error(path, f"{shown} is not valid. Use one of: {', '.join(allowed)}")

    return rule


def many(item: Rule, least: int = 1) -> Rule:
    def rule(value: Any, path: str, r: Report) -> None:
        if not isinstance(value, list):
            r.error(path, f"expected a list, found {type_name(value)}")
            return
        if len(value) < least:
            r.error(path, f"needs at least {least} item(s), found {len(value)}")
        for i, entry in enumerate(value):
            item(entry, f"{path}[{i}]", r)

    return rule


def mapping(item: Rule) -> Rule:
    def rule(value: Any, path: str, r: Report) -> None:
        if not isinstance(value, dict):
            r.error(path, f"expected an object, found {type_name(value)}")
            return
        for key, entry in value.items():
            if not key.strip():
                r.error(path, "has an empty key")
            item(entry, f"{path}.{key}", r)

    return rule


def record(required: dict[str, Rule], optional: dict[str, Rule] | None = None) -> Rule:
    optional = optional or {}

    def rule(value: Any, path: str, r: Report) -> None:
        if not isinstance(value, dict):
            r.error(path, f"expected an object, found {type_name(value)}")
            return
        for key, check in required.items():
            if key not in value:
                r.error(f"{path}.{key}", "is required but missing")
            else:
                check(value[key], f"{path}.{key}", r)
        for key, check in optional.items():
            if key in value:
                check(value[key], f"{path}.{key}", r)
        for key in value:
            if key not in required and key not in optional:
                r.warn(f"{path}.{key}", "unknown key, it is ignored. Check the spelling")

    return rule


def node_state(value: Any, path: str, r: Report) -> None:
    record({}, {"badge": text, "vars": mapping(state_value)})(value, path, r)
    if isinstance(value, dict) and not ("badge" in value or "vars" in value):
        r.error(path, "needs 'badge', 'vars' or both")


def body_item(value: Any, path: str, r: Report) -> None:
    kinds: dict[str, Rule] = {
        "text": record({"type": text, "text": text}),
        "note": record({"type": text, "text": text}),
        "code": record({"type": text, "text": text}, {"lang": text, "caption": text}),
        "list": record({"type": text, "items": many(text)}),
        "steps": record({"type": text, "items": many(text)}),
        "table": record({"type": text, "columns": many(text), "rows": many(many(cell))}),
    }
    if not isinstance(value, dict):
        r.error(path, f"expected an object, found {type_name(value)}")
    elif value.get("type") not in kinds:
        one_of(kinds)(value.get("type"), f"{path}.type", r)
    else:
        kinds[value["type"]](value, path, r)


def cell(value: Any, path: str, r: Report) -> None:
    if not isinstance(value, str):
        r.error(path, f"expected text, found {type_name(value)}")


REFS = many(record({"source": identifier}, {"section": text}))
KIND = one_of(SCENARIO_KINDS)
AREA = {"trustLevel": one_of(TRUST_BADGES), "boundary": one_of(("trust", *BOUNDARIES)), "sublabel": text}

PACK: Rule = record(
    {
        "meta": record(
            {"slug": text, "title": text, "subtitle": text, "archetype": text},
            {"tags": many(text, 0), "estimatedStudyMinutes": whole, "theme": text},
        ),
        "firstPrinciples": record({"fundamentalProblem": text, "mentalModel": text, "invariants": many(text), "nonGoals": many(text)}, {"precise": text, "limits": many(text)}),
        "keyNumbers": many(record({"label": text, "value": text, "note": text}, {"basis": one_of(BASIS), "refs": REFS})),
        "zones": many(record({"id": identifier, "label": text}, {**AREA, "col": whole})),
        "nodes": many(
            record(
                {"id": identifier, "label": text, "role": text, "shape": one_of(ACTOR_SHAPES), "zone": text},
                {"row": whole, "persistent": many(text)},
            )
        ),
        "blockDiagram": record(
            {
                "summary": text,
                "layers": many(record({"id": identifier, "label": text}, AREA)),
                "blocks": many(
                    record(
                        {
                            "id": identifier, "label": text, "shape": one_of((*ACTOR_SHAPES, "decision")), "layer": text,
                            "detail": text, "interfaces": many(text), "blastRadius": text,
                        },
                        {"role": text, "parent": text, "ownedState": many(text, 0), "secrets": many(text, 0), "refs": REFS},
                    )
                ),
                "connections": many(
                    record({"id": identifier, "from": text, "to": text, "kind": one_of(CONNECTIONS), "protection": one_of(PROTECTIONS), "label": label})
                ),
            }
        ),
        "flowDiagram": record(
            {
                "summary": text,
                "nodes": many(
                    record(
                        {"id": identifier, "shape": one_of(SHAPES), "label": text, "detail": text},
                        {"phase": text, "sub": text, "check": text, "stepRefs": many(text, 0), "outcome": one_of(OUTCOMES), "refs": REFS,
                         "reads": record({"node": text, "key": text, "yes": many(state_value)})},
                    )
                ),
                "edges": many(
                    record({"id": identifier, "from": text, "to": text}, {"branch": one_of(BRANCHES), "result": one_of(("pass", "fail")), "label": label})
                ),
                "highlightPaths": many(record({"id": identifier, "label": text, "kind": KIND, "summary": text, "edges": many(text)}, {"atStep": text})),
            },
            {"phases": many(record({"id": identifier, "label": text}), 0)},
        ),
        "scenarios": many(
            record(
                {
                    "id": identifier, "label": text, "kind": KIND, "summary": text,
                    "steps": many(
                        record(
                            {
                                "id": identifier, "title": text, "from": text, "to": text, "protocol": text, "boundaryCrossed": text,
                                "packetLabel": label, "narrative": text, "invariantCheck": text, "whatCouldGoWrong": text, "cliVerify": text,
                                "payload": record(
                                    {
                                        "format": text, "summary": text,
                                        "fields": many(
                                            record(
                                                {"name": text, "value": text, "protection": one_of(PROTECTIONS), "note": text},
                                                {"keyOrAuthority": text, "basis": one_of(BASIS)},
                                            )
                                        ),
                                    }
                                ),
                            },
                            {
                                "status": one_of(LEGACY_STATUS),
                                "outcome": record({}, {"delivery": one_of(DELIVERIES), "check": one_of(CHECKS), "impact": one_of(IMPACTS)}),
                                "outcomeLabel": label, "group": text, "wait": label, "invariantHolds": boolean,
                                "nodeStates": mapping(node_state), "expects": mapping(mapping(state_value)), "cliKind": one_of(CLI_KINDS), "refs": REFS,
                            },
                        )
                    ),
                },
                {
                    "result": one_of(SCENARIO_RESULTS),
                    "startsWith": text,
                    "startStates": mapping(node_state),
                    "groups": many(
                        record(
                            {"id": identifier, "label": text},
                            {"join": record({"node": text, "label": text, "need": whole, "of": whole, "result": one_of(("reached", "missed"))}, {"start": whole})},
                        )
                    ),
                },
            )
        ),
        "deepDives": many(record({"id": identifier, "title": text, "summary": text, "body": many(body_item)}, {"refs": REFS})),
        "nuances": many(record({"title": text, "trap": text, "reality": text, "implication": text}, {"refs": REFS})),
        "failureModes": many(record({"vector": text, "violatedInvariant": text, "detection": text, "mitigation": text}, {"refs": REFS})),
        "tradeoffs": record({"columns": many(text, 2), "rows": many(many(text))}),
        "readinessChecklist": many(record({"category": text, "item": text, "why": text})),
        "glossary": many(record({"term": text, "meaning": text})),
        "sources": many(record({"title": text, "covers": text}, {"id": identifier, "url": text, "checked": boolean})),
    },
    {
        "schemaVersion": text,
        "facts": many(record({"id": identifier, "kind": one_of(FACT_KINDS), "statement": text}, {"holdsWhen": text, "refs": REFS})),
        "lifecycles": many(
            record({"object": text, "createdBy": text, "storedIn": text, "usedBy": text, "validUntil": text, "invalidatedBy": text, "survives": text}, {"refs": REFS})
        ),
        "troubleshooting": many(record({"symptom": text, "proven": text, "uncertain": text, "inspect": text, "evidence": text, "safeAction": text}, {"refs": REFS})),
        "checkpoints": many(record({"question": text, "answer": text})),
        "review": record(
            {"checks": many(record({"question": one_of(REVIEW_QUESTIONS), "result": one_of(REVIEW_RESULTS), "note": text}))},
            {"absolutes": many(record({"path": text, "why": text}), 0), "openPoints": many(text, 0)},
        ),
        "depthExceptions": many(record({"gate": one_of((*DEPTH_FLOORS, *OTHER_GATES)), "reason": text}), 0),
    },
)

# --------------------------------------------------------------------- pass 2: meaning


def norm_id(raw: str) -> str:
    """The form an id takes inside Mermaid. Two ids must not collapse into one."""
    return re.sub(r"[^A-Za-z0-9_]", "_", raw)


def index(items: list[dict[str, Any]], path: str, r: Report) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    seen: dict[str, str] = {}
    for i, item in enumerate(items):
        iid = item["id"]
        if iid in found:
            r.error(f"{path}[{i}].id", f"duplicate id '{iid}'")
            continue
        if norm_id(iid) in seen:
            r.error(f"{path}[{i}].id", f"'{iid}' and '{seen[norm_id(iid)]}' become the same id in the Markdown diagrams. Rename one")
        seen[norm_id(iid)] = iid
        found[iid] = item
    return found


def known(value: str, allowed: Any, path: str, what: str, r: Report) -> bool:
    if value in allowed:
        return True
    r.error(path, f"'{value}' is not a {what}. Known: {', '.join(allowed) or 'none'}")
    return False


def check_area(item: dict[str, Any], path: str, r: Report) -> None:
    kind = item.get("boundary", "trust")
    if kind == "trust" and "trustLevel" not in item:
        r.error(f"{path}.trustLevel", "is required for a trust boundary. For another kind of boundary set 'boundary'")


def outcome_of(step: dict[str, Any]) -> tuple[str, str, str]:
    """Delivery, check and impact of a step. The three are independent facts."""
    local = step["from"] == step["to"]
    if "status" in step:
        delivery, check, impact = LEGACY_STATUS[step["status"]]
        return ("local" if local else delivery), check, impact
    given = step.get("outcome") or {}
    delivery = given.get("delivery", "local" if local else "delivered")
    gone = delivery in ("lost", "intercepted")
    return delivery, given.get("check", "none" if gone else "accepted"), given.get("impact", "degraded" if gone else "expected")


def check_steps(sc: dict[str, Any], path: str, nodes: dict[str, Any], r: Report) -> None:
    steps = sc["steps"]
    index(steps, f"{path}.steps", r)
    groups = index(sc.get("groups", []), f"{path}.groups", r)
    r.depth("happySteps" if sc["kind"] == "happy" else "scenarioSteps", f"{path}.steps", len(steps), 6 if sc["kind"] == "happy" else 3, "steps")
    for ref in sc.get("startStates", {}):
        known(ref, nodes, f"{path}.startStates.{ref}", "node id", r)
    harmful = False
    for i, st in enumerate(steps):
        p = f"{path}.steps[{i}]"
        for end in ("from", "to"):
            known(st[end], nodes, f"{p}.{end}", "node id", r)
        for key in ("nodeStates", "expects"):
            for ref in st.get(key, {}):
                known(ref, nodes, f"{p}.{key}.{ref}", "node id", r)
        if ("status" in st) == ("outcome" in st):
            r.error(f"{p}.outcome", "give either 'outcome' (preferred) or the older 'status', exactly one of them")
            continue
        delivery, check, impact = outcome_of(st)
        harmful |= impact == "harmful"
        if delivery in ("lost", "intercepted") and check != "none":
            r.error(f"{p}.outcome.check", f"a message that was {delivery} never reached a check, so 'check' must be 'none'")
        if "outcome" in st and (delivery == "local") != (st["from"] == st["to"]):
            r.error(f"{p}.outcome.delivery", "'local' is for steps with the same 'from' and 'to', and only for them")
        if impact == "harmful" and st.get("invariantHolds") is None and "outcome" in st:
            r.error(f"{p}.invariantHolds", "a harmful step must say whether its invariant still holds (true or false)")
        if ".study.json" in st["cliVerify"]:
            if st.get("cliKind") in ("live", "lab"):
                r.error(f"{p}.cliKind", "this command reads the study file, so it is not evidence about a real system. Use 'study-data'")
            elif "cliKind" not in st:
                r.warn(f"{p}.cliVerify", "reads the study file. Shown as 'study-data', prefer a command for a real system")
        if "group" in st:
            known(st["group"], groups, f"{p}.group", "group id of this scenario", r)
    if harmful and sc.get("result") in ("goal-reached", "stopped-safely") and sc["kind"] == "attack":
        r.warn(f"{path}.result", f"is '{sc['result']}' although a step is harmful")
    for g, group in enumerate(sc.get("groups", [])):
        p = f"{path}.groups[{g}]"
        where = [i for i, st in enumerate(steps) if st.get("group") == group["id"]]
        if len(where) < 2:
            r.error(p, f"group '{group['id']}' has {len(where)} step(s). Concurrent work needs at least 2")
            continue
        if where[-1] - where[0] + 1 != len(where):
            r.error(p, f"steps of group '{group['id']}' must be next to each other")
        written: dict[tuple[str, str], tuple[str, Any]] = {}
        for i in where:
            for nid, ns in steps[i].get("nodeStates", {}).items():
                for key, value in [*ns.get("vars", {}).items(), *([("badge", ns["badge"])] if "badge" in ns else [])]:
                    before = written.setdefault((nid, key), (steps[i]["id"], value))
                    if before[1] != value:
                        r.error(f"{path}.steps[{i}].nodeStates.{nid}", f"steps {before[0]} and {steps[i]['id']} run at the same time but set '{key}' to different values. Set it in a later step")
        join = group.get("join")
        if join and known(join["node"], nodes, f"{p}.join.node", "node id", r):
            count = join_count(join, [steps[i] for i in where])
            if not 0 < join["need"] <= join["of"]:
                r.error(f"{p}.join.need", f"must be between 1 and 'of' ({join['of']})")
            if join.get("start", 0) + sum(st["to"] == join["node"] for st in (steps[i] for i in where)) > join["of"]:
                r.error(f"{p}.join.of", "is smaller than the number of possible replies plus 'start'")
            actual = "reached" if count >= join["need"] else "missed"
            if actual != join["result"]:
                r.error(f"{p}.join.result", f"says '{join['result']}', but the steps give {count} of {join['need']} needed, so it is '{actual}'")


def check_state(pack: dict[str, Any], r: Report) -> None:
    """Run every scenario on its own tracked state, then run the decision gates on that same state."""
    before: dict[str, dict[str, Any]] = {}
    steps: dict[str, dict[str, Any]] = {}
    for i, raw in enumerate(pack["scenarios"]):
        sc = copy.deepcopy(raw)
        add_state(sc, pack["nodes"])
        state = start_state(sc, pack["nodes"])
        done = 0
        for beat in beats(sc):
            for st in beat:
                ref = f"{sc['id']}/{st['id']}"
                before[ref], steps[ref] = state, st
                for nid, wanted in st.get("expects", {}).items():
                    for key, value in wanted.items():
                        found = state.get(nid, {"vars": {}})["vars"].get(key)
                        if found != value:
                            r.error(f"$.scenarios[{i}].steps[{done}].expects.{nid}.{key}", f"needs {shown(value)}, but the steps before it leave it {shown(found)}")
                done += 1
            state = beat[-1]["_state"]
    fd = pack["flowDiagram"]
    nodes, edges = {n["id"]: n for n in fd["nodes"]}, {e["id"]: e for e in fd["edges"]}
    actors = {n["id"] for n in pack["nodes"]}
    for i, n in enumerate(fd["nodes"]):
        if "reads" in n and (n["shape"] != "decision" or n["reads"]["node"] not in actors):
            r.error(f"$.flowDiagram.nodes[{i}].reads", "belongs on a decision and must name an actor from $.nodes")
    refused = {ref for ref, st in steps.items() if outcome_of(st)[1] == "rejected"}
    for i, hp in enumerate(fd["highlightPaths"]):
        path, ref = f"$.flowDiagram.highlightPaths[{i}]", hp.get("atStep")
        if ref is None:
            continue
        if ref not in steps:
            r.error(f"{path}.atStep", f"'{ref}' does not match any <scenario-id>/<step-id>")
            continue
        for eid in hp["edges"]:
            edge, gate = edges[eid], nodes[edges[eid]["from"]]
            if "reads" not in gate or edge.get("branch") not in ("yes", "no"):
                continue
            read = gate["reads"]
            found = before[ref].get(read["node"], {"vars": {}})["vars"].get(read["key"])
            real = "yes" if found in read["yes"] else "no"
            if real != edge["branch"]:
                r.error(f"{path}.edges", f"takes '{edge['branch']}' at gate '{gate['label']}', but before {ref} {read['node']}.{read['key']} is {shown(found)}, so that gate answers '{real}'")
        end, last = nodes[edges[hp["edges"][-1]]["to"]], nodes[edges[hp["edges"][-1]]["from"]]
        if ref in refused:
            if end.get("outcome") == "grant":
                r.error(f"{path}.atStep", f"{ref} is refused, but this path ends at '{end['label']}', a granted outcome")
            elif last["shape"] == "decision" and ref not in last.get("stepRefs", []):
                r.error(f"{path}.atStep", f"{ref} is refused at gate '{last['label']}' here, but that gate does not list the step in stepRefs. Check which gate really refuses it")
        elif end.get("outcome") == "reject":
            r.error(f"{path}.atStep", f"this path ends in a rejection, but {ref} is not a rejected step. If stopping here is a normal result, give the terminal the outcome 'skip'")
    gated = {ref for n in fd["nodes"] if n["shape"] == "decision" for ref in n.get("stepRefs", [])}
    for ref in sorted(refused - gated):
        r.warn("$.flowDiagram", f"step {ref} is refused, but no decision gate lists it in stepRefs")


def shown(value: Any) -> str:
    return "not set" if value is None else f"'{value}'"


def prose(value: Any, path: str = "$"):
    """Every piece of authored text with its path, except the review itself."""
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, dict):
        for key, entry in value.items():
            if path != "$" or key not in ("review", "sources", "meta"):
                yield from prose(entry, f"{path}.{key}")
    elif isinstance(value, list):
        for i, entry in enumerate(value):
            yield from prose(entry, f"{path}[{i}]")


CLAIM_KEYS = re.compile(r"^\$\.(firstPrinciples|facts|nuances|failureModes|troubleshooting|readinessChecklist|deepDives)\b|\.(narrative|invariantCheck|whatCouldGoWrong|summary|detail|blastRadius)$")
IDENTIFIER = re.compile(r"(?<![\w.])(?=[\w-]*\d)(?=[\w-]*[a-z])[\w-]{4,}(?![\w])")


def lint(pack: dict[str, Any]) -> list[tuple[str, str]]:
    """Things a machine can point at but not judge. The author answers them during the review."""
    out: list[tuple[str, str]] = []
    settled = {x["path"] for x in pack.get("review", {}).get("absolutes", [])}
    names: dict[str, str] = {}
    for path, value in prose(pack):
        if CLAIM_KEYS.search(path) and path not in settled and not re.search(r"\.(id|kind|trap|holdsWhen)$|\.(rows|columns)\[", path) and "\n" not in value:
            for sentence in re.split(r"(?<=[.!?])\s+", value):
                words = sorted({w.lower() for w in ABSOLUTE_WORDS.findall(sentence)})
                if words:
                    out.append((path, f"absolute claim ({', '.join(words)}): {sentence[:160]}"))
        if re.search(r"payload|nodeStates|startStates|cliVerify|deepDives|packetLabel", path):
            for name in IDENTIFIER.findall(value):
                names.setdefault(name, path)
    ordered = sorted(names)
    for a, b in zip(ordered, ordered[1:]):
        # A shortened copy of the same identifier: one is the start of the other, cut mid-word.
        if b.startswith(a) and a.startswith("_") and re.match(r"[0-9a-f]", b[len(a):]):
            out.append((names[a], f"'{a}' looks like a shortened '{b}' ({names[b]}). Use one spelling everywhere"))
    return out


def check_review(pack: dict[str, Any], r: Report, draft: bool = False) -> None:
    for key, (floor, what) in DEPTH_FLOORS_03.items():
        r.depth(key, f"$.{key}", len(pack.get(key, [])), floor, what)
    for key, why in (("precise", "the exact version of the mental model"), ("limits", "where the mental model stops being accurate")):
        if key not in pack["firstPrinciples"]:
            r.error(f"$.firstPrinciples.{key}", f"is required in schema 0.3: {why}")
    for i, sc in enumerate(pack["scenarios"]):
        if "startsWith" not in sc:
            r.error(f"$.scenarios[{i}].startsWith", "is required in schema 0.3: say what is already true when this scenario begins")
    for i, fact in enumerate(pack.get("facts", [])):
        if fact["kind"] == "guarantee" and "holdsWhen" not in fact:
            r.error(f"$.facts[{i}].holdsWhen", "a guarantee must say what it depends on")
    if "review" not in pack and draft:
        r.warn("$.review", "is missing. This is a draft: review it, add 'review' and build without --draft")
        return
    if "review" not in pack:
        r.error("$.review", "is required in schema 0.3. Review the finished text as a sceptical specialist, see references/content-review.md")
        return
    answered = [x["question"] for x in pack["review"]["checks"]]
    for question in REVIEW_QUESTIONS:
        if answered.count(question) != 1:
            r.error("$.review.checks", f"needs exactly one answer to '{question}' ({REVIEW_QUESTIONS[question]})")
    notes = [" ".join(x["note"].lower().split()) for x in pack["review"]["checks"]]
    for i, note in enumerate(notes):
        if len(note) < 20 or notes.count(note) > 1:
            r.error(f"$.review.checks[{i}].note", "say what you found for this question, in its own words. To build before the review, use --draft")
    paths = {path for path, _ in prose(pack)}
    for i, item in enumerate(pack["review"].get("absolutes", [])):
        if item["path"] not in paths:
            r.error(f"$.review.absolutes[{i}].path", f"'{item['path']}' does not point at any text in this file")


def join_count(join: dict[str, Any], steps: list[dict[str, Any]]) -> int:
    """Only messages that arrived at the join node and were accepted count."""
    arrived = [st for st in steps if st["to"] == join["node"] and ("status" in st) != ("outcome" in st)]
    return join.get("start", 0) + sum(outcome_of(st)[0] not in ("lost", "intercepted") and outcome_of(st)[1] == "accepted" for st in arrived)


def check_blocks(bd: dict[str, Any], r: Report) -> None:
    path = "$.blockDiagram"
    layers = index(bd["layers"], f"{path}.layers", r)
    blocks = index(bd["blocks"], f"{path}.blocks", r)
    index(bd["connections"], f"{path}.connections", r)
    for i, layer in enumerate(bd["layers"]):
        check_area(layer, f"{path}.layers[{i}]", r)
        if not any(b["layer"] == layer["id"] for b in bd["blocks"]):
            r.error(f"{path}.layers[{i}]", f"layer '{layer['id']}' has no blocks")
    for i, b in enumerate(bd["blocks"]):
        p = f"{path}.blocks[{i}]"
        known(b["layer"], layers, f"{p}.layer", "layer id", r)
        if not (b.get("ownedState") or b.get("secrets")):
            r.error(f"{p}.ownedState", "give 'ownedState' or 'secrets'. Write \"None: stateless\" if that is the point")
        parent = b.get("parent")
        if parent and known(parent, blocks, f"{p}.parent", "block id", r):
            if blocks[parent].get("parent"):
                r.error(f"{p}.parent", f"only one level of nesting is supported, but '{parent}' has a parent too")
            if blocks[parent]["layer"] != b["layer"]:
                r.error(f"{p}.layer", f"must be the same layer as its parent '{parent}'")
    for i, con in enumerate(bd["connections"]):
        p = f"{path}.connections[{i}]"
        ends = [known(con[end], blocks, f"{p}.{end}", "block id", r) for end in ("from", "to")]
        if con["from"] == con["to"]:
            r.error(p, "connects a block to itself")
        elif all(ends) and (blocks[con["from"]].get("parent") == con["to"] or blocks[con["to"]].get("parent") == con["from"]):
            r.error(p, "connects a block to its own container. Connect two sub-modules instead")
    r.depth("blocks", f"{path}.blocks", len(blocks), 6, "blocks")
    r.depth("connections", f"{path}.connections", len(bd["connections"]), 6, "connections")
    r.depth("connectorKinds", f"{path}.connections", len({x["kind"] for x in bd["connections"]}), 3, "connector kinds")
    r.depth("subModules", f"{path}.blocks", sum(bool(b.get("parent")) for b in bd["blocks"]), 1, "internal sub-modules (use 'parent')")


def check_flow(fd: dict[str, Any], step_refs: set[str], r: Report) -> None:
    path = "$.flowDiagram"
    nodes, edges = index(fd["nodes"], f"{path}.nodes", r), index(fd["edges"], f"{path}.edges", r)
    phases = index(fd.get("phases", []), f"{path}.phases", r)
    index(fd["highlightPaths"], f"{path}.highlightPaths", r)
    if len(phases) > 4:
        r.error(f"{path}.phases", "use at most 4, they become side-by-side columns")
    out: dict[str, list[dict[str, Any]]] = {}
    touched: set[str] = set()
    for i, e in enumerate(fd["edges"]):
        p = f"{path}.edges[{i}]"
        for end in ("from", "to"):
            known(e[end], nodes, f"{p}.{end}", "flow node id", r)
            touched.add(e[end])
        if e.get("branch") in ("yes", "no") and "result" not in e:
            r.error(f"{p}.result", "yes and no edges must say 'pass' or 'fail'")
        out.setdefault(e["from"], []).append(e)
    for i, n in enumerate(fd["nodes"]):
        p, leaving = f"{path}.nodes[{i}]", out.get(n["id"], [])
        if phases:
            known(n.get("phase", ""), phases, f"{p}.phase", "phase id", r)
        elif "phase" in n:
            r.error(f"{p}.phase", "is set, but flowDiagram.phases is missing")
        if n["id"] not in touched:
            r.error(p, f"'{n['id']}' is not connected to anything")
        for j, ref in enumerate(n.get("stepRefs", [])):
            if ref not in step_refs:
                r.error(f"{p}.stepRefs[{j}]", f"'{ref}' does not match any <scenario-id>/<step-id>")
        branches = [e.get("branch", "next") for e in leaving]
        if n["shape"] == "decision":
            if "check" not in n:
                r.error(f"{p}.check", "a decision needs the exact check it makes")
            if branches.count("yes") != 1 or branches.count("no") != 1:
                r.error(p, f"decision '{n['id']}' needs exactly one 'yes' and one 'no' edge, found: {', '.join(branches) or 'none'}")
        elif "yes" in branches or "no" in branches:
            r.error(f"{p}.shape", f"'{n['id']}' has yes/no edges, so its shape must be 'decision'")
        if n["shape"] == "terminal":
            if "outcome" not in n:
                r.error(f"{p}.outcome", f"a terminal needs an outcome: {', '.join(OUTCOMES)}")
            if any(x != "retry" for x in branches):
                r.error(p, f"'{n['id']}' is a terminal, so only 'retry' edges may leave it")
        elif not leaving:
            r.error(p, f"'{n['id']}' is a dead end. Connect it onward or make it a terminal")
    r.depth("decisions", f"{path}.nodes", sum(n["shape"] == "decision" for n in fd["nodes"]), 3, "decision gates")
    for i, hp in enumerate(fd["highlightPaths"]):
        p = f"{path}.highlightPaths[{i}]"
        if not all([known(e, edges, f"{p}.edges[{j}]", "flow edge id", r) for j, e in enumerate(hp["edges"])]):
            continue
        chain = [edges[e] for e in hp["edges"]]
        for left, right in zip(chain, chain[1:]):
            if left["to"] != right["from"]:
                r.error(f"{p}.edges", f"breaks between '{left['id']}' (ends at {left['to']}) and '{right['id']}' (starts at {right['from']})")
        if nodes.get(chain[-1]["to"], {}).get("shape") != "terminal":
            r.error(f"{p}.edges", f"must end at a terminal, but ends at '{chain[-1]['to']}'")
    check_kinds(fd["highlightPaths"], f"{path}.highlightPaths", r)


def check_kinds(items: list[dict[str, Any]], path: str, r: Report) -> None:
    kinds = {x["kind"] for x in items}
    if "happy" not in kinds:
        r.error(path, "needs at least one item with kind 'happy'")
    if not kinds - {"happy"}:
        r.error(path, "needs at least one item that is not 'happy', such as failure, race, timeout or attack")


def each_ref(value: Any, path: str = "$"):
    if isinstance(value, dict):
        for key, entry in value.items():
            if key == "refs" and isinstance(entry, list):
                for i, ref in enumerate(entry):
                    yield f"{path}.refs[{i}].source", ref["source"]
            else:
                yield from each_ref(entry, f"{path}.{key}")
    elif isinstance(value, list):
        for i, entry in enumerate(value):
            yield from each_ref(entry, f"{path}[{i}]")


def version_of(pack: dict[str, Any]) -> str:
    return pack.get("schemaVersion", SCHEMA_VERSION)


def validate(pack: Any, draft: bool = False) -> Report:
    r = Report()
    if isinstance(pack, dict):
        version = pack.get("schemaVersion")
        if version is None:
            r.warn("$.schemaVersion", f"is missing, reading the file as {SCHEMA_VERSION}")
        elif version not in SUPPORTED_VERSIONS:
            r.error("$.schemaVersion", f"'{version}' is not supported. Supported: {', '.join(SUPPORTED_VERSIONS)}. See references/build-guide.md")
            return r
    PACK(pack, "$", r)
    if r.errors:
        return r  # meaning cannot be checked on malformed data

    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", pack["meta"]["slug"]):
        r.error("$.meta.slug", "must be kebab-case, it becomes the file name")
    for i, item in enumerate(pack.get("depthExceptions", [])):
        if len(item["reason"]) < 30:
            r.error(f"$.depthExceptions[{i}].reason", "explain in a sentence why this topic needs less")
        r.waived[item["gate"]] = item["reason"]
    for key, (floor, what) in DEPTH_FLOORS.items():
        r.depth(key, f"$.{key}", len(pack[key]), floor, what)

    zones, nodes = index(pack["zones"], "$.zones", r), index(pack["nodes"], "$.nodes", r)
    if not 1 < len(zones) < 5:
        r.error("$.zones", f"use 2 to 4 zones, found {len(zones)}")
    if not 1 < len(nodes) < 8:
        r.error("$.nodes", f"use 2 to 7 actors, found {len(nodes)}. Finer detail belongs in blockDiagram")
    for i, z in enumerate(pack["zones"]):
        check_area(z, f"$.zones[{i}]", r)
        if not any(n["zone"] == z["id"] for n in pack["nodes"]):
            r.error(f"$.zones[{i}]", f"zone '{z['id']}' has no nodes")
    used: dict[str, set[str]] = {}
    for sc in pack["scenarios"]:
        for st in sc["steps"]:
            for nid, ns in st.get("nodeStates", {}).items():
                used.setdefault(nid, set()).update(ns.get("vars", {}))
        for nid, ns in sc.get("startStates", {}).items():
            used.setdefault(nid, set()).update(ns.get("vars", {}))
    for i, n in enumerate(pack["nodes"]):
        known(n["zone"], zones, f"$.nodes[{i}].zone", "zone id", r)
        for j, var in enumerate(n.get("persistent", [])):
            known(var, sorted(used.get(n["id"], set())), f"$.nodes[{i}].persistent[{j}]", "state variable of this node", r)

    index(pack["scenarios"], "$.scenarios", r)
    check_kinds(pack["scenarios"], "$.scenarios", r)
    for i, sc in enumerate(pack["scenarios"]):
        check_steps(sc, f"$.scenarios[{i}]", nodes, r)
    check_blocks(pack["blockDiagram"], r)
    check_flow(pack["flowDiagram"], {f"{sc['id']}/{st['id']}" for sc in pack["scenarios"] for st in sc["steps"]}, r)

    index(pack["deepDives"], "$.deepDives", r)
    index(pack.get("facts", []), "$.facts", r)
    if not r.errors:
        check_state(pack, r)
    if version_of(pack) != "0.2.0":
        check_review(pack, r, draft)
    tables = [("$.tradeoffs", pack["tradeoffs"])]
    for i, dive in enumerate(pack["deepDives"]):
        tables += [(f"$.deepDives[{i}].body[{j}]", b) for j, b in enumerate(dive["body"]) if b["type"] == "table"]
    for path, table in tables:
        for j, row in enumerate(table["rows"]):
            if len(row) != len(table["columns"]):
                r.error(f"{path}.rows[{j}]", f"has {len(row)} cells for {len(table['columns'])} columns")
    sources = index([{"id": s["id"]} for s in pack["sources"] if "id" in s], "$.sources", r)
    refs = list(each_ref(pack))
    for path, source in refs:
        known(source, sources, path, "source id", r)
    if not refs:
        r.warn("$", "no 'refs' anywhere, so readers cannot trace a claim to a source section")
    missing = sum("cliKind" not in st for sc in pack["scenarios"] for st in sc["steps"])
    if missing:
        r.warn("$.scenarios", f"{missing} step(s) have no 'cliKind', so readers cannot tell live commands from examples")
    return r


# --------------------------------------------------------------------- derived view

DELIVERY_TEXT = {"delivered": "Delivered", "delayed": "Arrives late", "lost": "Lost on the way", "intercepted": "Intercepted", "local": "Local work"}
CHECK_TEXT = {"accepted": "check passed", "rejected": "check refused it", "waiting": "waiting for another party to finish", "none": "not checked"}
IMPACT_TEXT = {"expected": "as intended", "degraded": "degraded", "harmful": "harmful"}


def view_of(step: dict[str, Any]) -> dict[str, Any]:
    """Everything the page and the manual show about an outcome. Computed once, used by both."""
    delivery, check, impact = outcome_of(step)
    gone = delivery in ("lost", "intercepted")
    if gone or check == "rejected" or impact == "harmful":
        tone = "error"
    elif delivery == "delayed" or check == "waiting" or impact == "degraded":
        tone = "warn"
    else:
        tone = "ok"
    tag = step.get("outcomeLabel") or (
        delivery.upper() if gone or delivery == "delayed" else "REJECTED" if check == "rejected" else "WAITING" if check == "waiting" else "HARMFUL" if impact == "harmful" else ""
    )
    facts = [DELIVERY_TEXT[delivery], *([] if delivery == "local" and check == "none" else [CHECK_TEXT[check]]), f"result {IMPACT_TEXT[impact]}"]
    holds = step.get("invariantHolds", impact != "harmful")
    return {"delivery": delivery, "check": check, "impact": impact, "tone": tone, "halt": gone, "tag": tag, "facts": ", ".join(facts), "holds": holds}


def area_view(item: dict[str, Any]) -> dict[str, str]:
    kind = item.get("boundary", "trust")
    if kind == "trust":
        return {"key": item["trustLevel"], "badge": TRUST_BADGES[item["trustLevel"]][0]}
    return {"key": kind, "badge": BOUNDARIES[kind][0]}


def beats(sc: dict[str, Any]) -> list[list[dict[str, Any]]]:
    """Steps grouped by moment: a concurrent group is one beat, any other step is its own."""
    out: list[list[dict[str, Any]]] = []
    for st in sc["steps"]:
        if out and st.get("group") and out[-1][0].get("group") == st["group"]:
            out[-1].append(st)
        else:
            out.append([st])
    return out


def start_state(sc: dict[str, Any], nodes: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    given = sc.get("startStates", {})
    return {n["id"]: {"badge": given.get(n["id"], {}).get("badge", ""), "vars": dict(given.get(n["id"], {}).get("vars", {}))} for n in nodes}


def add_state(sc: dict[str, Any], nodes: list[dict[str, Any]]) -> None:
    """Give every step the full state after its beat and the exact changes it made."""
    now = start_state(sc, nodes)
    for number, beat in enumerate(beats(sc)):
        before = copy.deepcopy(now)
        for st in beat:
            for nid, ns in st.get("nodeStates", {}).items():
                now[nid]["badge"] = ns.get("badge", now[nid]["badge"])
                for key, value in ns.get("vars", {}).items():
                    if value is None:
                        now[nid]["vars"].pop(key, None)
                    else:
                        now[nid]["vars"][key] = value
        changes = []
        for n in nodes:
            old, new = before[n["id"]]["vars"], now[n["id"]]["vars"]
            for key in dict.fromkeys([*old, *new]):
                if old.get(key) != new.get(key):
                    changes.append({"node": n["id"], "key": key, "before": old.get(key), "after": new.get(key), "kept": key in n.get("persistent", [])})
        for st in beat:
            st.update({"_beat": number, "_state": copy.deepcopy(now), "_changes": changes})


def normalize(pack: dict[str, Any]) -> dict[str, Any]:
    """A copy with derived `_v` values. The input must have passed validate()."""
    out = copy.deepcopy(pack)
    for area in (*out["zones"], *out["blockDiagram"]["layers"]):
        area["_v"] = area_view(area)
    for sc in out["scenarios"]:
        add_state(sc, out["nodes"])
        for st in sc["steps"]:
            st["_v"] = view_of(st)
            if ".study.json" in st["cliVerify"]:
                st["cliKind"] = "study-data"
        for group in sc.get("groups", []):
            join = group.get("join")
            if join:
                join["_count"] = join_count(join, [st for st in sc["steps"] if st.get("group") == group["id"]])
    return out
