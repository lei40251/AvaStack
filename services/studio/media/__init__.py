"""媒体轨与播放缓冲。

功能：media 子包说明：媒体轨与播放缓冲。
上游：导入 media.* 的调用方。
下游：media/tracks.py。
"""

from .tracks import StudioTrack  # 项目内：下行媒体轨 StudioTrack

# __all__ 列出包对外公开的名称，供 from studio.media import * 使用
__all__ = ["StudioTrack"]
