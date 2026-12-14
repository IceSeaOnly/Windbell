# 风铃 · Windbell

**简体中文** · [English](README.en.md)　[安装](#安装) · [隐私与数据](#隐私与数据) · [处理误拦](#处理误拦) · [开发与测试](#开发与测试)

风铃是一款面向 macOS 的 Chrome 隐私扩展。它在浏览器里拦截已知广告和追踪请求，也能借助可选的 AI 学习，逐站识别自建的行为统计、会话回放和诊断上报接口。

**已知规则立即生效，云端学习默认关闭。** 开启学习后，新接口先完成请求。风铃在后台分析脱敏特征，自动应用判定结果。后续命中由 Chrome 本地处理，网页无需等待模型。

![风铃桌面看板与 Chrome 弹窗。左侧为过去一小时的拦截趋势，右侧为当前页面近两分钟的拦截数和暂停入口。](docs/images/overview.png)

*截图来自隔离测试环境，站点、请求和统计均使用合成数据。*

## 安装

需要 **macOS 13+、Google Chrome 145+、Python 3.10+** 和可用的 Swift 编译工具链。已在 Apple Silicon 上测试。首次构建需要 Xcode 命令行工具和网络连接。

1. 在终端运行以下命令。安装脚本会编译桌面应用、创建独立 Python 环境，并为当前用户注册 Chrome 本地消息主机。

   ```bash
   git clone https://github.com/IceSeaOnly/Windbell.git
   cd Windbell
   bash ./安装.command
   ```

2. 在 Chrome 打开 `chrome://extensions`，开启「开发者模式」，点击「加载已解压的扩展程序」。选择安装完成后 Finder 标出的目录。也可以在文件选择框里按 `⌘⇧G`，粘贴以下路径。

   ```text
   ~/Library/Application Support/TraceQuiet/app/extension
   ```

3. 固定风铃图标，在一个普通网页上打开弹窗。看到 **「本地服务已连接」** 即表示扩展能访问本地服务。此时 16 条预置规则已经生效。

关掉桌面窗口后，点 macOS 菜单栏的风铃图标即可重新打开。退出桌面程序后，Chrome 仍会执行规则，并按需启动本地服务。

### 开启 AI 学习（可选）

1. 在本机登录环境中配置 `OPENAI_API_KEY`。已有配置可以直接复用。用下方命令检查风铃的登录环境能否读到密钥，输出仅包含检测结果。

   ```bash
   /bin/zsh -lc 'if [[ -n "$OPENAI_API_KEY" ]]; then echo OK; else echo MISSING; fi'
   ```

2. 在「模型设置」中点击 **「用合成样本验证连接」**。收到决策结果后，开启 **「自主学习与异常诊断」**。自测、分类和诊断都会使用你自己的 OpenAI API 账户，可能产生费用。
3. 按需开启「向模型提供脱敏接口上下文」。此选项会增加发往模型的字段，具体范围见[隐私与数据](#隐私与数据)。

<details>
<summary>查看模型设置和 15 天缓存选项</summary>

<p align="center"><img src="docs/images/settings.png" width="610" alt="模型设置。自主学习已开启，额外接口上下文已关闭，新决策有效期为 15 天。"></p>

</details>

## 风铃如何做决定

同一个笔记页面里，自动保存和鼠标轨迹上报都可能频繁返回 `204`。风铃用频率和响应大小挑选样本，再让模型综合判断用途。下图中的 `/telemetry/ui` 被拦截，`/auto/save` 则保留。

<p align="center"><img src="docs/images/learning.png" width="720" alt="学习记录。笔记网站的行为统计被拦截，自动保存被保留，商品列表因响应较大而筛除，证据不足的请求继续观察。"></p>

1. **浏览器先执行规则。** 预置规则和已学会的规则由 Chrome Manifest V3 的 `declarativeNetRequest` 执行。未知请求在成功返回后进入观察，首次上报可能已经送达。
2. **本地筛选与合并。** 扩展合并同一站点、目标来源、路径、方法和资源类型的样本。`204` 或已知不超过 128 字节的响应计入小响应。观测到超过 4 KiB 的响应时，风铃会筛除该候选。单个短响应不足以认定追踪。
3. **后台分类。** 开启云端学习后，Python 主机每批提交最多 12 个候选。OpenAI Decisions API 的 `gpt-6-luna` 返回用途，本地代码据此生成精确路径规则、保留业务请求或继续观察。[分类实现](host/model.py) · [规则生成](extension/features.js)
4. **复用决定。** 拦截、保留、观察和大响应筛除默认缓存 **15 天**，新决定可设为 1–365 天。到期的拦截规则在下次命中时复评，复评期间继续生效。其他结果到期后从下次成功响应重新采样。

规则覆盖同一匹配范围内的所有查询串和请求正文变体。如果多个业务动作共用一条路径，可能发生误拦。动态路径、加密载荷和 WebSocket 消息也会限制识别效果。

## 隐私与数据

| 使用方式 | 本机处理 | 发往 OpenAI |
| --- | --- | --- |
| 默认模式 | 执行规则，记录候选特征和拦截事件 | 自动学习关闭。手动连接自测只提交内置的合成样本 |
| 开启自主学习 | 计算请求特征、归并样本、缓存决定 | 样本编号、同主机标记、方法、资源类型、大小类别、次数、固定词表中的字段类别及同接收端统计 |
| 再开启接口上下文 | 对主机名、路径片段和字段名做格式过滤 | 额外提供接收端主机、脱敏路径模板、字段名及小型 JSON 的掩码结构 |
| 点击「此页面不正常」 | 汇总当前页近期命中，统计可见控件、加载和错误提示 | 诊断开启且有候选时发送规则编号、来源类别、命中次数、时间间隔、限定词表中的提示词和页面结构计数 |

扩展在浏览器内提取查询参数名和可解析请求体中的字段名。对可读取的小型 Fetch / XHR JSON 响应，标量值统一替换为 `"*"`，数组最多保留一个元素的结构。下面是这样的结构示例。

```json
{"saved": "*", "items": [{"id": "*", "title": "*"}]}
```

云端输入排除 Cookie、认证头、查询参数值、原始请求与响应正文、页面正文和截图。**主机名、路径和字段名本身仍可能透露业务信息**，请按需开启额外上下文。[脱敏实现](host/store.py) · [模型接口](https://developers.openai.com/api/docs/guides/decisions)

- 扩展需要 HTTP 和 HTTPS 站点访问权限来观察请求、提取响应结构和执行规则。诊断时才统计页面结构。无痕模式已禁用。[权限清单](extension/manifest.json)
- Chrome 通过 Native Messaging 按需启动 Python 进程。Chrome 存储规则、例外和待发送批次，站点、接口路径、命中记录和决策回执保存在本机 SQLite 中。
- 数据目录为 `~/Library/Application Support/TraceQuiet`。本地最多保留 6,000 个接口模式、2,000 条聚合事件和 300 条决策调用，趋势保留约 8 天。提交问题时请使用虚构域名和合成样本，避免上传历史数据库、HAR 或密钥。

## 处理误拦

<p align="center"><img src="docs/images/popup-dark.png" width="336" alt="深色弹窗。可以报告页面异常、只暂停当前页面，或暂停整个网站。"></p>

| 需要做什么 | 在弹窗里操作 |
| --- | --- |
| 让风铃排查 | 点 **「此页面不正常」**，再重试原操作。开启诊断后，风铃最多选出 3 条候选，逐条在当前标签页试放行。请求送达且加载或错误提示减少时，保存站点例外。也可点击「页面已恢复」确认 |
| 临时恢复当前页 | 点 **「在此页面暂停」**。刷新同一 URL 仍有效，切换地址或关闭标签页后恢复 |
| 为网站保留例外 | 点 **「在此网站暂停」**，覆盖当前主机及其子域名。再次点击即可恢复 |
| 查找具体请求 | 点 **「桌面记录」→「最近拦截」**，按网站、页面或接口筛选最近 100 条聚合记录 |

暂停操作控制拦截。要停止观察，请在 Chrome 扩展页停用风铃。诊断期间由网页或用户重试原操作，风铃不会自动重放写请求。

<details>
<summary>查看最近拦截和规则编号</summary>

<p align="center"><img src="docs/images/recent.png" width="720" alt="最近拦截列表，显示站点、页面、请求目标、命中次数和规则编号。"></p>

</details>

## 开发与测试

| 目录 | 内容 |
| --- | --- |
| [extension/](extension/) | Chrome 扩展、16 条预置规则、脱敏采样、弹窗和误拦恢复 |
| [host/](host/) | Python 本地消息主机、SQLite、决策模型和重试队列 |
| [desktop/](desktop/) | SwiftUI 与 AppKit 菜单栏客户端、看板和构建脚本 |
| [tests/](tests/) | 离线单元测试与隔离的浏览器端到端测试 |

离线测试使用 Python 标准库。若只想重建桌面应用，运行 `bash desktop/build.sh`。

```bash
python3 -m unittest discover -s tests -v
```

<details>
<summary>运行 Chrome for Testing 端到端测试（会调用真实模型）</summary>

准备 Chrome for Testing 145+，将下方路径换成本机的可执行文件路径。测试会创建临时浏览器配置、SQLite 数据库和回环测试站点，使用合成请求验证埋点拦截、自动保存、暂停恢复、误拦诊断和离线规则。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt websocket-client
.venv/bin/python tests/browser_smoke.py --browser "/path/to/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
```

</details>

### 更新、排障与卸载

- **更新**　在工程目录运行 `git pull --ff-only` 和 `bash ./安装.command`，再到 `chrome://extensions` 重新加载风铃。若桌面程序正在运行，从菜单栏退出后重新打开。
- **本地服务未就绪**　核对加载的扩展目录和注册文件 `~/Library/Application Support/Google/Chrome/NativeMessagingHosts/local.tracequiet.host.json`。清单中的 `key` 是固定扩展 ID 使用的公开密钥，安装器会据此注册允许的扩展来源。[Chrome 文档](https://developer.chrome.com/docs/extensions/reference/manifest/key)
- **云端学习暂缓**　在「模型决策」中查看调用结果和重试原因。服务恢复前，已有规则继续工作。
- **卸载**　在 Chrome 中移除风铃，退出菜单栏程序，再移除上述注册文件。如需清除本地历史和设置，删除 `~/Library/Application Support/TraceQuiet`。

## 许可证

代码采用 [MIT 许可证](LICENSE)。界面图标来自 [Phosphor Icons](extension/art/Phosphor-LICENSE.txt)。[风铃主图](desktop/Brand/chime-master.png) 使用 OpenAI 图像生成工具制作，各尺寸图标由 [Icons.swift](desktop/Brand/Icons.swift) 构建。
