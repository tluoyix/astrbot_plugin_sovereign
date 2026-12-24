"""Pure local admission rules and late checks for unsolicited replies."""
from dataclasses import dataclass

RHYTHM_ACTIONS = {"goodnight_reply", "wake_reply", "morning_hi", "day_share", "insomnia_line"}


@dataclass(frozen=True)
class Admission:
    arbiter: bool
    cooling: bool
    energy_block: bool
    private: bool
    gate: bool
    idle_only: bool
    proactive: bool
    rhythm: bool

    @classmethod
    def capture(cls, arb, gate):
        act = gate.rhythm
        return cls(bool(arb.should_speak), bool(arb.in_deep_cooling), bool(arb.is_energy_asymmetric),
                   bool(arb.private_topic), bool(gate.should_speak),
                   gate.reason_code in {"no_gap", "newcomer_caution"},
                   bool(getattr(gate.proactive, "proactive", False)),
                   bool(act and act.allow and act.action in RHYTHM_ACTIONS))

    def evaluate(self):
        blocked = self.cooling or self.energy_block or self.private
        if self.arbiter:
            if self.gate:
                return True, "arbiter_pass"
            if self.idle_only and not blocked:
                return True, "idle_exception"
            return False, "gate_veto"
        if blocked:
            return False, "cooling" if self.cooling else "energy" if self.energy_block else "private"
        if self.gate and (self.proactive or self.rhythm):
            return True, "proactive" if self.proactive else "rhythm"
        return False, "arbiter_veto"


def replay(node):
    """Accept exactly the eight booleans captured before the merge veto."""
    data = (getattr(node, "metadata", {}) or {}).get("local_admission")
    if not isinstance(data, dict) or set(data) != set(Admission.__dataclass_fields__):
        return None
    if any(type(value) is not bool for value in data.values()):
        return None
    allowed, reason = Admission(**data).evaluate()
    return {"allowed": allowed, "reason": reason, "scope": "before_merge", "inputs": dict(data)}


def opportunity_current(host, runtime, trigger, gate):
    """Only a pending gap or greeting expires on room activity, never a direct request."""
    if gate is None or trigger is None:
        return True
    stamp = trigger.metadata.get("opportunity_generation")
    if stamp is None:
        return True
    if stamp != runtime.ingress_generation or runtime.dag.get_node(trigger.msg_id) is not trigger:
        return False
    if runtime.is_recalled(trigger.msg_id) or trigger.metadata.get("recalled"):
        return False
    question = trigger.metadata.get("gap_question")
    if question:
        from .session_runtime import source_recalled
        node = runtime.dag.get_node(question)
        if node is None or source_recalled(runtime, node):
            return False
    useful = gate.proactive
    if useful is not None and useful.proactive:
        if not host.decision_gate.useful.still_available(
                runtime.session_key, useful, host._runtime_config, host.time_service.wall_time()):
            return False
    return host.decision_gate.rhythm.still_available(
        runtime.session_key, gate.rhythm, host._runtime_config, host.time_service.wall_time())


def anchor(runtime, trigger, gate, recent):
    act = getattr(gate.rhythm, "action", "")
    gap = getattr(gate.proactive, "proactive", False)
    if gap or act in {"morning_hi", "day_share", "insomnia_line"}:
        trigger.metadata["opportunity_generation"] = trigger.metadata.get(
            "ingress_generation", runtime.ingress_generation)
    if gap and gate.proactive.gap_kind == "hanging_question":
        from .useful_proactive import _is_question
        for node in reversed(recent):
            if node.user_id != runtime.bot_id and _is_question(node.text) and node.timestamp <= trigger.timestamp - 45:
                trigger.metadata["gap_question"] = node.msg_id
                break


def persona_floor(effective, learned):
    """Only the optional Persona questionnaire consumes percentages from a group profile."""
    if type(learned) in (int, float) and 0 <= learned <= 100:
        return learned / 100.0, "learning"
    return float(effective["reply_probability_threshold"]) / 100.0, "profile"
