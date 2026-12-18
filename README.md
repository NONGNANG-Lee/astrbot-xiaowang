# AstrBot 小汪维护版

这是桌面版 AstrBot 的小汪源码维护仓库。当前版本对应小汪 2.2.1-hf2 与 B站订阅助手 2.8.1。

仓库只包含小汪相关插件源码和脱敏配置模板，不包含小星、群聊记录、知识库、礼物账本、Cookie、QQ OpenID、B站登录状态或桌面运行数据。

## 目录

- `plugins/astrbot_plugin_xiaowang_wake` 小汪群聊唤醒、接话、识图、表情包、知识溯源、汪汪币账本和每日打卡
- `plugins/astrbot_plugin_bililive` B站订阅、礼物记录、上舰监听和可选弹幕反馈底层
- `config-templates` 可提交的空白配置模板
- `docs` 脱敏部署与维护说明
- `desktop` AstrBot 4.30.5 Windows x64 桌面宿主构建文件

## 一键安装

Windows x64 用户可从 GitHub Release 下载 `AstrBotDesktop-1.1.0-win-x64-Setup.exe`，运行安装程序并按向导选择是否登录 Windows 后自动启动。安装后在桌面前台填写自己的平台、模型和 B 站配置，再从插件市场安装其他插件。安装包不含本机账号和生产数据。

当前桌面版内核为 AstrBot 4.30.5，安装包 SHA-256 会随 Release 一同提供。

## 本机部署

1. 在桌面版停止插件热重载或正常退出 AstrBot
2. 将两个插件目录复制到 `%LOCALAPPDATA%\AstrBotDesktop\data\plugins`
3. 将对应模板复制到 `%LOCALAPPDATA%\AstrBotDesktop\data\config`，再在桌面前台填写本机订阅和消息平台配置
4. 按插件目录中的 `private_defaults.py.example` 创建本地 `private_defaults.py`，填入平台实例、主播 UID、直播间号和管理员摘要
5. 启动桌面版并检查插件加载数、礼物记录连接与小汪账本状态

## 运行时私有配置

小汪使用 `XIAOWANG_PLATFORM_ID`、`XIAOWANG_STREAMER_UID`、`XIAOWANG_ROOM_ID`、`XIAOWANG_ADMIN_DIGEST`。B站底层使用 `BILILIVE_OWNER_UID`、`BILILIVE_OWNER_ROOM_ID`、`BILILIVE_NOTIFY_PLATFORM_ID` 和 `BILILIVE_OWNER_NAME`。推荐使用各插件目录的 `private_defaults.py`，也可以使用环境变量。私有配置不会提交到 Git。

`XIAOWANG_ADMIN_DIGEST` 是管理员 QQ Official OpenID 的 SHA-256 摘要，原始 OpenID 不进入仓库。弹幕反馈默认关闭，只有本机配置含有效 Cookie 且显式打开开关后才会发出。

## 维护原则

只提交源码、页面、测试和脱敏模板。不要提交 `%LOCALAPPDATA%\AstrBotDesktop\data\config` 中的生产配置、`plugin_data`、`knowledge_base`、`attachments`、`*.sqlite3`、`*.dpapi`、`state.json` 或任何登录凭据。

桌面版是唯一运行环境。Docker、旧插件和小星不在本仓库维护范围内。
