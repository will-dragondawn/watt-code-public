# 图片进 context：草图

## runtime

```python
IMAGE_TO_LLM_DOC = """\
image_to_llm(path: str | os.PathLike[str]) -> None
Show one image file (png, jpeg, webp, gif) to yourself. It appears in this cell's result, in call order with show_to_llm output. The file is read when the cell ends, so give each image its own file name; the file name is shown next to the image. An image that cannot be shown becomes one line saying why."""

def image_to_llm(path):
    # resolve like read_file; stat it
    #   missing -> FileNotFoundError, directory -> IsADirectoryError, other non-regular -> OSError   (model-visible)
    # deliver ("image", absolute path) through the same _deliver ownership rule as show_to_llm; return None
    ...
```

cell 的输出列表从 `list[str]` 变成有两种项的列表；结果帧里：

```python
"outputs": [{"text": "..."}, {"image": "/abs/path/shot.png"}, {"text": "..."}]
```

## 协议（v5 → v6）

```ts
export type OutputItem = { text: string } | { image: string }   // exactly one key; image is an absolute path
export const RUNTIME_PROTOCOL_VERSION = 6
// parseOutputItem: any other key set, a non-string value, or a relative image path -> fail(...)
```

## 宿主

结算在 `execute_code` 的 `execute` 里做（它是 async 的）。`execute` 返回的 `value` 仍是 `CellResult`；结算结果经 `finalize.ts` 里已有的那种按 `exec` 记的旁路交给 `finalizeContent`（同 `rememberResultLimit`、`rememberExecution`），`finalizeContent` 保持同步、不抛。

```ts
/** One image position after settling: shown, or the reason it is not. */
export type SettledImage = { ref: ImageAttachmentRef } | { reason: string }
export function rememberImages(exec: object, images: readonly SettledImage[]): void

/** Settle the image items of one cell result, in order; images[i] belongs to the i-th image item.
 *  Without image items: returns [] and touches nothing. After every await: if signal.aborted, stop and
 *  return null. Any other failure becomes a reason, never a throw. */
async function settleImages(ctx, agent, signal, result: CellResult, files: ImageFiles = nodeFiles): Promise<SettledImage[] | null> {
  // 1. provider/model as cua's screenshotStore resolves them; llm.resolveModelInfo(provider, model, signal)
  //    attachments or llm service missing, provider/model undefined, resolveModelInfo rejects -> every position: UNKNOWN_REASON
  //    inputModalities lacks 'image'                                                        -> every position: MODEL_REASON
  // 2. limits = attachments.imageLimits
  //    per item: media type from the extension, and it must be in limits.mediaTypes -> else TYPE_REASON (not opened)
  //    more such candidates than limits.maxImagesPerMessage -> all of them: 'TOO_MANY_IMAGES' (none opened:
  //      counted first, so the host never holds more open files than one batch may carry)
  //    open O_RDONLY|O_NONBLOCK, fstat: not a regular file -> READ_REASON; size > limits.maxImageBytes -> 'IMAGE_TOO_LARGE' (not read)
  //    sum of the remaining sizes > limits.maxMessageImageBytes -> all of them: 'IMAGES_TOO_LARGE' (none read)
  //    read at most the fstat size; a failed read, or a file that ended before that size -> READ_REASON
  // 3. attachments.saveImages(the read ones, in order, name = the file's base name)
  //    ok -> refs in order
  //    attachments.isAttachmentError(error) -> every one of them: error.code
  //    any other error                      -> every one of them: STORE_REASON
}
```

`settleImages` 返回 `null`（结算途中被打断）时，`execute` 不抛出（和 `cua` 不同：我们的 `finalizeContent` 把出错的调用一律换成固定的失败文字），而是返回 `{ outputs: <原结果里的文字项>, outcome: { kind: 'interrupted' } }`，原结果有 `unshown` 就带上；不调 `rememberImages`。`runtime-manager` 里宿主一侧碰到中断的三处已经是这个约定。

`files` 是打开图片文件的方式，只为测试能数打开和读取的次数（AC-2）；产品里只有默认值：

```ts
export interface ImageFiles { open(path: string): Promise<OpenImage> }
export interface OpenImage {
  stat(): Promise<{ isFile: boolean, size: number }>
  read(buffer: Uint8Array, offset: number, length: number, position: number): Promise<number>   // 0 = end of file
  close(): Promise<void>
}
```

原因文字（英文，不变量 6）；全大写的是附件存储自己的稳定错误码，原样使用：

```
[image not shown: <absolute path>: <reason>]
MODEL_REASON   = 'the current model does not accept images'
UNKNOWN_REASON = 'could not determine whether the current model accepts images'
TYPE_REASON    = 'not an accepted image file name (png, jpeg, webp, gif)'
READ_REASON    = 'the file could not be read as a regular file'
STORE_REASON   = 'the image could not be stored'
```

内容块的排法（`renderCellResult`）：

```ts
export type ContentBlockLike = { type: 'text', text: string } | { type: 'image', attachment: ImageAttachmentRef }
```

- 先把每个图片项换成它的结果：给得出来的是图片，给不出来的换成 R8 那一行、当作一个文字项。
- 文字项按现在 `assemble` 的规则处理，一个字不改：traceback（`model_error`）或固定的首行在最前，各文字项用换行连接，总量超过上限就在上限处截断并加截断说明，之后的文字项丢弃；`UNSHOWN_TEXT` 仍是最后一行。
- 图片把这段文字按它原来所在的位置切开：图片之前的文字是一个 `text` 块，图片是一个 `image` 块，依此类推。截断点之后的图片仍然给出，排在带截断说明的那个文字块之后；`UNSHOWN_TEXT` 放在最后一个块（它前面是图片时单独成一个文字块）。
- 没有图片项时只有一个 `text` 块，和现在相同。
- 不带输出项的 outcome（`busy`、`no_selection` 等）不结算；`internal_error` 身份对不上、走兜底文字时，已经存下的图片不显示，接受。

例子：`show("a")`、图 1、`show("b")`、图 2、然后抛异常，结果是：

```
text  "<traceback>\na"
image 1
text  "b"
image 2
```

同样的 cell，文字上限落在 `a` 中间时：

```
text  "<traceback>\n<a 的前一部分>\n[truncated by execute_code: ...]"
image 1
image 2
```

## 前端

`execute-code-view` 现在只把 `text` 块连成一段。改为按块顺序渲染：文字照旧，`image` 块显示缩略图（限高），点击看原图。图片字节怎么取、用哪个现成组件，照抄 DSH 对话里显示用户消息图片的做法；实现方到 DSH 前端源码里核对后写，不自己造取图接口。

核对结果（rc.5）：DSH 给每个工具行视图的 props 里有 `loadImage`（网关授权的取图函数，`ImageAttachmentRef → Promise<url>`，带可选的 `peek`），我们用它取图；原图用 `@deepseek-ai/dsh-client-ui-primitives` 的 `ImageLightbox`。缩略图是我们自己的一个小组件（限高 160px 的 `img`，加载中和加载失败各一行文字）。DSH 的 `tool.call.images` slot 不能用：一个 slot 只能有一个声明它的条目，`read_image` 的工具行已经声明了，我们再声明会让整个前端插件加载失败（真实浏览器里测到）。

## system prompt

SDK 那一段加 `IMAGE_TO_LLM_DOC`。

## 不变量改字

第 1 条，在「内容只有三类」处：内容有四类，第四类是出口函数 `image_to_llm` 给出的图片。图片不经 runtime 传字节，由宿主读文件后交给 DSH 的附件存储；张数和大小以附件存储的限制为上限，超出的整批拒绝、宿主不读文件；给不出来的图片是一行文字，和出口函数的文字一样计入总量上限。（拒绝测试：一个 cell 里比附件存储一批的张数上限多一张，工具结果里没有 `image` 块，附件存储里没有新对象，宿主没有读任何一个文件；一个 cell 里调很多次、让「给不出来」的行的总量超过结果上限时，结果被截断并带截断说明。）

第 5 条不改（理由见 spec「假设」）。

## 先验证

1. 日常环境实际用的模型声明了图片输入；真实请求里带一张截图，它能说出截图里的文字。
2. 本插件的 `execute_code` 结果里带 `image` 块时，DSH 照常收下、写进会话日志、发给模型；`ctx.get('attachments')` 和 `ctx.get('llm')` 在 `watt-code` profile 里拿得到。
3. 直接调 `saveImages` 传字节时，单张大小、像素、「内容不是它声明的类型」这些校验都生效，失败时抛的错误能被 `isAttachmentError` 认出并带错误码；记下「`.png` 的内容不是图片」时的错误码。
4. 换出：带图片的 cycle 被换出时不出错；水位用的 token 数有没有把图片算进去（没算就报告，由 owner 决定要不要管）；不变量 3 的重建比较在带图片的会话上仍逐字节相同；DSH 自己的 `image/offload` 事件落在我们的工具结果上时，换出的账本不乱。
5. 找回（被换出的内容当文件读回）碰到 `image` 块时写的是 `[image]`，不抛错。
6. 前端：DSH 有没有现成的方式在插件的工具行视图里显示一个 `ImageAttachmentRef`。没有的话报告工作量，由 owner 决定 R10 做不做。
7. `execute` 在结算途中因中断抛出时，DSH 把这次工具调用记成中断，会话能继续。
8. 一个 cell 给出两张图时，抓发给模型的请求：每张图旁边有 DSH 加的那行标识文字，里面是我们传的文件名（`requestImageHandleText`）。没有的话：`IMAGE_TO_LLM_DOC` 里「the file name is shown next to the image」那半句换成「say what each image is with show_to_llm before it」，并报告。
9. 让一张图因超出图片预算被 DSH 省略：占位文字里有没有路径，那个路径在 runtime 里读不读得到。读不到不影响功能（模型用原路径再调一次），只把结果记下来。

## 明确不做

- runtime 不读、不传图片字节；不在 cell 运行中途联系宿主。
- 不调 `attachments.readImageRequest`（那是 `cua` 为坐标换算做的）。
- 不为图片加任何设置项；不把附件存储的默认数字写进我们的代码或不变量。
