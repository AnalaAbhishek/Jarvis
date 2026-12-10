import asyncio

import pytest

from jarvis_brain.security.tiers import Tier, ToolSpec


def _reg(brain):
    brain.registry.register(ToolSpec("t.free", Tier.FREE, "f"))
    brain.registry.register(ToolSpec("t.confirm", Tier.CONFIRM, "c", lambda a: "do the thing"))
    brain.registry.register(ToolSpec("t.strong", Tier.STRONG, "s", lambda a: "do the big thing"))
    brain.registry.register(ToolSpec("t.never", Tier.NEVER, "n"))
    brain.registry.register(
        ToolSpec("t.dyn", Tier.FREE, "d", classify=lambda a: Tier.NEVER if a.get("bad") else Tier.FREE)
    )


async def _answer_next(brain, approve: bool):
    for _ in range(100):
        if brain.gate.pending():
            await brain.gate.resolve(brain.gate.pending()[0].id, approve)
            return
        await asyncio.sleep(0.01)
    raise AssertionError("no confirmation appeared")


async def test_free_runs_unknown_and_never_refused(make_brain, approve_all):
    b = make_brain(approve_all)
    _reg(b)
    assert (await b.policy.authorize("t.free", {})).allowed
    assert not (await b.policy.authorize("nope", {})).allowed
    assert not (await b.policy.authorize("t.never", {})).allowed
    assert not (await b.policy.authorize("t.dyn", {"bad": True})).allowed
    assert (await b.policy.authorize("t.dyn", {})).allowed


async def test_confirm_needs_click_but_not_touch_id(make_brain, deny_all):
    b = make_brain(deny_all)  # Touch ID would fail, but CONFIRM tier doesn't use it
    _reg(b)
    task = asyncio.ensure_future(b.policy.authorize("t.confirm", {}))
    await _answer_next(b, True)
    assert (await task).allowed


async def test_confirm_denied_by_user(make_brain, approve_all):
    b = make_brain(approve_all)
    _reg(b)
    task = asyncio.ensure_future(b.policy.authorize("t.confirm", {}))
    await _answer_next(b, False)
    assert not (await task).allowed


async def test_strong_needs_owner_authentication_not_just_a_click(make_brain, deny_all):
    b = make_brain(deny_all)
    _reg(b)
    task = asyncio.ensure_future(b.policy.authorize("t.strong", {}))
    await _answer_next(b, True)  # user clicks yes, but Touch ID fails
    assert not (await task).allowed


async def test_strong_approved_when_owner_authenticates(make_brain, approve_all):
    b = make_brain(approve_all)
    _reg(b)
    task = asyncio.ensure_future(b.policy.authorize("t.strong", {}))
    await _answer_next(b, True)
    assert (await task).allowed
    assert approve_all.calls == ["do the big thing"]


async def test_silence_means_no(make_brain, approve_all):
    b = make_brain(approve_all, timeout=0.05)
    _reg(b)
    assert not (await b.policy.authorize("t.confirm", {})).allowed


async def test_confirmation_ids_are_single_use(make_brain, approve_all):
    b = make_brain(approve_all)
    _reg(b)
    task = asyncio.ensure_future(b.policy.authorize("t.confirm", {}))
    for _ in range(100):
        if b.gate.pending():
            break
        await asyncio.sleep(0.01)
    pid = b.gate.pending()[0].id
    assert await b.gate.resolve(pid, True)
    assert not await b.gate.resolve(pid, True)
    assert (await task).allowed
    assert not await b.gate.resolve("made-up", True)


async def test_every_decision_is_logged_and_chain_intact(make_brain, approve_all):
    b = make_brain(approve_all)
    _reg(b)
    await b.policy.authorize("t.free", {"password": "x"})
    await b.policy.authorize("t.never", {})
    events = b.log.tail()
    assert [e["tool"] for e in events] == ["t.free", "t.never"]
    assert b.log.verify()


def test_kill_phrase_hashed_and_matched(make_brain, approve_all, tmp_path):
    b = make_brain(approve_all)
    b.kill.set_phrase("Omega seven zero lockdown")
    assert not (tmp_path / "vault.bin").read_bytes().count(b"lockdown")
    assert b.kill.matches("hey jarvis, OMEGA seven-zero lockdown!! now")
    assert not b.kill.matches("omega seven zero")
    assert not b.kill.matches("what is the weather")


def test_weak_kill_phrases_rejected(make_brain, approve_all):
    b = make_brain(approve_all)
    for bad in ["stop", "kill it", "a b c"]:
        with pytest.raises(ValueError):
            b.kill.set_phrase(bad)


def test_unconfigured_kill_never_matches(make_brain, approve_all):
    assert not make_brain(approve_all).kill.matches("anything at all")


async def test_kill_severs_denies_everything_and_needs_auth_to_reset(make_brain, approve_all, deny_all):
    b = make_brain(approve_all)
    _reg(b)
    b.egress._allowed.add("api.anthropic.com")
    task = asyncio.ensure_future(b.policy.authorize("t.confirm", {}))
    await asyncio.sleep(0.05)
    b.kill.trigger("test")
    assert not (await task).allowed  # pending confirmation was auto-denied
    assert b.egress.severed
    assert not (await b.policy.authorize("t.free", {})).allowed
    assert b.vault._data is None
    # Re-arming needs the owner to authenticate.
    b2 = make_brain(deny_all)
    b2.kill.trigger("test")
    assert not await b2.kill.reset()
    assert b2.kill.active
    assert await b.kill.reset()
    assert not b.egress.severed
    assert (await b.policy.authorize("t.free", {})).allowed


def test_kill_hook_failure_does_not_stop_others(make_brain, approve_all):
    b = make_brain(approve_all)
    ran = []
    b.kill.on_trigger(lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    b.kill.on_trigger(lambda: ran.append(1))
    b.kill.trigger("x")
    assert ran == [1] and b.egress.severed
