# 会话目录（Session Directory）

只存储公开的 Session 状态、稳定绑定、generation、墓碑（tombstone）与 CAS 版本号。
它绝不能包含 PCM、视频、完整对话、提示词、回复或原始凭证。

M1 包含一个内存契约实现和一个 Redis 实现。生产级持久化目前明确不作声明。
