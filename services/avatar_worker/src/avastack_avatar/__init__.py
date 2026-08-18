"""avastack_avatar 包：测试用 Avatar（数字人）引擎的公开 API 面。"""

# ---------------------------------------------------------------------------
# avastack_avatar 包：Avatar Worker（数字人工作者）的公开 API 面。
# ---------------------------------------------------------------------------
# 该包实现"测试用 Avatar 引擎"：不含任何模型推理，而是用确定性的状态机
# 与媒体轨道模拟一个数字人（Avatar）的行为：
#   * AvatarAction —— 动作指令（手势 / 表情 / 视线 / 姿态等）的载体；
#   * AvatarState  —— 会话级状态机：管理动作优先级仲裁、音频驱动、
#                     打断（interrupt）与代际（generation）语义；
#   * TestAvatarEngine —— 测试引擎：为每帧音频生成确定性标记。
# 此处仅导出最常用的三个类型；其余实现细节由 core / media / server 提供。
# ---------------------------------------------------------------------------
from .core import AvatarAction, AvatarState, TestAvatarEngine

__all__ = ["AvatarAction", "AvatarState", "TestAvatarEngine"]
