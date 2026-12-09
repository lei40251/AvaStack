"""为本机原生 Studio 转发 Compose 内的模型端口。"""

import asyncio
from functools import partial


async def relay(reader, writer):
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()
    if writer.can_write_eof():
        writer.write_eof()


async def forward(reader, writer, host, port):
    remote = None
    try:
        upstream, remote = await asyncio.open_connection(host, port)
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(relay(reader, remote))
            tasks.create_task(relay(upstream, writer))
    except* OSError:
        pass
    finally:
        writer.close()
        if remote:
            remote.close()


async def main():
    targets = [
        (29605, "funasr", 10095),
        (29606, "melotts", 50000),
        (29607, "qwen", 8000),
        (29608, "mosstts", 50000),
        (29609, "kokoro", 50000),
    ]
    servers = [
        await asyncio.start_server(partial(forward, host=host, port=port), "0.0.0.0", local)
        for local, host, port in targets
    ]
    await asyncio.gather(*(server.serve_forever() for server in servers))


if __name__ == "__main__":
    asyncio.run(main())
