# Demo 浏览器前端

[index.html](index.html) 提供页面，[client.js](client.js) 处理麦克风采集、WebRTC 协商、远端播放和会话控制。

从 getUserMedia()、addTrack() 和 createOffer() 跟到 /api/rtc，服务端由 [api/app.py](../api/app.py) 接收。

[返回 Studio 模块索引](../README.md)
