"""Versioned Group Learning boundary. No disk/network/model work on the reply path."""
from __future__ import annotations

import hashlib
import json
import math
import time
import weakref
from copy import deepcopy

from ..sovereign import internal

HOST_VERSION = "v1.18.3-reply-context.1"


def provider(host):
    if getattr(host, "_shutting_down", False):
        return None
    return internal.learning(getattr(host, "sovereign", None))


def scope_for(host, turn, persona):
    # Stable across conversations but invalidated by any persona text change.
    fingerprint = hashlib.sha256((str(getattr(persona, "persona_id", "")) + "\0" +
                                  str(getattr(persona, "prompt", ""))).encode()).hexdigest()
    return dict(scope=turn.session_key, persona=fingerprint, member=turn.author,
                baseline=host._turn_config_identity(), host_version=HOST_VERSION)


def _expression_engine(host, runtime, event, uid, mid, targets):
    """Check the actual group (never a shadow-only session) before retaining text."""
    sovereign = getattr(host, "sovereign", None)
    learner = provider(host)
    engine = getattr(learner, "engine", None)
    if not engine:
        return None
    scope = runtime.umo
    if (runtime.scope_kind != "group" or scope != runtime.session_key
            or scope != event.unified_msg_origin or not scope.endswith(":GroupMessage:" + runtime.group_id)
            or not host.is_runtime_scope_enabled(runtime) or not sovereign._permitted(scope)
            or sovereign.cfg.get("mode") != "takeover" or sovereign.cfg.get("dry_run")
            or host.shadow_mode or host.is_session_shadow_mode(scope, group_id=runtime.group_id)
            or scope in getattr(host._runtime_config, "peer_shadow_sessions", ())
            or not uid or uid == "unknown" or not runtime.bot_id or uid == str(runtime.bot_id).strip()
            or mid in getattr(runtime, "sent_id_set", ())
            or uid in host._runtime_config.peer_bot_ids or not mid or runtime.is_recalled(mid)
            or getattr(event, "_sovereign_boundary_silence", False)
            or not engine.expressions.enabled(scope) or engine.is_privacy_muted(scope, uid)):
        return None
    from .. import member_boundary
    snapshot = getattr(event, "_sovereign_boundary_policy_snapshot", None)
    if not member_boundary.dispatch_targets_current(host, event, [uid, *targets], snapshot):
        return None
    if any(engine.is_privacy_muted(scope, target) for target in targets):
        return None
    return engine


def observe_expression_source(host, runtime, event, parsed):
    """Keep a verified native source only. Never emit another turn or social event."""
    try:
        if (parsed.has_media or parsed.has_poke or parsed.is_command or not parsed.text.strip()
                or parsed.group_id != runtime.group_id
                or (parsed.reply_to_id and runtime.is_recalled(parsed.reply_to_id))):
            return
        from ..sovereign.learning_derive.core.profiles import account_id, native_message
        raw = native_message(event)
        if (not raw or not raw["eligible"] or raw["scope"] != runtime.umo
                or raw["self_id"] != account_id(runtime.bot_id)
                or raw["self_id"] != account_id(getattr(parsed, "self_id", None) or runtime.bot_id)
                or raw["member"] != parsed.sender_id or raw["source_id"] != parsed.message_id):
            return
        # Keep both adapter and native identities through delayed persona binding.
        quoted = account_id(getattr(parsed, "reply_sender_id", ""))
        parent = str(parsed.reply_to_id or "")
        if ((raw["reply_to"] and parent and raw["reply_to"] != parent)
                or (quoted and raw["reply_sender_id"] and raw["reply_sender_id"] != quoted)):
            return
        raw["reply_to"] = raw["reply_to"] or parent
        raw["reply_sender_id"] = raw["reply_sender_id"] or quoted
        if raw["reply_to"] and runtime.is_recalled(raw["reply_to"]):
            return
        mentions = getattr(parsed, "platform_mentions", ()) or ()
        if not isinstance(mentions, (list, tuple, set, frozenset)):
            return
        targets = {account_id(v) for v in mentions}
        if "" in targets:
            return
        targets.update(raw["mentions"])
        targets.add(raw["reply_sender_id"])
        targets.difference_update(("", "all", raw["self_id"], raw["member"]))
        if len(targets) > 17:
            return
        raw["mentions"] = sorted(targets)
        engine = _expression_engine(host, runtime, event, parsed.sender_id, parsed.message_id, targets)
        if engine is None:
            return
        from ..session_runtime import uses_persona
        if uses_persona(host, runtime):
            # Only the persona snapshot in begin() knows this turn's actual
            # character. Do not guess from the last turn or the merge config.
            event._sovereign_expression_source = (
                id(engine), engine.scope_token(runtime.umo), runtime.epoch, raw, targets
            )
            return
        persona = host.sovereign.learning_persona()
        if not persona.persona_id and not persona.prompt:
            return
        from types import SimpleNamespace
        turn = SimpleNamespace(session_key=runtime.umo, author=parsed.sender_id)
        engine.capture_expression(raw, scope_for(host, turn, persona), persona.persona_id)
    except Exception:
        # A malformed platform event or unavailable learner must not block chat.
        return


def _bind_expression_sources(host, runtime, item, capture):
    for event in item.events:
        pending = getattr(event, "_sovereign_expression_source", None)
        if not pending:
            continue
        try:
            del event._sovereign_expression_source
            owner, token, epoch, raw, targets = pending
            mid = raw["source_id"]
            if (epoch != runtime.epoch or raw["self_id"] != str(runtime.bot_id).strip()
                    or raw["member"] != capture.scope["member"]
                    or raw["scope"] != capture.scope["scope"] or mid not in capture.base["context"]["message_ids"]):
                continue
            if raw["reply_to"] and runtime.is_recalled(raw["reply_to"]):
                continue
            engine = _expression_engine(host, runtime, event, raw["member"], mid, targets)
            if engine and id(engine) == owner and token == engine.scope_token(runtime.umo):
                engine.capture_expression(raw, capture.scope, capture.persona_id)
        except Exception:
            continue


def validate_selection(result,scope):
    """Shared production/preview wire validation; reject malformed or oversized material."""
    if not isinstance(result, dict) or result.get("schema_version") != 1:
        raise ValueError("invalid contract")
    context = result.get("context", "")
    threshold = result.get("threshold")
    if not isinstance(context, str) or len(context) > 5000:
        raise ValueError("invalid context")
    if threshold is not None and (type(threshold) not in (int, float) or not math.isfinite(threshold) or not 0 <= threshold <= 100):
        raise ValueError("invalid threshold")
    versions = result.get("versions", [])
    if not isinstance(versions, list) or len(versions) > 100 or any(not isinstance(v, str) or len(v) > 128 for v in versions):
        raise ValueError("invalid versions")
    clean=dict(context=context, threshold=threshold, versions=list(versions))
    projection=result.get('reply_projection')
    if projection is not None:
        if (not isinstance(projection,dict) or type(projection.get('schema_version')) is not int or projection.get('schema_version')!=1 or
            any(projection.get(k)!=scope.get(k) for k in ('scope','persona','member')) or
            not isinstance(projection.get('items'),list) or len(projection['items'])>30 or
            len(json.dumps(projection,ensure_ascii=False,allow_nan=False))>8500):
            raise ValueError('invalid reply projection')
        clean['reply_projection']=deepcopy(projection)
    return clean


def read(current, scope, query='', character_scope=None):
    if current is None:
        return {"context": "", "threshold": None, "versions": []}
    try:
        capabilities=getattr(current,'learning_capabilities',lambda:{})().get('capabilities',[])
        extra={'character_scope':character_scope} if 'reply_projection_v1' in capabilities else {}
        result = current.get_learning_context(**scope, query=query, **extra)
        return validate_selection(result,scope)
    except Exception:
        return {"context": "", "threshold": None, "versions": []}


def selection(host, turn, persona):
    current = provider(host)
    return read(current, scope_for(host, turn, persona)) if current else read(None, {})


class TurnCapture:
    contract_version = 1

    def __init__(self, host, runtime, item, persona, current):
        self.host, self.runtime, self.source = weakref.ref(host), weakref.ref(runtime), weakref.ref(current)
        turn = item.context
        self.epoch = runtime.epoch
        self.account = str(getattr(runtime, "bot_id", ""))
        self.owner_generation = getattr(getattr(host, "sovereign", None), "_persona_generation", 0)
        self.seen_deliveries = set()
        self.bound = getattr(host, "_sessions", {}).get(turn.session_key) is runtime
        self.scope = scope_for(host, turn, persona)
        self.query = turn.text
        bundle=getattr(item,'narrative_bundle',None)
        bundle_payload=bundle.wire() if bundle is not None else {}
        self.character_scope=bundle_payload.get('scope')
        self.persona_id = str(
            getattr(persona, "persona_id", "")
            or (self.character_scope.get("persona_id", "") if isinstance(self.character_scope, dict) else "")
            or ""
        ).strip()
        self.selected = read(current, self.scope, self.query,self.character_scope)
        message = turn.messages[-1]
        self.base = dict(schema_version=1, **self.scope, turn_id=f"{runtime.epoch}:{message.message_id}",
                         message_id=message.message_id, text=turn.text[:4000],
                         baseline_threshold=float(host._runtime_config.reply_probability_threshold),
                         backend=host._runtime_config.decision_backend,
                         mandatory=bool(turn.mandatory_reply or item.private_direct), timestamp=time.time(),
                         policy={k:v for k,v in self.selected.items() if k!='reply_projection'}, context={"wake_kind": turn.wake_kind,
                            "message_ids": [m.message_id for m in turn.messages[-16:]],
                            "reply_to_ids": [
                                m.reply_to or getattr(getattr(m, "semantics", None), "quoted_message_id", "")
                                for m in turn.messages[-16:]
                            ]})
        self.final = None
        bundle = getattr(item,'narrative_bundle',None)
        if bundle is not None:
            payload = bundle_payload
            character_scope = payload.get('scope',{})
            if character_scope.get('umo') == turn.session_key:
                self.base['context']['character_scope'] = {k:character_scope.get(k,'') for k in ('platform','umo','persona_id','instance_id')}
                self.base['context']['persona_summary'] = str(payload.get('character',{}).get('core_prompt',''))[:2000]

    def emit(self, kind, node=None, reply=None):
        try:
            host, runtime, current = self.host(), self.runtime(), self.source()
            if host is None or runtime is None or current is None or getattr(host, "_shutting_down", False):
                return
            if not self.source_current(host, runtime, current):
                return
            if reply is not None:
                mid = str(reply.get("message_id") or "")
                if not str(reply.get("text") or "").strip() or (mid and mid in self.seen_deliveries):
                    return
                if mid and getattr(runtime, "is_recalled", lambda _: False)(mid):
                    return
                if mid:
                    self.seen_deliveries.add(mid)
            event = {**self.base, "kind": kind}
            if self.final is not None:
                event["decision"] = self.final
            if node is not None:
                event["outcome"] = deepcopy(node.metadata.get("outcome", {}))
            if reply is not None:
                event["reply"] = reply
            current.ingest_dynamics_event(deepcopy(event))
        except Exception:
            # An optional learner cannot break admission or delivery.
            return

    def source_current(self, host, runtime, current):
        if (host is None or runtime is None or current is None or provider(host) is not current
                or runtime.epoch != self.epoch or str(getattr(runtime, "bot_id", "")) != self.account
                or getattr(host, "shadow_mode", False) is True or getattr(host, "enabled", True) is False
                or getattr(host.sovereign, "_persona_generation", 0) != self.owner_generation):
            return False
        scope = self.scope["scope"]
        sessions = getattr(host, "_sessions", None)
        if isinstance(sessions, dict) and (self.bound or scope in sessions) and sessions.get(scope) is not runtime:
            return False
        engine = getattr(current, "engine", None)
        if callable(getattr(engine, "allowed", None)) and not engine.allowed(scope):
            return False
        if callable(getattr(engine, "is_privacy_muted", None)) and engine.is_privacy_muted(scope, self.scope["member"]):
            return False
        sources = self.base["context"]
        recalled = getattr(runtime, "is_recalled", lambda _: False)
        return not any(recalled(mid) for k in ("message_ids", "reply_to_ids") for mid in sources.get(k, ()) if mid)

    def is_current(self, *, force: bool = False):
        host, current = self.host(), self.source()
        if ((self.selected.get("context") or self.selected.get("threshold") is not None)
                and not self.source_current(host, self.runtime(), current)):
            return False
        now = time.monotonic()
        if not force and now - float(getattr(self, "_last_current_ok_mono", 0.0) or 0.0) < 0.25:
            if host is not None and provider(host) is current:
                return True
        expression = getattr(self, 'expression_packet', None)
        if expression and expression.get('items'):
            from .expression_style import current as expression_current
            if host is None or provider(host) is not current or not expression_current(current, expression):
                self._last_current_ok_mono = 0.0
                return False
        scene = getattr(self, 'scene_packet', None)
        if scene is not None:
            from .scene_learning import current as scene_current
            if host is None or provider(host) is not current or not scene_current(current, scene):
                self._last_current_ok_mono = 0.0
                return False
        # If no learning affected this turn, absence or a new learner cannot cancel it.
        if not self.selected["context"] and self.selected["threshold"] is None:
            self._last_current_ok_mono = now
            return True
        if host is None or current is None or provider(host) is not current:
            self._last_current_ok_mono = 0.0
            return False
        latest = read(current,self.scope,self.query,self.character_scope)
        # New observations do not rewrite a frozen turn. Revoking any state that
        # this turn actually used still cancels it before delivery.
        ok = (all(version in latest['versions'] for version in self.selected['versions']) and
              (self.selected['threshold'] is None or latest['threshold'] == self.selected['threshold']))
        self._last_current_ok_mono = now if ok else 0.0
        return ok


def begin(host, runtime, item, persona):
    if item.shadow or not item.context.messages:
        return
    bot_id = str(getattr(runtime, "bot_id", "") or getattr(item.context, "bot_id", "") or "").strip()
    sent = getattr(runtime, "sent_id_set", ())
    if ((bot_id and str(getattr(item.context, "author", "")).strip() == bot_id)
            or (sent and any(m.message_id in sent for m in item.context.messages))):
        return
    current = provider(host)
    if current is None:
        return
    try:
        capture = TurnCapture(host, runtime, item, persona, current)
        for message in item.context.messages:
            node = runtime.dag.get_node(message.message_id)
            if node is not None:
                # Transient attribute, deliberately outside persistent node.metadata.
                node._dynamics_learning_capture = capture
        capture.emit("observed")
        _bind_expression_sources(host, runtime, item, capture)
    except Exception:
        return


def begin_merge(host, runtime, node, event, umo, persona, *, addressed=False):
    """合并态轻量观察入库。

    native_pass 回合不建 ModelTurn，persona_engine.process 又被 _persona_mode 闸跳过，
    故用触发节点建最小 item 跑 begin（内置学习记录本轮观察）。不做 snapshot_turn 的
    历史选择/boundary service I/O，回复路径无磁盘负担（证据写在线程池）。
    """
    current = provider(host)
    if current is None or node is None:
        return None
    from ..turn_decision import TurnContext, MessageSnapshot
    from ..persona_engine import ModelTurn
    sender_id = str(getattr(node, "user_id", "") or "")
    text = str(getattr(node, "text", "") or "")
    started = float(getattr(node, "timestamp", 0.0) or 0.0)
    msg = MessageSnapshot(
        message_id=str(node.msg_id), author=sender_id, text=text,
        reply_to=str(getattr(node, "reply_to_id", "") or ""),
        source_text=text, timestamp=started,
        author_name=str((getattr(node, "metadata", {}) or {}).get("sender_name") or ""),
    )
    turn = TurnContext(
        session_key=umo, author=sender_id, text=text, messages=(msg,), background=(),
        epoch=runtime.epoch, revision=getattr(runtime, "revision", 0),
        started_at=started, explicit=bool(addressed),
        wake_kind="at" if addressed else "none",
        bot_id=str(getattr(runtime, "bot_id", "") or ""),
    )
    item = ModelTurn(context=turn, events=(event,), observations={},
                     shadow=False, private_direct=False)
    begin(host, runtime, item, persona)
    return item


def capture_for(runtime, item):
    if not item.context.messages:
        return None
    dag = getattr(runtime, "dag", None)
    getter = getattr(dag, "get_node", None)
    if not callable(getter):
        return None
    node = getter(item.context.messages[-1].message_id)
    return getattr(node, "_dynamics_learning_capture", None)


def current(runtime, item, *, force: bool = False):
    capture = capture_for(runtime, item)
    return capture is None or capture.is_current(force=force)


def selected(runtime, item):
    capture = capture_for(runtime, item) if runtime is not None else None
    return deepcopy(capture.selected) if capture else read(None, {})


def augment_reply(prompt, runtime, item):
    selection=selected(runtime,item)
    context = selection["context"]
    projection=selection.get('reply_projection')
    if not context and projection is None:
        return prompt
    payload = json.loads(prompt)
    if projection is None:
        payload["reviewed_learning_context"] = context
    else:
        capture=capture_for(runtime,item)
        payload['dynamics_learning_reply']={**projection,'versions':selection['versions'],
            'baseline':capture.scope['baseline'],'host_version':capture.scope['host_version']}
        scene = getattr(capture, 'scene_packet', None)
        if scene is not None:
            payload['dynamics_learning_reply']['scene_selection'] = deepcopy(scene)
        expression = getattr(capture, 'expression_packet', None)
        if expression is not None:
            payload['dynamics_learning_reply']['expression_selection'] = deepcopy(expression)
    return json.dumps(payload, ensure_ascii=False)


def delivered(runtime, item, message_id, content):
    capture = capture_for(runtime, item)
    if capture is not None:
        capture.emit("outcome", reply={"message_id": str(message_id or ""), "text": content[:4000], "delivered": True})


def finalize(runtime, item, decision):
    capture = capture_for(runtime, item)
    if capture is None:
        return
    from ..conversation_intent import reply_interaction
    capture.base['context']['interaction'] = reply_interaction(item.context, runtime.jev_decision.get('interaction_frame'))
    # No provider prompts, response goals, keys, or unrelated historical messages.
    raw = getattr(runtime, "jev_decision", {}) if not item.private_direct else {}
    answers = {key: deepcopy(raw[key]) for key in ("join", "action", "state", "length", "completion", "recipient", "reason") if key in raw}
    capture.final = dict(action=decision.action, reason=decision.reason_code, length=decision.length,
                         state=decision.state, answers=answers)
    if len(json.dumps(capture.final, ensure_ascii=False)) <= 8000:
        capture.emit("decision")


def outcome(node):
    capture = getattr(node, "_dynamics_learning_capture", None)
    if capture is not None:
        capture.emit("outcome", node)


def affection(host, runtime, item):
    capture = capture_for(runtime,item)
    current = provider(host)
    getter = getattr(current,'get_affection_for_decision',None)
    if capture is None or not callable(getter):
        return None
    try:
        value = getter(**capture.scope)
        level = value.get('affection_level') if isinstance(value,dict) else None
        if (type(level) not in (int,float) or not math.isfinite(level) or level < 0 or
                value.get('scope') != capture.scope['scope'] or value.get('persona') != capture.scope['persona'] or
                value.get('user_id') != capture.scope['member']):
            return None
        return value
    except Exception:
        return None


def filter_legacy_social(host, scope, participants, rows):
    """Keep old style material; consume one authoritative slang/affection source."""
    current = provider(host)
    resolver = getattr(getattr(host, 'integrations', None), 'narrative_provider', None)
    if current is not None and callable(resolver) and resolver('self_learning') is current:
        return rows  # The native owner already produced these records.
    getter = getattr(current,'get_social_ownership',None)
    if not callable(getter):
        return rows
    try:
        ownership = getter(scope,participants)
        members = ownership.get('members',[])
        return [row for row in rows if not (
            isinstance(row,dict) and (
                str(row.get('source_id','')).startswith('affection:') and row.get('subject_id') in members or
                str(row.get('source_id','')).startswith('jargon:') and ownership.get('jargon') is True))]
    except Exception:
        return rows
