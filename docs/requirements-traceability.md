# 需求可追溯性

本表开启了可机器检查的 M0/M1 追溯。证据路径只在对应命令通过后才更新。

| 需求 | 契约/状态 | 实现 | 测试 | 证据 |
| --- | --- | --- | --- | --- |
| FR-001 | 网关 Session API | `services/gateway` | 实时进程 Smoke | create/query/close 通过运行中的服务 |
| FR-003 | Turn 流水线 | `services/orchestrator` | text/live E2E | BYPASS/TTS、LLM/TTS、直通、VC 与实时 ASR→LLM→TTS 通过 |
| FR-008 | generation/打断 | Orc + 数字人 + 目录 | TEST-E2E-003 | 取消、下游刷新、generation 持久化与亚 300ms 确认通过 |
| FR-009 | 租约作用域 | 调度器 | TEST-CT-002 | 单元测试通过 |
| FR-010 | SessionRecord CAS | 目录 | TEST-CT-003 + Smoke | 内存 CAS、Redis 编解码与实时 Redis 墓碑通过 |
| FR-013 | 无 GPU 配置 | supervisor/config | TEST-DEV-001/002/005 | Docker/Valkey 启动、幂等启动与干净停止通过 |
| FR-019 | 洁净室边界 | 仓库审计 | TEST-ARC-001 | 洁净室测试通过 |
| FR-020 | controller/viewer | 网关 + LiveKit 适配器 | TEST-E2E-010 | 作用域 JWT、viewer 发布拒绝、授权 controller 替换与房间清理通过 |
| FR-022 | SSE 事件 | 网关 | TEST-CT-013 | 有界回放、无竞态订阅、心跳与实时完成通过 |
| FR-032 | 不可变 PipelineSpec | common/网关 | TEST-CT-020 | 单元/契约测试通过 |
| FR-033 | 语音转换源 | VC + 数字人 | TEST-CT-021/E2E-016 | 连续 gRPC 流与非静音 WebRTC 输出通过 |
| FR-035 | 数字人动作 | 网关 + 数字人 | TEST-CT-023/E2E-018 | 白名单、优先级、幂等与 accepted/completed E2E 通过 |
