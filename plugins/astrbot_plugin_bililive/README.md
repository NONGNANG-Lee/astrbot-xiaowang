# B站订阅助手（小汪维护版）

本目录包含小汪使用的 B 站直播、动态、上舰和礼物记录底层插件。仓库不包含其他机器人人格、群聊历史、礼物数据库、Cookie、登录文件或任何本机身份标识。

## 脱敏运行配置

复制 `private_defaults.py.example` 为同目录的 `private_defaults.py`，填写本机私有值。该文件已被 `.gitignore` 排除。也可以使用环境变量 `BILILIVE_OWNER_UID`、`BILILIVE_OWNER_ROOM_ID`、`BILILIVE_NOTIFY_PLATFORM_ID` 和 `BILILIVE_OWNER_NAME`。

主播扫码登录只保存在 Windows 当前用户的本机加密目录，不会进入仓库。礼物监听需要在 AstrBot 配置中启用，并把目标主播 UID 加入礼物记录列表。小汪账本从本机礼物数据库读取已确认的电池金额，并按每 10 电池执行一次抽奖。

## 功能

- 按主播维度订阅直播、关播、上舰、续舰和空间动态
- 每种通知独立控制是否 @全体成员
- 记录 B 站直播礼物、送礼 UID、礼物数量、电池金额和时间
- 为小汪提供每日人气票打卡、汪汪币抽奖与中奖反馈所需的本地状态
- 可选地把中奖和打卡反馈发送到直播间弹幕。默认关闭，必须由本机 Cookie 配置显式开启

## 安全边界

不要把 `private_defaults.py`、`*.dpapi`、`state.json`、`*.sqlite3`、AstrBot 配置文件或插件数据目录提交到 Git。线上维护只提交源码、页面、测试和脱敏配置模板。

上游许可证和声明见 `LICENSE` 与 `NOTICE.md`。
