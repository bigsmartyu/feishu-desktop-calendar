# 飞书日程桌面浮窗

让今天的安排留在 Windows 桌面上。开会时它可以待在其他窗口后面，需要时也能置顶。切到月历，点一天就能看到那天的安排。

A Windows desktop widget for Feishu Calendar. Try it without an account using the offline demo.

[下载最新版](https://github.com/bigsmartyu/feishu-desktop-calendar/releases/latest) · [反馈问题](https://github.com/bigsmartyu/feishu-desktop-calendar/issues) · [搭配使用语音输入](https://github.com/bigsmartyu/windows-voice-input)

<p>
  <img src="docs/today.png" width="320" alt="演示模式下的今日清单">
  <img src="docs/month.png" width="320" alt="月历中的日期、圆点和当天日程">
</p>

上图均为虚构示例。橙点表示还有日程未完成，绿点表示当天全部完成。

## 先试用

1. 在 Windows 10 或 11 上安装 [Python 3.12 64 位](https://www.python.org/downloads/windows/)，保留安装程序中的 Python 启动器。
2. 下载并**解压**项目到可写文件夹。双击 `demo.cmd`。首次启动会联网安装所需组件，完成后请保留命令窗口。
3. 在示例清单中点圆圈、切换「今日 / 日历」、点右上角「＋」添加日程，或右键删除。演示模式不连接飞书，不读取登录信息，退出即清空。没看到浮窗时按 **Win + D** 查看桌面。

## 同步自己的飞书日历

本项目独立开发，需要你自己有权配置的飞书企业自建应用。组织可能要求管理员审批。

1. 进入[飞书开放平台](https://open.feishu.cn/app)，创建企业自建应用。在「凭证与基础信息」找到 App ID 和 App Secret。
2. 在「权限管理」开通用户身份的 `calendar:calendar` 和 `offline_access`。前者用于读写日历，后者用于保持登录。
3. 在「安全设置」里把 `http://127.0.0.1:18765/callback` 加入重定向地址。创建并发布应用版本，按所在组织的流程完成审批。
4. 退出演示，双击 `start.cmd`。程序首次运行会在同目录生成 `config.json`。点「打开配置文件夹」，用记事本把自己的 App ID 和 App Secret 分别填入 `app_id` 与 `app_secret`，保存。
5. 点「我已填写，重新加载」和「登录飞书」，在浏览器中确认授权。浮窗显示上次同步时间后即可使用。

**真实模式下，新建和删除会直接修改你的飞书主日历。** 删除前会弹出确认框。勾选完成默认只影响本机，在设置中主动开启同步后才会在飞书标题前添加 ✅。其他参会者可能看到这个标记。

## 日常操作

| 想做什么 | 操作 |
| --- | --- |
| 移动、缩放、收起 | 拖动顶栏、拖右下角、双击顶栏 |
| 选一天新建 | 在月历点日期，再点「＋」 |
| 随时查看 | 在「⋯」勾选窗口置顶，也能在这里打开开机自启 |
| 临时刷新或退出 | 点「⟳」刷新，在「⋯」或托盘菜单里退出 |

改动 `config.json` 后退出并重启。默认每 60 秒刷新一次，`refresh_seconds` 最小 20 秒。`opacity` 可设为 0.3 到 1。把 `sync_done_to_feishu` 改为 `true` 可启用完成状态同步。更改 `redirect_port` 时，飞书后台登记的地址也要相应修改。

## 个人信息与排错

- `config.json` 里有应用密钥，`data/token.json` 里有登录凭据，均以本地文件保存。请使用自己的 Windows 账户，妥善保管文件夹，勿转发或上传。提交问题时请遮住姓名、日程内容及登录信息。
- 登录失败先核对权限、应用发布状态、回调地址和端口。修改应用或账号前请退出，移走旧的 `data/token.json` 再重新授权。
- 仅支持 Windows 桌面和飞书主日历。属于独立项目，与飞书官方无隶属关系。
- 运行 `start.cmd --check` 可使用模拟数据测试界面和日期处理。也可在安装 `requirements.txt` 后运行 `python -m unittest -v`，或用 `python feishu_widget.py --demo` 启动演示。

## 开源许可

项目代码采用 [MIT](LICENSE) 许可。PySide6、Requests 等依赖遵循各自的许可。
