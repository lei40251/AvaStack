"""SIP 接入。需要信令时再导入 signaling，单独使用媒体层无需 PJSUA2。

功能：sip 子包说明：SIP 电话接入（按需导入信令，媒体层可单独使用）。
上游：导入 sip.* 的调用方。
下游：sip/signaling.py、sip/media.py。
"""
