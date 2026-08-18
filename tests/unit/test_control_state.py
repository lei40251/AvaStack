"""Scheduler / Directory / Orchestrator / Avatar 控制状态与状态机的单元测试。

本文件不依赖任何外部进程，直接对内存中的状态机与存储实现做单元验证，
覆盖以下需求与测试编号：
- FR-009 / TEST-CT-002 / TEST-CT-016：Scheduler 租约获取幂等与租约唯一 Owner；
- FR-010 / TEST-CT-003：Session Directory 的 CAS 乐观并发控制与 Redis 编解码往返；
- FR-008：Orchestrator 中断幂等、副作用声明的原子性（对应 TEST-E2E-003/005）；
- FR-022 / TEST-CT-013：Orchestrator 事件日志发布与订阅之间无竞态丢失；
- FR-035 / TEST-CT-007 / TEST-CT-023：Avatar 单音频源约束与动作优先级仲裁。
"""
from __future__ import annotations

import asyncio

import pytest
from avastack.v1 import orchestrator_pb2
from avastack_avatar import AvatarAction, AvatarState
from avastack_common.errors import AvaStackError, ErrorCode
from avastack_common.pipeline import PipelineSpec
from avastack_directory import MemoryDirectory, SessionRecord, SessionStatus
from avastack_directory.store import decode_record, encode_record
from avastack_orchestrator import OrchestratorState, SessionRuntime
from avastack_orchestrator.state import OrchestratorEventLog
from avastack_scheduler import ResourceRequirement, Scope, StaticScheduler


def pipeline_text() -> PipelineSpec:
    """构造一个文本驱动的 PipelineSpec（TEXT + BYPASS + TTS + TEXT_SEMANTIC）。

    供本文件各测试创建 Session / 会话运行时复用，保证各测试使用的
    Pipeline 组合一致。
    """
    return PipelineSpec(
        input_mode="TEXT",
        conversation_mode="BYPASS",
        speech_output_mode="TTS",
        motion_mode="TEXT_SEMANTIC",
        voice_id="test-voice",
    )


@pytest.mark.asyncio
async def test_scheduler_is_idempotent_and_has_unique_owner() -> None:
    """验证 Scheduler 租约获取的幂等性与租约唯一 Owner（TEST-CT-002，FR-009）。

    验证行为：
    - 同一 SESSION Scope、同一 scope_id 下重复 acquire 必须返回同一个
      lease_id（获取幂等：重复创建/重试不会产生第二个租约，对应
      TEST-E2E-005 的“租约不泄漏”要求）；
    - 非会话 Owner 的实例（owner_instance_id="gateway"、owner_epoch=1）
      续租必须被拒绝并返回 PERMISSION_DENIED（TEST-CT-016 租约唯一 Owner）。
    """
    scheduler = StaticScheduler({"orchestrator": "127.0.0.1:50051", "avatar": "127.0.0.1:50104"})
    requirements = (ResourceRequirement("orchestrator"), ResourceRequirement("avatar"))
    first = await scheduler.acquire(
        tenant_id="tenant-a", scope=Scope.SESSION, scope_id="session-a", requirements=requirements
    )
    second = await scheduler.acquire(
        tenant_id="tenant-a", scope=Scope.SESSION, scope_id="session-a", requirements=requirements
    )
    assert first.lease_id == second.lease_id
    with pytest.raises(AvaStackError) as caught:
        await scheduler.renew(first.lease_id, owner_instance_id="gateway", owner_epoch=1)
    assert caught.value.code is ErrorCode.PERMISSION_DENIED


@pytest.mark.asyncio
async def test_directory_cas_and_tombstone() -> None:
    """验证 Session Directory 的 CAS 乐观并发与墓碑语义（TEST-CT-003，FR-010）。

    验证行为：
    - compare_and_set 基于 expected_version 做乐观并发控制：版本匹配时
      成功（CREATING -> ACTIVE），版本冲突时抛出 VERSION_CONFLICT
      （并发更新只有一个成功、冲突明确返回，见 TEST-CT-003 通过条件）；
    - terminate 写入墓碑：状态变为 TERMINATED，且之后 get 仍能读到该
      墓碑记录（Session 终止后保留墓碑，对应 FR-029 / TEST-CT-018）。
    """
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
    with pytest.raises(AvaStackError) as caught:
        await directory.compare_and_set(created.session_id, expected_version=1, generation=2)
    assert caught.value.code is ErrorCode.VERSION_CONFLICT
    terminated = await directory.terminate(created.session_id, expected_version=active.version)
    assert terminated.status is SessionStatus.TERMINATED
    assert await directory.get(created.session_id) == terminated


def test_directory_redis_record_codec_round_trip() -> None:
    """验证 SessionRecord 在 Redis 存储格式下的编解码往返（TEST-CT-003，FR-010）。

    完整填充所有字段（含版本号、generation、时间戳与 avatar_session_id）
    后，encode_record -> decode_record 必须与原记录完全相等，保证实时库中
    的 Session 公开状态可无损存取（实时库只存公开状态，见 TEST-SEC-012）。
    """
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
    """验证 Orchestrator 中断的幂等性与 generation 语义（FR-008，TEST-E2E-003）。

    验证行为：
    - 用同一个 event_id 连续中断两次必须返回完全一致的结果（重复投递
      不会触发第二次 generation 递增，对应 TEST-E2E-005 幂等与重复投递）；
    - 中断使 generation 在上一次 accept 的基础上恰好 +1（打断只增加一次）；
    - 中断后当前活跃 Turn 被清除（active_turn_id 为 None）。
    """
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
    """验证客户端事件 ID 对副作用的原子声明（FR-008 幂等性基础）。

    8 个并发 claim_side_effect 调用同一 event_id 时，必须恰好只有一个
    成功（True）、其余全部失败——保证同一 client_event_id 的副作用
    （模型调用、generation、事件、Avatar 动作）永远不会被重复执行。
    """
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
    """验证事件日志在“检查与等待”之间不会丢失发布（FR-022，TEST-CT-013）。

    先创建订阅并让等待任务挂起，再发布事件：订阅者必须收到同一
    event_id 的事件，证明订阅建立之后的事件发布不会被“先检查后等待”
    的竞态漏掉（这是 SSE 有界重放与终态不丢保证的基础）。
    """
    event_log = OrchestratorEventLog()
    subscription = event_log.subscribe()
    pending = asyncio.create_task(anext(subscription))
    await asyncio.sleep(0)
    published = await event_log.publish(orchestrator_pb2.OrchestratorEvent())
    received = await asyncio.wait_for(pending, timeout=1)
    assert received.event_id == published.event_id


@pytest.mark.asyncio
async def test_avatar_enforces_single_audio_source_and_action_priority() -> None:
    """验证 Avatar 的单音频源约束与动作优先级仲裁（TEST-CT-007/023，FR-035）。

    验证行为：
    - 音频源唯一：同一时刻只允许一个音频源驱动（此处为 TTS）；已有源
      播放时切换为 PASSTHROUGH 必须抛出 FAILED_PRECONDITION；
    - 动作优先级：高优先级 API 动作（priority=40）被 ACCEPTED，低优先级
      IDLE 动作（priority=10）被 REJECTED；已完成的高优先级动作再次提交
      返回 COMPLETED（action_id 幂等终态，见 TEST-CT-023）；
    - 动作白名单：不在支持列表内的动作（dance）必须返回
      UNSUPPORTED_ACTION（能力不足时明确拒绝）。
    """
    state = AvatarState()
    await state.create("session-a", pipeline_text())
    marker = await state.drive_audio(
        "session-a", source="TTS", generation=1, sequence=1, pcm=b"\x00\x00" * 480
    )
    assert marker == "test-avatar:TTS:seq=1:gen=1"
    with pytest.raises(AvaStackError) as caught:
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
    with pytest.raises(AvaStackError) as unsupported:
        await state.submit_action("session-a", AvatarAction("a3", "gesture", "dance", "API", 40))
    assert unsupported.value.code is ErrorCode.UNSUPPORTED_ACTION
