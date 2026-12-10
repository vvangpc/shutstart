# ShutStart

ShutStart 是一个 Windows x64 开机启动管理器。登录后在同一窗口选择要关闭和启动的软件，再一次执行。Rust 版本使用 Slint 和 Windows API，沿用 v1.5.0 的配置、快捷方式和安装位置。

## 安装与使用

运行 `ShutStart-Setup.exe`，或直接运行 `ShutStart.exe`。首次启动会进入设置页。安装器默认将程序放在 `%LOCALAPPDATA%\Programs\ShutStart`。从开始菜单选择「ShutStart 设置」，或传入 `--settings` 可直接进入设置。重复启动会唤醒已有窗口。

- **关闭项**按进程名匹配，支持一个软件对应多个进程名，忽略大小写和末尾的 `.exe`。主窗口每两秒重扫一次，保留手动勾选。执行时处理选定进程及其子进程。同一登录用户、同一交互会话内的普通应用会先批量挂起再关闭，未能关闭的线程会恢复。结束后再次扫描并逐项显示结果。受保护的进程或权限不足的操作会报告失败。
- **启动项**按配置顺序执行，可填写程序、快捷方式或脚本，支持环境变量、命令行参数和工作目录。勾选「管理员」会请求提权。主程序以管理员身份运行时，其他启动项由普通权限的桌面资源管理器打开。目标程序若要求提权，Windows 会按本机的 UAC 策略处理。
- **倒计时**可设为 30 至 600 秒，到时自动取消或执行。自动执行从首次检测完成后开始计时，检测失败会暂停并重试。改变勾选会重新计时，打开设置会暂停计时。执行结果全部成功时停留 3 秒，有异常时停留 8 秒。
- **设置**可以新增、编辑、删除和排序项目，也能从正在运行的进程中选择名称。保存后会刷新主窗口。Windows 自启设置变更失败时，软件清单和倒计时仍会保存。
- **本机启动项**列出注册表 Run、RunOnce 和用户及公共启动文件夹。支持搜索、显示或隐藏服务类条目、复制命令和打开文件位置。开关立即生效，通过 StartupApproved 保留原条目。RunOnce 只读，机器级条目需要管理员权限。
- **自身开机自启**可选择当前用户的 Run 注册项或管理员登录任务。创建、删除管理员任务时，Windows 会按当前权限要求确认。单个软件的启动确认由 Windows 控制。

## 配置与升级

配置和日志位于 `%APPDATA%\ShutStart`。程序可读取 v1 至 v5 配置，保存时采用临时文件替换。损坏的配置会备份为 `config.corrupt-*.json`，访问冲突时保留原文件。升级安装保留相同的安装器标识、`ShutStart.exe` 和计划任务名称。

卸载会保留用户配置。若管理员登录任务因卸载权限不足而保留，可在任务计划程序中删除 `\ShutStart\ShutStart Logon`。

## 开发与构建

在 Windows x64 安装稳定版 Rust 和相应的原生编译工具链。CI 使用 MSVC 和 Inno Setup 6。Cargo 的依赖版本记录在 `Cargo.lock`。

```powershell
cargo test --locked
cargo run --locked -- --settings
cargo build --release --locked
ISCC.exe installer\setup.iss
```

应用输出到 `target\release\ShutStart.exe`，安装包输出到 `dist\ShutStart-Setup.exe`。图标位于 `assets`，Slint 界面位于 `ui`，控制器和 Windows 操作位于 `src`。

GitHub Actions 的 **Build Installer** 工作流支持手动构建。发版时更新 `Cargo.toml` 的版本、锁文件及 `CHANGELOG.md`，再推送对应的版本标签。工作流会验证版本、运行测试、编译程序和安装器，并从更新日志提取发布说明。

[下载已发布的安装包](https://github.com/vvangpc/shutstart/releases)

[![Made with Slint](https://raw.githubusercontent.com/slint-ui/slint/master/logo/MadeWithSlint-logo-whitebg.png)](https://slint.dev/)
