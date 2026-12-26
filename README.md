# Forever 钓鱼助手（中文）

[![CI](https://github.com/hellomrli/forever-fishing-zh/actions/workflows/ci.yml/badge.svg)](https://github.com/hellomrli/forever-fishing-zh/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/hellomrli/forever-fishing-zh)](https://github.com/hellomrli/forever-fishing-zh/releases/latest)

面向 **World of Warcraft: Forever** 的中文桌面钓鱼工具。参考 [rsamf/wow-fishing-forever](https://github.com/rsamf/wow-fishing-forever)，通过金色齿轮识别和咬钩声音控制抛竿、起杆，提供中文界面、全局快捷键、手动识别范围、校准与音频诊断。

> **免责声明：使用自动钓鱼工具有封号风险。** 自动钓鱼和模拟按键可能违反游戏服务条款或所在服务器的规则，导致暂时停权或永久封号。请先核对规则，仅在明确允许的环境中使用。本项目不保证账号安全；因使用本软件造成的账号处罚、虚拟物品损失及其他后果，由使用者自行承担。

当前版本为 **Python v1.2.0 / Rust 2.0.0-alpha.7**：金色齿轮不存在就抛竿，存在就等待；听到咬钩声音立即按拾取键起杆，**0.5 秒完成拾取后接着抛竿**；默认 **30 秒没有咬钩声音就重新抛竿**。规则和旧配置兼容见 [简化钓鱼设计](docs/简化钓鱼设计.md)。

通过屏幕图像、声音和模拟按键工作；无需 GPU。Windows 发布包包含 Python 运行环境，下载后直接运行。

项目还提供 Rust 原生预览版，使用 egui 中文界面和原生 Windows 截图、按键及 WASAPI 音频接口。可执行程序内置中文字体、图标和音频素材，运行时无需 Python。构建与使用方法见 [Rust 使用说明](docs/Rust使用说明.md)。

本版同步上游 v1.5.0 中适用于 Windows 的功能与诊断改进：双端支持任意数量的鱼饵与食物定时按键（兼容自动迁移旧补饵配置）、中英文鱼饵宏速查、钓鱼页“跳过鱼饵与食物”临时开关、设置页未保存高亮、齿轮识别拒绝原因与慢扫描提示、统一日志时间戳，以及默认关闭的 Windows 实验性后台钓鱼模式。见 [Python 发布说明](docs/releases/v1.2.0.md)与 [Rust 发布说明](docs/releases/rust-v2.0.0-alpha.7.md)。

## 下载与使用

- **[下载 Windows 中文界面 EXE（v1.2.0）](https://github.com/hellomrli/forever-fishing-zh/releases/download/v1.2.0/ForeverFishing.exe)**
- [完整发布页](https://github.com/hellomrli/forever-fishing-zh/releases/latest)：GUI、可选命令行版、便携 ZIP、SHA256 校验值。
- [Windows 使用说明](docs/Windows使用说明.md)

支持 Windows 10 / 11 **64 位**。游戏进程音频在启动或试听时实际检测；不支持时，默认回退到系统回环，并显示真实声音来源。进程回环 API 要求 Windows Build 20348+；常见 Windows 10 客户端可使用系统回环。

1. 下载并打开 `ForeverFishing.exe`，在“钓鱼”页选择游戏客户端。
2. 游戏内绑定抛竿键和“与目标互动”键，开启自动拾取，站到水边。
3. 执行 `/console SoftTargetIconGameObject 1`，让浮漂显示金色齿轮。
4. 在“设置”页保存对应按键；在“校准与诊断”页试听并确认声音来源。
5. 点击“开始钓鱼”后切回游戏。默认 **F8 暂停 / 继续，F9 停止**；切出游戏也会自动暂停。

**想先验证识别范围？** 在“校准与诊断 → 截图并框选水面”中圈出自己的浮漂落点并保存。准备一张能看到齿轮的**完整游戏窗口** PNG，不要只裁出水面。在 Python 便携包目录运行 `./ForeverFishing-CLI.exe calibrate "水面.png"` 可以离线查看选区内的识别坐标；确认正确后，在命令末尾加 `--save` 保存校准。这两步都不会发送游戏按键。详见 [Windows 使用说明](docs/Windows使用说明.md)和 [Rust 使用说明](docs/Rust使用说明.md)。

开始或恢复时会先检查金色齿轮，已存在就继续等待。实际抛竿后保留 1.5 秒落水等待；起杆前的图标丢失使用 1 秒防抖。声音识别命中后直接起杆，0.5 秒完成拾取后继续抛竿，不再等待残留齿轮或叠加随机间隔；下一竿仍有独立的 30 秒无声音重抛期限。详见 [v1.1.1 修复说明](docs/releases/v1.1.1.md)。

工具依赖客户端提供交互图标、对应互动键和自动拾取功能。第一次抛竿会自动测量图标；识别不稳定时，可手动校准或框选自己的水面区域。收杆确认是拾取期间两次观察到齿轮消失后的**估计计数**，不代表已核实鱼进入背包，也不会阻止继续抛竿。

v1.0.1 进一步完善了暂停、音频任务切换和录音分析：补饵被打断后会在恢复时重新使用；切换试听、录音或开始钓鱼时等待旧设备释放并自动继续，等待期间仍可停止；录音分析分批执行，支持取消。详见 [v1.0.1 完善记录](docs/修复与验证.md#v101-完善)。

## 中文界面

下图来自 Windows 原生构建的 Python v1.1.1 EXE 界面自检。

![Python v1.1.1 中文界面](docs/images/windows-v1.1.1-main.png)

| 页面 | 功能 |
| --- | --- |
| 钓鱼 | 多客户端选择、开始 / 暂停 / 停止、跳过鱼饵与食物开关、当前步骤、计数、实际音频来源、齿轮预览、咬钩声音得分和带时间戳日志 |
| 设置 | 游戏按键、多定时按键（鱼饵与食物独立计时 + 中英文鱼饵宏速查）、Windows 后台钓鱼开关、未保存提醒、时限、退出宏、全局快捷键、齿轮匹配阈值 |
| 校准与诊断 | 命令和宏复制、设备刷新、试听、录音验证、阈值建议、图标校准（含拒绝原因诊断）、水面框选、任务取消、环境诊断、日志导出 |

设置和诊断页支持滚动，在 900×640 最小窗口下仍可访问底部按钮。按钮、状态、说明和常见错误采用中文；设备名称保留系统提供的名称。

## 修复和验证

- [上游项目评审](docs/上游项目评审.md)：改版前的问题与证据。
- [修复与验证记录](docs/修复与验证.md)：R01–R10 的对应改动、回归覆盖和验证边界。
- [持续优化记录](docs/持续优化.md)：对照上游 v1.3.0 后的识别与音频改进、Rust / Python 行为对齐，以及每日上游变更检查。
- [简化钓鱼设计](docs/简化钓鱼设计.md)：本版动作规则、30 秒兜底、旧配置兼容与验证范围。
- [Windows 发布构建](https://github.com/hellomrli/forever-fishing-zh/actions/workflows/release.yml) 与 [Rust 原生构建](https://github.com/hellomrli/forever-fishing-zh/actions/workflows/rust.yml)：按标签查看生成 EXE 的自检；发布页提供源码提交和 SHA256 校验值。
- CI 在 Linux 与 Windows 运行离线回归测试，并打开真实 Tk 界面测试 100%、125%、150% 字体缩放。
- Windows 构建后会运行**生成的 EXE**，检查中文页面、配置、图片路径、全局快捷键、原生窗口移动 / 缩放 / 最小化恢复及截图。

自动化验证不包含真实 Forever 客户端中的钓鱼联调；不同客户端、UI 皮肤和水面效果可能需要调整校准和阈值。

## 从源码运行

需要 Python 3.12+ 和 [uv](https://docs.astral.sh/uv/)。

```bash
uv sync --locked --group dev
uv run foreverfish gui
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

Windows 原生打包：

```powershell
uv run pyinstaller --clean --noconfirm packaging/wowfish.spec
.\dist\ForeverFishing.exe --smoke-test checks/gui.json
```

输出为 `dist/ForeverFishing.exe` 和 `dist/ForeverFishing-CLI.exe`。EXE 必须在 Windows 上构建；Linux 开发环境的自检可用 `xvfb-run -a` 提供虚拟显示。

配置使用 UTF-8 TOML，存放在系统用户配置目录的 `ForeverFishing` 文件夹中。“设置”页显示完整路径；也可执行 `foreverfish config --path`。设置环境变量 `FOREVERFISH_HOME` 可统一指定配置、缓存与日志目录；兼容旧的 `WOWFISH_HOME`。

命令行还支持 `run`、`listen`、`watch`、`calibrate`、`verify-bite` 和 `doctor`，运行 `foreverfish --help` 查看中文帮助。

## Rust 原生预览版

Rust 2.0.0-alpha.7 Windows 预览包：[下载 GUI EXE](https://github.com/hellomrli/forever-fishing-zh/releases/download/rust-v2.0.0-alpha.7/ForeverFishing-Rust.exe) · [下载便携 ZIP](https://github.com/hellomrli/forever-fishing-zh/releases/download/rust-v2.0.0-alpha.7/ForeverFishing-Rust-v2.0.0-alpha.7-Windows-x64.zip) · [Rust 发布页](https://github.com/hellomrli/forever-fishing-zh/releases/tag/rust-v2.0.0-alpha.7)。

便携包不需要安装 Rust。从源码构建时，rustup 会选用[项目指定的稳定版](rust-toolchain.toml)，源码仍支持 Rust 1.88+。Windows 10 / 11 64 位支持游戏窗口、截图、按键、全局快捷键及音频捕获；Linux 支持开发、中文界面和离线图像 / WAV 分析。

```bash
cargo build --workspace --release --locked
cargo run --locked --bin ForeverFishing-Rust
cargo test --workspace --locked
cargo fmt --all -- --check
cargo clippy --workspace --all-targets --locked -- -D warnings
```

Windows 生成 `target/release/ForeverFishing-Rust.exe` 和 `ForeverFishing-Rust-CLI.exe`。执行 `./scripts/rust/package.ps1` 可生成便携 ZIP、许可证、构建信息和 SHA256 校验文件。Rust 版沿用现有 UTF-8 TOML 配置；也可用 `FOREVERFISH_HOME` 为预览版指定单独的数据目录。

下图来自 Windows 原生构建的 Rust 2.0.0-alpha.4 EXE 界面自检，使用内置 Regular 中文字体：

![Rust 2.0.0-alpha.4 中文界面](docs/images/rust-windows-alpha.4-main.png)

[Rust Native 工作流](.github/workflows/rust.yml)在 Linux / Windows 运行回归和数值对照测试，Windows 原生构建后执行生成 EXE 的界面自检，再生成预览包。自检覆盖 900×640 窗口、100% / 125% / 150% 字体缩放、设置与诊断页底部按钮。详见 [Rust 完善与验证记录](docs/Rust修复与验证.md)和 [2.0.0-alpha.7 发布说明](docs/releases/rust-v2.0.0-alpha.7.md)。

## 来源与许可

源代码采用 MIT 许可证，保留原作者 Richard Franklin 的版权声明。参考基线是上游提交 `7e37aca73e018077087fe8bf34c05fd012babda4`。本项目独立维护，详见 [第三方说明](THIRD_PARTY_NOTICES.md) 和 [贡献指南](CONTRIBUTING.md)。
