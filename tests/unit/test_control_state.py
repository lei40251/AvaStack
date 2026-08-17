from __future__ import annotations

import asyncio

import pytest
from xavatar.v1 import orchestrator_pb2
from xavatar_avatar import AvatarAction, AvatarState
from xavatar_common.errors import ErrorCode, XAvatarError
from xavatar_common.pipeline import PipelineSpec
from xavatar_directory import MemoryDirectory, SessionRecord, SessionStatus
from xavatar_directory.store import decode_record, encode_record
from xavatar_orchestrator import OrchestratorState, SessionRuntime
from xavatar_orchestrator.state import OrchestratorEventLog
from xavatar_scheduler import ResourceRequirement, Scope, StaticScheduler


def pipeline_text() -> PipelineSpec:
    return PipelineSpec(
        input_mode="TEXT",
        conversation_mode="BYPASS",
        speech_output_mode="TTS",
        motion_mode="TEXT_SEMANTIC",
        voice_id="test-voice",
    )


@pytest.mark.asyncio
async def test_scheduler_is_idempotent_and_has_unique_owner() -> None:
    scheduler = StaticScheduler({"orchestrator": "127.0.0.1:50051", "avatar": "127.0.0.1:50104"})
    requirements = (ResourceRequirement("orchestrator"), ResourceRequirement("avatar"))
    first = await scheduler.acquire(
        tenant_id="tenant-a", scope=Scope.SESSION, scope_id="session-a", requirements=requirements
    )
    second = await scheduler.acquire(
        tenant_id="tenant-a", scope=Scope.SESSION, scope_id="session-a", requirements=requirements
    )
    assert first.lease_id == second.lease_id
    with pytest.raises(XAvatarError) as caught:
        await scheduler.renew(first.lease_id, owner_instance_id="gateway", owner_epoch=1)
    assert caught.value.code is ErrorCode.PERMISSION_DENIED


@pytest.mark.asyncio
async def test_directory_cas_and_tombstone() -> None:
    directory = MemoryDirectory()
    created = await directory.create(
        SessionRecord(
            session_id="session-a",
            tenant_id="tenant-a",
            pipeline=pipeline_text(),
            status=SessionStatus.CREATING,
            generation=1,
            version=1,
            orchestrator_endpoint="127.0.0.1:50051",
            avatar_endpoint="127.0.0.1:50104",
            lease_id="lease-a",
        )
    )
    active = await directory.compare_and_set(
        created.session_id, expected_version=1, status=SessionStatus.ACTIVE
    )
    with pytest.raises(XAvatarError) as caught:
        await directory.compare_and_set(created.session_id, expected_version=1, generation=2)
    assert caught.value.code is ErrorCode.VERSION_CONFLICT
    terminated = await directory.terminate(created.session_id, expected_version=active.version)
    assert terminated.status is SessionStatus.TERMINATED
    assert await directory.get(created.session_id) == terminated


def test_directory_redis_record_codec_round_trip() -> None:
    record = SessionRecord(
        session_id="session-codec",
        tenant_id="tenant-a",
        pipeline=pipeline_text(),
        status=SessionStatus.ACTIVE,
        generation=2,
        version=3,
        orchestrator_endpoint="127.0.0.1:50051",
        avatar_endpoint="127.0.0.1:50104",
        lease_id="lease-codec",
        avatar_session_id="avatar-codec",
        created_at_unix_ms=1,
        updated_at_unix_ms=2,
        expires_at_unix_ms=3,
    )
    assert decode_record(encode_record(record)) == record


@pytest.mark.asyncio
async def test_orchestrator_interrupt_is_idempotent() -> None:
    state = OrchestratorState()
    runtime = await state.start_session(
        SessionRuntime("session-a", "tenant-a", pipeline_text(), "avatar", "avatar-session")
    )
    accepted = await state.accept_text("session-a", event_id="event-1", text="hello")
    first = await state.interrupt("session-a", event_id="interrupt-1")
    second = await state.interrupt("session-a", event_id="interrupt-1")
    assert first == second
    assert first["generation"] == accepted["generation"] + 1
    assert runtime.active_turn_id is None


@pytest.mark.asyncio
async def test_orchestrator_side_effect_claim_is_atomic() -> None:
    state = OrchestratorState()
    await state.start_session(
        SessionRuntime("session-a", "tenant-a", pipeline_text(), "avatar", "avatar-session")
    )
    claims = await asyncio.gather(
        *(state.claim_side_effect("session-a", event_id="event-1") for _ in range(8))
    )
    assert claims.count(True) == 1


@pytest.mark.asyncio
async def test_event_log_does_not_miss_publish_between_check_and_wait() -> None:
    event_log = OrchestratorEventLog()
    subscription = event_log.subscribe()
    pending = asyncio.create_task(anext(subscription))
    await asyncio.sleep(0)
    published = await event_log.publish(orchestrator_pb2.OrchestratorEvent())
    received = await asyncio.wait_for(pending, timeout=1)
    assert received.event_id == published.event_id


@pytest.mark.asyncio
async def test_avatar_enforces_single_audio_source_and_action_priority() -> None:
    state = AvatarState()
    await state.create("session-a", pipeline_text())
    marker = await state.drive_audio(
        "session-a", source="TTS", generation=1, sequence=1, pcm=b"\x00\x00" * 480
    )
    assert marker == "test-avatar:TTS:seq=1:gen=1"
    with pytest.raises(XAvatarError) as caught:
        await state.drive_audio(
            "session-a", source="PASSTHROUGH", generation=1, sequence=2, pcm=b"\x00\x00"
        )
    assert caught.value.code is ErrorCode.FAILED_PRECONDITION
    high = AvatarAction("a1", "gesture", "wave", "API", 40)
    low = AvatarAction("a2", "gesture", "wave", "IDLE", 10)
    assert await state.submit_action("session-a", high) == "ACCEPTED"
    assert await state.submit_action("session-a", low) == "REJECTED"
    assert await state.complete_action("session-a", "a1") == "COMPLETED"
    assert await state.submit_action("session-a", high) == "COMPLETED"
    with pytest.raises(XAvatarError) as unsupported:
        await state.submit_action("session-a", AvatarAction("a3", "gesture", "dance", "API", 40))
    assert unsupported.value.code is ErrorCode.UNSUPPORTED_ACTION
