# 第 12 课随堂推演｜第二次 yield 把 200 交给了谁？

[返回第 12 课讲义](lesson-12.md)

课堂上最初的预测是「第二次 `yield 200` 会让 `value` 变成 200，再执行一次业务代码」。后来又遇到一个更具体的问题：「为什么第二次调用的是 `__aexit__()`，而不是再调用一次 `__aenter__()`？」

下面按理解这个问题的过程拆开实验。每段代码都能独立运行（Python 3.10+）。先预测输出，再展开答案。第 5、7 步会故意报错。

## 1. 先看缩进，什么时候调用退出方法？

先去掉生成器和装饰器。预测完整输出，尤其注意 B 在 E 前面还是后面。

```python
import asyncio

class Manager:
    async def __aenter__(self):
        print("A")
        return 100

    async def __aexit__(self, exc_type, exc, tb):
        print("B")


async def main():
    obj = Manager()
    print("C")
    async with obj as value:
        print("D")
        print(value)
        print("E")
    print("F")

asyncio.run(main())
```

<details>
<summary>展开答案与推演</summary>

输出依次是 `C → A → D → 100 → E → B → F`。

在这个正常执行的例子里，可以把 `main` 中间的代码读成：

```python
value = await obj.__aenter__()
print("D")
print(value)
print("E")
await obj.__aexit__(None, None, None)
```

读到缩进结束，业务代码块已经完成，下一步就是退出。类似 JS 的 `try { ... } finally { await obj.exit() }`。`async with` 没有循环，进入成功后只执行一次代码块。

</details>

## 2. 两个方法能共享同一份状态吗？

两个方法都调用了 `next_value()`，它们各自得到多少？

```python
import asyncio

class Manager:
    def __init__(self):
        self.count = 0

    def next_value(self):
        self.count += 1
        return self.count

    async def __aenter__(self):
        return self.next_value()

    async def __aexit__(self, exc_type, exc, tb):
        result = self.next_value()
        print("退出", result)


async def main():
    obj = Manager()
    async with obj as value:
        print("业务", value)
    print("结束")

asyncio.run(main())
```

<details>
<summary>展开答案与推演</summary>

输出依次是 `业务 1 → 退出 2 → 结束`。同一个 `obj` 保存了计数器。第二次调用的是 `next_value()`，它的调用者是退出方法。只有进入方法的返回值赋给了 `value`。

</details>

## 3. 单独观察 anext()，生成器什么时候结束？

去掉上下文管理器。创建 `gen` 时会打印 A 吗？第二次推进时，先打印 B 还是先抛异常？

```python
import asyncio

async def original_connection():
    print("A")
    yield 100
    print("B")


async def main():
    gen = original_connection()
    print("已创建")
    value = await anext(gen)
    print(value)
    try:
        value2 = await anext(gen)
        print(value2)
    except StopAsyncIteration:
        print("结束了")
    print("C")

asyncio.run(main())
```

<details>
<summary>展开答案与推演</summary>

输出依次是 `已创建 → A → 100 → B → 结束了 → C`。

调用异步生成器函数只创建对象。第一次 `anext(gen)` 才执行到 `yield 100`。第二次从暂停处恢复，打印 B，运行到函数末尾，抛出 `StopAsyncIteration`。异常被捕获，所以 C 也会打印。

**只改一行再预测。** 在 `print("B")` 下一行同级加上 `yield 200`，输出变成 `已创建 → A → 100 → B → 200 → C`。第二次推进拿到值，跳过了 `except`。

</details>

## 4. 用生成器替换计数器，第二个值交给谁？

回到第 2 步。把计数器换成同一个生成器。预测两次打印的数值，业务代码会执行几次？

```python
import asyncio

async def original_connection():
    print("A")
    yield 100
    print("B")
    yield 200
    print("C")


class Manager:
    def __init__(self):
        self.gen = original_connection()

    async def __aenter__(self):
        return await anext(self.gen)

    async def __aexit__(self, exc_type, exc, tb):
        result = await anext(self.gen)
        print("退出", result)


async def main():
    obj = Manager()
    async with obj as value:
        print("业务", value)
    print("结束")

asyncio.run(main())
```

<details>
<summary>展开答案与推演</summary>

输出依次是 `A → 业务 100 → B → 退出 200 → 结束`。这次两个 `yield` 都成功了。

| 谁在执行 | 推进生成器 | 谁收到结果 |
|---|---|---|
| `__aenter__()` | 第一次，暂停在 `yield 100` | 返回给 `as value` |
| 业务代码 | 没有推进 | 打印 `value`，仍为 100 |
| `__aexit__()` | 第二次，暂停在 `yield 200` | 退出方法的局部变量 `result` |

第二次得到的值没有赋给 `value`。也没有第三次推进去执行 C。这个自定义管理器只用于观察调用关系，未实现完整的生成器清理。

</details>

## 5. 只加一项检查，为什么同一个 200 现在触发报错？

对比第 4 步，只有退出方法变了。第二次推进成功时进哪个分支？删除 `yield 200` 后呢？

```python
import asyncio

async def original_connection():
    print("A")
    yield 100
    print("B")
    yield 200
    print("C")


class Manager:
    def __init__(self):
        self.gen = original_connection()

    async def __aenter__(self):
        return await anext(self.gen)

    async def __aexit__(self, exc_type, exc, tb):
        try:
            result = await anext(self.gen)
        except StopAsyncIteration:
            print("正常结束")
        else:
            print("意外获得", result)
            raise RuntimeError("generator didn't stop")


async def main():
    obj = Manager()
    async with obj as value:
        print("业务", value)
    print("结束")

asyncio.run(main())
```

<details>
<summary>展开答案与推演</summary>

保留第二个 `yield`，依次看到 `A → 业务 100 → B → 意外获得 200`，随后抛出 `RuntimeError: generator didn't stop`。没有 C，也没有「结束」。

这里容易看反。**正因为第二次推进成功拿到了 200，才会进入 `else`**。退出方法要求生成器结束，所以主动报错。

只删除 `yield 200`，保留 `print("C")`，输出变成 `A → 业务 100 → B → C → 正常结束 → 结束`。这一次生成器走到末尾，`except StopAsyncIteration` 接住了结束信号。

</details>

## 6. 装饰器什么时候调用 wrapper？

先用普通赋值展开装饰器。哪一步创建生成器？哪一步才打印 A？这里用简化版管理器，只演示业务代码正常返回的路径。

```python
import asyncio

class Manager:
    def __init__(self, gen):
        self.gen = gen

    async def __aenter__(self):
        return await anext(self.gen)

    async def __aexit__(self, exc_type, exc, tb):
        try:
            result = await anext(self.gen)
        except StopAsyncIteration:
            print("正常结束")
        else:
            print("意外获得", result)
            raise RuntimeError("generator didn't stop")


def demo_contextmanager(func):
    def wrapper():
        gen = func()
        return Manager(gen)
    return wrapper


async def original_connection():
    print("A")
    yield 100
    print("B")


connection = demo_contextmanager(original_connection)


async def main():
    obj = connection()
    print("已创建管理器")
    async with obj as value:
        print("业务", value)
    print("结束")

asyncio.run(main())
```

<details>
<summary>展开答案与推演</summary>

输出依次是 `已创建管理器 → A → 业务 100 → B → 正常结束 → 结束`。

1. `connection = demo_contextmanager(original_connection)` 返回 `wrapper`，此时还没调用它。
2. `obj = connection()` 才调用 `wrapper()`。其中 `func()` 创建生成器，`Manager(gen)` 保存它。此时还没有 A。
3. `async with` 触发进入方法，第一次 `anext()` 才打印 A。
4. 业务代码结束，退出方法第二次推进生成器，打印 B 并收到结束信号。

把 `original_connection` 改名为 `connection`，在定义上方加 `@demo_contextmanager`，就可以省去手动赋值那一行。

</details>

## 7. 换回标准库，重看最初的问题

现在用真正的 `@asynccontextmanager`。预测 A、B、C 哪些会出现，以及 `value` 是否会变成 200。

```python
import asyncio
from contextlib import asynccontextmanager


@asynccontextmanager
async def connection():
    print("A")
    yield 100
    print("B")
    yield 200
    print("C")


async def main():
    async with connection() as value:
        print("业务", value)
    print("结束")

asyncio.run(main())
```

<details>
<summary>展开答案与推演</summary>

输出依次是 `A → 业务 100 → B`，随后抛出 `RuntimeError: generator didn't stop`。

标准库在正常退出时推进生成器，要求它结束。第二个 `yield` 确实执行了，退出方法收到了 200，发现生成器还没结束，于是报错并关闭生成器。业务代码不会再执行，C 和「结束」也不会打印。

前面的教学版只模拟了正常退出时的检查。标准库还会处理异常路径。业务代码抛出异常时，退出方法通过 `athrow()` 把异常送回 `yield` 所在的位置。需要保证执行的资源清理应放在 `finally` 中。

</details>

**回到课堂上的问题。** 是 `async with` 决定了先进入、再执行业务、最后退出。是管理器在进入和退出方法里分别调用了 `anext()`。第 4 步证明自定义管理器可以接收第二个值，第 5 步和第 7 步说明了为什么 `@asynccontextmanager` 要求一次正常使用恰好执行一次 `yield`。
