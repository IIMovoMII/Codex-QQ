<div align="center">

# Codex-QQ

### 在手机 QQ 收到 Codex 提醒，引用消息继续原对话。

Windows 助手在托盘监听 **Codex Desktop**。任务完成、出错或需要你决定时，它会发消息到指定 QQ 会话。

[![Windows](https://img.shields.io/badge/Windows-10%20%2F%2011-0078D4)](docs/install.md)
[![桌面应用](https://img.shields.io/badge/桌面应用-1.1.5-0078D4)](https://github.com/IIMovoMII/Codex-QQ/releases/tag/app-v1.1.5)
[![检查](https://github.com/IIMovoMII/Codex-QQ/actions/workflows/check.yml/badge.svg)](https://github.com/IIMovoMII/Codex-QQ/actions/workflows/check.yml)
[![配套网关](https://img.shields.io/github/v/release/IIMovoMII/Codex-QQ?filter=v%2A&label=配套网关)](https://github.com/IIMovoMII/Codex-QQ/releases)
[![MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

[桌面应用](#桌面应用) · [一句话安装](#一句话安装) · [操作手册](docs/usage.md) · [回复与动作对照](docs/reply-action-reference.md) · [常见问题](docs/troubleshooting.md) · [参与开发](docs/development.md)

</div>

---

## 不用守着电脑等它跑完

你让 Codex 检查一个项目，合上手机去做别的事。过一会儿，QQ 收到：

~~~text
✅ ［个人网站］【检查登录页面】Codex 任务已完成

登录问题已修复，相关测试通过。

你引用这条消息：
再检查一下手机上的显示效果
~~~

这条回复会发回**原来的 Codex 对话**，不用在手机上输入长长的对话编号。

> 上面是虚构的交互示例。实际提醒会保留引用定位信息；较长回复会截短，完整内容仍在电脑上。

## 能做什么

| 你想做的事 | 在 QQ 里怎么做 |
| --- | --- |
| 知道任务做完、报错或需要处理了 | 接收完成、错误、暂停、问题和审批提醒 |
| 接着安排工作 | 引用提醒或对话回执，直接发送正文或「继续」 |
| 让它停一下，或者改个方向 | 使用旧控制接口的 Codex 支持在 QQ 发送「暂停」或「引导」，新版 Codex 在电脑操作 |
| 在多个项目、聊天之间切换 | 发「项目」「对话」「搜索 关键词」，引用列表回复序号 |
| 查看待发送消息 | 引用目标发「队列」。删除或转为引导在新版 Codex 的电脑端操作 |
| 调整模型、思考档位与权限 | 引用发「设置」「模型」「思考档位」「权限」 |
| 从手机开个新任务 | 引用发「新建对话 标题」，选项目、写任务、确认后执行 |
| 管理当前聊天 | 改名、从最近完成位置分支、空闲时压缩上下文 |
| 在可信群里操作 | 默认关闭；逐个配置群与成员后，授权成员才能在该群控制 |

普通问题、命令和文件审批已接入对应卡片；**异步问题只提醒，回答仍在电脑上完成**。群聊需要单独配置精确的群与成员组合，群内回复对其他成员可见；独立任务提醒仍发到已配置的通知会话。详细操作与边界见[使用手册](docs/usage.md)。

## 为什么用它

- **控制的就是 Desktop。** 继续电脑上已有的上下文，窗口同步显示结果；不另起一个 Codex CLI Agent。
- **引用就是选目标。** 不记编号、不猜“最近聊天”；新提醒会带作用域引用标识。旧版只有线程号的回执仅在同一用户的私聊中兼容，群聊或作用域不明时请重新发送“对话”选择。没有可信引用，就不会误操作别的对话。
- **旧对话也能从手机打开。** Codex 运行着，引用对话列表选序号即可尝试载入；等「已打开并连接」再发任务，不用先在电脑点开聊天。
- **官方账号、第三方 API 都能用。** 沿用目标对话自己的模型、档位和权限，不接管你的账号切换。
- **不需要自己的服务器或公网端口。** 本机应用通过 CC Connect 连接 QQ 官方机器人；手机继续用熟悉的 QQ。
- **独立托盘应用。** 手动启动，可选 Windows 登录自启。退出 Codex 后助手仍在，退出助手也不会关闭 Codex。
- **独立桌面界面。** Tauri / WebView2、Svelte 与随包 Python、精简 QQ 网关；监听增量事件，不把全部历史反复扫一遍。
- **监控不调用模型。** 状态判断和指令路由不额外消耗模型额度；你安排的任务、引导或压缩照常使用 Codex 额度。

消息会经过 QQ 平台。本项目由社区开发，与 OpenAI、腾讯无隶属关系。

## 开始使用

### 桌面应用

**1.1.5** 支持[暂停和继续换绑](docs/usage.md#更换-qq-绑定)。发送结果不明时，在“概览 → 待核对”查看记录。较早的提醒也可筛选和翻页。升级时如果又有通知要发，助手会恢复监听，保留已下载的安装包。

安装包内置 Python 和配套网关，使用 Windows WebView2；日常运行无需 Node、开发服务器或单独安装 Python。

**已有安装**　打开“设置 → 更新”，点击“检查更新”。升级会保留绑定和设置。安装前的检查由当前运行的助手执行，新选项在升级后生效。[升级步骤](docs/install.md#更新桌面应用) · [更新遇到问题](docs/troubleshooting.md#应用内无法更新)

[下载 1.1.5 中文安装包](https://github.com/IIMovoMII/Codex-QQ/releases/download/app-v1.1.5/CodexQQ-Setup-1.1.5-windows-x64.exe) · [发行说明与校验文件](https://github.com/IIMovoMII/Codex-QQ/releases/tag/app-v1.1.5) · [安装指南](docs/install.md) · [桌面开发说明](desktop-app/README.md)

[浏览 1.1.5 源码](https://github.com/IIMovoMII/Codex-QQ/tree/app-v1.1.5) · [下载源码 ZIP](https://github.com/IIMovoMII/Codex-QQ/archive/refs/tags/app-v1.1.5.zip) · [MIT 许可](LICENSE) · [管理更新占用](docs/install.md#管理更新占用)

### 一句话安装

把这句话发给**能操作你本机文件和终端的 Codex、Claude 等智能体**：

~~~text
阅读 https://github.com/IIMovoMII/Codex-QQ ，按照智能体安装指南在我的电脑上部署 Codex-QQ。
~~~

智能体会按[安装指南](docs/agent-install.md)获取官方发行资产、核对 SHA-256 并运行中文桌面安装器。首次使用向导会说明创建机器人、查找 AppID/AppSecret 和加入本人测试 QQ 的步骤，再由你在本机填写凭据和绑定。没有本机操作能力的网页聊天可提供同样的步骤指导。

### 手动安装

1. 下载上方中文 EXE 安装包，按提示安装；无需 Git、Node.js 或额外安装 Python。
2. 从开始菜单打开“Codex QQ 助手”，按向导配置自己的机器人并通过本人 QQ 私聊绑定。AppSecret 只在本机填写。
3. 打开 Codex，在 QQ 发“帮助”“对话”，按引用回执发送任务并核对结果。

已有绑定和数据会保留。关闭窗口继续在托盘运行；“设置 → 通用”可开启登录自启，登录启动直接驻留托盘。详情见[首次安装](docs/install.md)。开发者或需要兼容原入口的用户仍可采用[源码安装](docs/install.md#源码安装)，迁移见[更新说明](docs/development.md#更新已有安装)。

### 第一次发任务

~~~text
发「对话」
  → 引用返回的列表，回复「1」
  → 引用选定回执，发送「检查一下登录页面」
~~~

每条消息都要引用目标对话。对话空闲时，普通正文会开始新一轮。任务仍在运行时，正文会加入 Codex 的待发送队列。收到队列编号后，可引用回执发「状态」查询进度。新版 Codex 的暂停、续接已暂停对话、即时引导和删除排队项请在电脑上操作。

### 手机里的帮助

发「帮助」看简短首页；需要时再看分类，不一次塞给你整本说明书：

~~~text
帮助 对话    查找、新建、改名、分支
帮助 任务    发送、继续、暂停、引导、排队
帮助 设置    模型、思考档位、权限、压缩
帮助 待办    问题和审批怎么处理
~~~

## 目前的边界

- 当前实现针对 **Windows 的本地 Codex 对话和 QQ 官方机器人**。首次绑定仍走私聊；群聊可在绑定完成后按“群 OpenID/成员 OpenID”逐条授权，默认不开放整群，也不是 ChatGPT 云端聊天控制器或飞书通道。
- Codex 未启动或连接失败时，新控制指令直接作废，不会在下次开机突然补执行。已经受理的任务、已有原生排队消息与结果通知分别处理。
- 可在已有项目或无项目下新建对话；暂不支持创建新项目。分支只支持最近完成位置，不能指定任意历史消息。
- 不提供历史消息编辑、归档恢复或排队消息编辑。QQ 只展示本机能核实的队列记录，提交结果未确认时请先检查电脑，避免重复执行。
- 使用 Desktop 的本地接口，**不绑定安装版本号，也不能保证未来所有版本都兼容**。某项接口不兼容时拒绝该操作，不冒险改历史。
- 项目来自个人连续使用，通知和多项控制有实机使用记录；问题/审批等部分路径仍主要由自动测试覆盖。不是跨设备全面验收或企业级可用性承诺。

QQ 的消息额度、频率和可见性受平台规则影响；“接口接受了”不等于手机一定弹窗。电脑要保持开机联网，锁屏可用，睡眠时不能继续工作。

## 隐私与权限

你允许的 QQ 身份可以指挥本机 Codex，能力取决于目标对话的权限。请只绑定自己的身份，保护好机器人密钥和 QQ 账号。

提醒可能包含对话标题、模型名称、回复摘要、问题或错误摘要；QQ 不是端到端加密的私人执行通道。源码仓库不包含作者的密钥、绑定、聊天历史或运行数据。详见[隐私与安全说明](SECURITY.md)。

## 开发与反馈

开发与排错先看[长期维护入口](MAINTENANCE.md)，快速定位源码、测试与当前功能边界。

以下命令可在本地运行 CI 中的核心流程测试。

~~~powershell
py -3 -X utf8 -m unittest discover -s tests -p "test_smoke.py" -v
~~~

发布前还要运行完整的 Python 回归测试。

~~~powershell
py -3 -X utf8 -m unittest discover -s tests -v
~~~

测试不需要真实 QQ 凭据，也不会向你的 Codex 提交任务。Windows 原生交互用隔离测试验证；手机实收与不同机器的兼容性仍需人工验收。

欢迎提交复现步骤、兼容性修复和功能改进。报告问题前请先[运行诊断](docs/troubleshooting.md)，**不要上传完整配置或聊天日志**。

## 致谢与许可

感谢 [CC Connect](https://github.com/chenhg5/cc-connect) 提供 QQ 官方通道和 ACP 基础。Codex-QQ 使用配套适配网关，在其上增加 Desktop 对话路由、状态提醒和本地控制。

本项目代码采用 [MIT License](LICENSE)；依赖及补丁来源见[第三方声明](THIRD_PARTY_NOTICES.md)。
