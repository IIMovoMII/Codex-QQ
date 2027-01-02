# Windows 桌面应用

Tauri 2 原生宿主、Svelte 5 界面、随包 Python 与固定 QQ 网关。原生版不需要 Node、Python 开发环境或浏览器开发服务器。所有密钥、QQ 绑定与运行数据留在本机。

首次安装请使用[中文桌面安装器](../docs/install.md#中文桌面安装器)。已安装的用户请从[设置中更新](../docs/install.md#更新桌面应用)。

## 开发

在 Windows 安装 Node.js 24、Python 3.13、Rust GNU 与 MinGW UCRT GCC，使用系统 Edge / WebView2。`npm ci` 安装固定前端依赖，`npm run check`、`npm test`、`npm run build` 验证界面；测试不下载 Chrome。Rust 使用 `src-tauri/rust-toolchain.toml` 与 Cargo.lock。

从仓库根运行 `tools/build_desktop.ps1 -NoBundle` 检查 release 原生构建，完整安装包构建省略该参数。构建校验随包 Python 和固定网关并收集许可证。中文 NSIS 为当前用户安装，WebView2 缺失时由微软安装器处理。

签名使用 `TAURI_SIGNING_PRIVATE_KEY` 或当前 Windows 用户的加密签名材料。构建机依次读取 `%LOCALAPPDATA%\CodexQQSigning\desktop.dpapi` 与 `%APPDATA%\CodexQQSigning\desktop.dpapi`，核对发布公钥后使用。后者可在同一 Windows 用户下恢复本机签名材料。私钥和口令留在构建机。

## 验收和发行

界面、QQ 实际往返、安装回退、干净 Windows、原生 DPI 与真实登录自启分别保留验收证据。`--test-profile <绝对目录>` 隔离应用与 Codex 数据，仅用于验收；该参数错误时退出，不回退使用真实数据。`--health-check` 只验证安装资源，不证明 QQ 已连接。

原生更新只接受固定公钥签名且版本与签名绑定的应用安装包，拒绝降级；网关标签与应用 `app-v…` 标签分开。安装前检查消息队列、正在处理的 QQ 回复、待发通知及配置事务。Codex 任务可继续运行。程序回退保留最新运行数据。更新页把等待原因放在操作旁，显示本次下载和程序备份的占用。仅本次等待可取消，重新检查更新会取消当前等待。安装成功后自动整理已确认归属的旧文件，保护最新回退副本。详见[回退和测试边界](../docs/development.md#桌面更新与回退)。

窗口关闭进入托盘，“退出助手”才关闭所属服务。

`tools/package_desktop_release.py` 从实测安装包生成更新清单、校验值、许可证和中文说明。`tools/publish_desktop_release.py` 支持带 G1–G6 验收记录的完整发行。发布后回下载核对文件并验签，再将发行资产 `latest.json` 同步到 `update-channel-v2.json`。保留旧签名渠道 `update-channel.json` 的原有内容。

发行说明和[安装指南](../docs/install.md#更新桌面应用)只写当前界面的升级步骤。旧版入口和签名差异集中在[更新排错](../docs/troubleshooting.md#应用内无法更新)。发版时同步核对首页、安装指南的下载链接和版本号，以及发布页与更新清单的说明。

源码清理后不重打已发布安装包；有运行代码变化就另发新版本。开发预览和 `src/preview/fixtures.ts` 继续用于 Edge 状态测试，原生模式禁止样例回退；源码安装兼容入口与桌面宿主复用 Python 服务。

桌面 CI 只检查源码与原生构建；没有人工和真机验收时不会自动制作或发布成品。源码提交中的更新公钥不是 Windows Authenticode 证书，两者独立。
