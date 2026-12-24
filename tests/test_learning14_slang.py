import pytest

from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.contract import candidate
from .test_expression_sources import SCOPE, group  # noqa: F401
from .test_learning13_slang import book


@pytest.fixture
def review(group, tmp_path):
    _, _, engine = group
    obj = book(tmp_path)
    old = obj.add_slang_trial(SCOPE, phrase="咕咕", approved=True)
    engine.current_personas[SCOPE] = "fp"
    engine.character_scopes[SCOPE, "fp"] = dict(umo=SCOPE, persona_id="A", platform="p")
    source = dict(id="src", member="11", scope=SCOPE, persona="fp", persona_id="A",
                  message_id="901", baseline="b", host_version="v", text="咕咕", context={"mentions": ["17"]})
    raw = dict(category="jargon", key="咕咕", member="", value="临时推迟", reason="人工核对", evidence_ids=["src"])
    store = engine.store
    p = store.propose(candidate(raw, [source], None), "human", "test")
    store.apply(p["id"], "human:owner", p["updated"])
    obj.configure(slang_enabled=False)
    args = dict(umo=SCOPE, item_id=old["id"], phrase="咕咕", engine=engine, persona="fp",
                persona_id="A", entry_id=p["entry_id"], revision=1, meaning="临时推迟",
                actor="human:reviewer", confirmed=True)
    return obj, args


def test_manual_link_does_not_grant_trial_or_copy_meaning(review):
    obj, args = review
    original = obj.list_all(SCOPE)
    store = args["engine"].store
    changes = store.db.total_changes
    link = obj.confirm_legacy_slang(**args)
    data = obj._path(SCOPE).read_bytes()
    assert link["revision"] == 1 and link["persona_id"] == "A"
    assert "临时推迟" not in data.decode()
    assert book(obj.data_dir).confirm_legacy_slang(**args) == link
    assert obj._path(SCOPE).read_bytes() == data
    assert store.db.total_changes == changes
    assert obj.list_all(SCOPE) == original
    assert not book(obj.data_dir).try_use_slang(SCOPE, persona_id="A")
    with pytest.raises(ValueError, match="conflicting"):
        obj.confirm_legacy_slang(**dict(args, actor="human:other"))


@pytest.mark.parametrize("change", [
    dict(confirmed=1), dict(confirmed=False), dict(actor="llm:auto"), dict(meaning=""),
    dict(meaning="另一个含义"), dict(persona="old"), dict(persona_id="B"),
    dict(umo="q:GroupMessage:42"), dict(revision=2), dict(phrase="别的词"),
    dict(entry_id="other"), "muted", "withdrawn", "disabled", "platform", "rollback",
])
def test_invalid_mapping_is_read_only(review, change):
    obj, args = review
    engine = args["engine"]
    store = engine.store
    if change == "muted":
        store.set_local_privacy_mute(SCOPE, "17", True)
    elif change == "withdrawn":
        store.source_withdrawals.record(SCOPE, "11", "901")
    elif change == "disabled":
        engine.config["enabled"] = False
    elif change == "platform":
        engine.character_scopes[SCOPE, "fp"]["platform"] = "q"
    elif change == "rollback":
        store.rollback(store.entries()[0]["proposal_id"], "human:test")
    else:
        args.update(change)
    data = obj._path(SCOPE).read_bytes()
    with pytest.raises(ValueError):
        obj.confirm_legacy_slang(**args)
    assert obj._path(SCOPE).read_bytes() == data
