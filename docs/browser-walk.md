# 浏览器走查

改了 UI 之后，在真实浏览器（本机的 Chrome）里把流程走一遍、用页面文字断言、留下视频和截图。工具在 `tests/browser-walk/`，用的是 Playwright 自己的 API，没有另包一层。浏览器都不开窗口，不占屏幕。

下面的命令都从 worktree 根目录跑，写的是 Watt Code 会话里的 cell（`sh`、`sh_bg`）；在普通终端里去掉 `sh(...)` 直接跑里面的命令即可。命令和输出都实跑过。

## 0. 前提

- **会话要在 Full access 下。** Workspace Write 下 `deploy.sh` 写不了 `~/.cache/watt-code/`（`Operation not permitted`），Chrome 自己的隔离也起不来（`sandbox initialization failed`，进程崩溃）。权限由用户在输入框下方切换；切换后要新建并选中一个 runtime。看到这两种报错时，停下来请用户切换，不要绕。
- 本机装了 Chrome 和 Node。
- 安装（一次）：
  ```python
  r = sh('cd tests/browser-walk && npm ci', timeout=300)   # returncode 0; "added 3 packages"
  ```
  不下载 Playwright 自带的浏览器。录视频要用 Playwright 的 ffmpeg：`ls ~/Library/Caches/ms-playwright` 里没有 `ffmpeg-*` 时，跑一次 `cd tests/browser-walk && npx playwright install ffmpeg`（唯一允许的下载）。

## 1. 起一个实例，拿到地址

照 `PROJECT.md` 的「验证运行」，用自己 worktree 的默认 home 和系统分配的端口。Watt Code 会话里的 `sh` 会继承所在实例启动时的 `WATT_CODE_DSH_HOME` 和 `WATT_CODE_PORT`（日常环境带着固定端口），不去掉就会撞上那个实例的 home 或端口，所以在会话里起和关都用 `env -u`：

```python
import re, time
inst = sh_bg('env -u WATT_CODE_DSH_HOME -u WATT_CODE_PORT bash scripts/deploy.sh', purpose='instance for the browser walk')
m = None
for _ in range(120):
    m = re.search(r'http://127\.0\.0\.1:\d+/\S*', inst.stdout)
    if m or inst.returncode is not None:
        break
    time.sleep(1)
url = m.group(0)        # http://127.0.0.1:<port>/?token=<...>
```

大约 10 秒。地址里的 `?token=…` 是登录用的，整个地址原样用。`inst.returncode` 不是 `None` 就是没起来，看 `inst.stderr`：
- `set WATT_CODE_TARGET_DSH …`：命令前加 `WATT_CODE_TARGET_DSH="$HOME/.cache/watt-code/dsh"`。
- `already running (pid …)`：这个 home 已经有一个实例。看输出里的 `DSH_HOME=` 是不是自己 worktree 的默认 home：不是，说明漏了 `env -u`；是，确认那个实例是谁的，是自己留下的就先用下面第 5 节的命令关掉。

## 2. 摸索：开着 Chrome，一步一步看

```python
chrome = sh_bg('bash tests/browser-walk/chrome.sh', purpose='browser for exploring')
```

一个 worktree 只开一个；已经开着时再跑，输出 `A Chrome is already open for this worktree.`，退出码 1。每次启动都是全新的 profile。

之后每一步写一个小脚本（放 `.browser-walk/` 里，不进 git），用 `sh` 跑。`attach()` 连上这个 Chrome 并返回它的页面；脚本结束时 `browser.close()` 只是断开，页面状态留在 Chrome 里，下一个脚本接着用。

`.browser-walk/step1.mjs`（`<root>` 换成 worktree 根的绝对路径）：

```js
import { attach } from '<root>/tests/browser-walk/attach.mjs'
const { browser, page } = await attach()
await page.goto(process.env.WATT_CODE_URL)
// A browser that has never opened the instance gets a preview notice first.
await page.getByRole('dialog', { name: 'Preview Notice' }).getByRole('button', { name: 'Continue' }).click()
await page.getByRole('button', { name: 'Open right sidebar' }).click()
await page.getByRole('button', { name: 'Watt Code runtime' }).click()
await browser.close()
```

`.browser-walk/step2.mjs`（不 `goto`，直接看上一步留下的页面）：

```js
import { attach } from '<root>/tests/browser-walk/attach.mjs'
const { browser, page } = await attach()
await page.getByText('Watt runtime', { exact: true }).waitFor()
console.log(await page.locator('body').ariaSnapshot())
await browser.close()
```

```python
sh(f"WATT_CODE_URL='{url}' node .browser-walk/step1.mjs", timeout=60)
r = sh('node .browser-walk/step2.mjs', timeout=60)
show_to_llm(r.stdout[-1500:], size=1500)     # ... - strong: Watt runtime / - button "New" / - button "Refresh" ...
```

`ariaSnapshot()` 打印的是页面的文字视图（role、name、text），断言和下一步点什么都从这里读；截图模型看不了。常用的还有：
- `page.on('console', m => console.log('CONSOLE', m.text()))`、`page.on('request', r => console.log(r.method(), r.url()))`，写在操作之前。
- 页面里的 `confirm` 对话框默认被取消：要接受就先 `page.on('dialog', d => d.accept())`。
- 目标 DSH 的 **Add workspace** 会在用户的屏幕上弹系统的选目录对话框，走查里不要点。

没有开着的 Chrome 时，`attach()` 等 5 秒后报 `No Chrome is open for this worktree. Start it with: sh_bg('bash tests/browser-walk/chrome.sh', purpose='browser for exploring')`。

用完：`chrome.kill()`。

## 3. 交证据：把流程写成一个 walk

一个 walk 是 `tests/browser-walk/walks/<name>.spec.ts`，一个文件一个 test；从 `walks/example.spec.ts` 复制着改。规则：
- 地址只从 `WATT_CODE_URL` 读：`await page.goto(process.env.WATT_CODE_URL!)`。
- 断言用页面文字：`await expect(page.getByRole('tab', { name: 'Services' })).toBeVisible()`。
- 每个关键步骤之后 `await shot(page, testInfo, '02-runtime-panel')`：两位序号、小写字母数字和连字符。

跑（自己起一个不开窗口的 Chrome，和第 2 步那个无关）：

```python
r = sh(f"cd tests/browser-walk && WATT_CODE_URL='{url}' npx playwright test walks/example.spec.ts", timeout=180)
# returncode 0, stdout ends with "1 passed (3.5s)"; 1 = an assertion failed
```

没设 `WATT_CODE_URL` 时报 `Set WATT_CODE_URL to the address the instance printed when it started, e.g. WATT_CODE_URL=http://127.0.0.1:<port>`。

产物在 worktree 根下的 `.browser-walk/`（不进 git），只属于最近一次运行，下一次开跑时清掉：

```
.browser-walk/results.json                                  Playwright JSON 报告
.browser-walk/artifacts/<walk>-<test 名>/video.webm          整段录像
.browser-walk/artifacts/<walk>-<test 名>/trace.zip           每一步的页面、console、请求
.browser-walk/shots/<walk>/<NN>-<名字>.png                   shot() 的截图，路径固定
```

walk 失败时同样有这些，另有 `artifacts/…/error-context.md`：失败那一刻的页面文字视图，先读它。trace 用 `npx playwright show-trace <trace.zip>` 看（会开窗口，给人用）。运行被杀掉（比如 `sh` 超时）时没有 `results.json`，这一遍不算数，重跑。

## 4. 留下录像

`.browser-walk/` 里的产物只属于最近一次运行，下一次开跑会清掉。交付用的那一遍跑完后，拷到不会被清的 `.browser-walk/kept/<ticket key>/`：

```python
key = '<ticket key>'
r = sh(f'rm -rf .browser-walk/kept/{key} && mkdir -p .browser-walk/kept/{key} && cp -R .browser-walk/results.json .browser-walk/artifacts .browser-walk/shots .browser-walk/kept/{key}/')
```

录像留在本机，不上传。手测清单 `docs/features/<ticket key>/manual-e2e.md` 的开头写这个目录的绝对路径和录像对应的 commit。

交付用的走查每个 ticket 只做一次，放在最后：code review 通过、准备提交的那个 commit 上。录完又改了东西，不自己重录：报告录像对应哪个 commit、之后改了什么、录像有没有覆盖到，由 owner 决定。走查本身失败的那一遍不算，修好再录。

## 5. 收尾

```python
chrome.kill()                                   # 开过第 2 步的 Chrome 的话
stop = sh('env -u WATT_CODE_DSH_HOME python3 scripts/stop.py', timeout=60)  # "stop: DSH pid … stopped"，每个 runtime 一行；退出码 0
```

`stop.py` 返回 1 时按它列出的问题处理并报告。不带 `env -u` 的 `stop.py` 在会话里停的是会话所在的那个实例，不是自己起的这个。
