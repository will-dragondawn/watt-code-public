# 测试编写指南

[English](test-writing.md)

## 等真正的就绪，不等副作用

Unix socket 的 `bind()` 先建出 socket 文件，之后 `listen()` 才让它接受连接。并行调度会把这段间隔
拉大：文件一出现就开始的测试可能以 `ConnectionRefusedError` 失败。下一步需要连接，就等一次真实
连接成功；需要协议可用，就等握手完成。等待要有上限，只对预期内的启动错误重试，子进程提前退出时
报出它的 stderr。两种结果下都要关掉探测连接、清理子进程。等的条件不对，固定的 sleep 修不好它。

例子：[`test_server_protocol.py`](../packages/runtime/tests/development/unit/test_server_protocol.py)
里的 `_wait_ready()`。

## 观察行为，不要触发它

要证明宿主在没有请求的情况下发现 runtime 崩溃：先建立连接，杀掉 runtime，然后等宿主缓存的选择
被清掉，期间不向 runtime 发任何请求。等的时候不要调 `list()`、`status()`，也不要重连：这些动作
自己就可能触发检测，或者干扰断线处理。超时就报告“选择没有被清掉”，不要继续去重新绑定，让后面的
`SELECTION_CHANGED` 错误盖住最先失败的地方。

这个例子里的 bug 不是超时太短。进程的 `exit` 和 socket 的 `close` 两个事件先后顺序不定；`exit`
先到时，宿主在本地关了 socket，`onLost` 就不触发了。修这个竞争，不要把测试从“自动发现”改成
“发一次请求后发现”。

例子：[`f15-target-dsh.mts`](../tests/acceptance/integration/helpers/f15-target-dsh.mts) 里的
`ac3-crash`。

写断言之前先问：**我等的是下一步真正需要的状态吗？产品没实现这个行为时，这个测试还会通过吗？**
诊断时单独跑这个测试，然后用项目的并行入口验证和时序有关的修复。
